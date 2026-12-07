"""OpenAI GPT player for AgentDeck."""

from typing import Any, Dict, List, Tuple

from ..utils.pricing import _estimate_cost, load_pricing_data
from ..utils.usage import provider_accounting
from ..utils.provider_pricing import estimate_provider_cost
from ..core.usage import token_counts
from .llm_player import LLMPlayer, _ProviderResponseProjectionError


class GPTPlayer(LLMPlayer):
    """OpenAI GPT player - CORE COMPONENT."""

    PROVIDER = "openai"
    default_model = None
    api_key_env_var = "OPENAI_API_KEY"
    _RESPONSES_API_ALLOWLIST = {
        "max_output_tokens",
        "max_tokens",
        "max_completion_tokens",
        "top_p",
        "text",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "reasoning",
        "truncation",
        "metadata",
        "service_tier",
        "user",
    }

    def _initialize_client(self):
        """Initialize OpenAI client."""
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise ImportError(
                "OpenAI client library is not installed. "
                'Install it via the optional extra: pip install "agentdeck-ai[openai]"'
            ) from exc

        # LLMPlayer owns retries so every attempt crosses provider-call custody.
        self.client = OpenAI(api_key=self.api_key, max_retries=0)

    def _make_api_call(self, messages: List[Dict[str, str]]) -> Tuple[str, Dict]:
        """Make API call to OpenAI Responses API."""
        load_pricing_data()
        config = self._validate_and_remap_config(self.config)

        if self.max_tokens is not None:
            configured = config.get("max_output_tokens")
            if configured is not None and configured != self.max_tokens:
                raise ValueError(
                    "Conflicting max token settings: max_tokens and max_output_tokens differ."
                )
            config["max_output_tokens"] = self.max_tokens

        # Phase 1 migration: keep history client-side for deterministic replay artifacts.
        api_params = {
            "model": self.model,
            "input": messages,
            "store": False,
            **config,
        }
        if self.temperature is not None:
            api_params["temperature"] = self.temperature
        if self.instructions:
            api_params["instructions"] = self.instructions

        self._capture_sdk_request("openai.responses.create", api_params)
        response = self.client.responses.create(**api_params)
        usage = getattr(response, "usage", None)
        prompt_tokens = getattr(usage, "input_tokens", None)
        completion_tokens = getattr(usage, "output_tokens", None)
        total_tokens = getattr(usage, "total_tokens", None)
        tokens_used = (
            total_tokens
            if total_tokens is not None
            else (
                prompt_tokens + completion_tokens
                if prompt_tokens is not None and completion_tokens is not None
                else None
            )
        )
        output_details = getattr(usage, "output_tokens_details", None)
        reasoning_tokens = getattr(output_details, "reasoning_tokens", None)

        # Use the pricing utility to calculate cost
        cost, cost_basis = _estimate_cost(
            provider=self.PROVIDER,
            model=self.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

        response_status = getattr(response, "status", None)
        incomplete_details = getattr(response, "incomplete_details", None)
        stop_reason = getattr(incomplete_details, "reason", None) or response_status
        metadata: Dict[str, Any] = {
            "tokens_used": tokens_used,
            "cost": cost,
            "cost_basis": cost_basis,
            "model": self.model,
            "provider_model": getattr(response, "model", None),
            "provider_response_id": getattr(response, "id", None),
            "service_tier": getattr(response, "service_tier", None),
            "stop_reason": stop_reason,
            "response_complete": response_status == "completed" if response_status else None,
            # Keep internal naming stable for pricing/spectators.
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            # Preserve provider-native fields for transparency.
            "input_tokens": prompt_tokens,
            "output_tokens": completion_tokens,
            "provider_content_blocks": self._project_content_blocks(response),
        }
        if reasoning_tokens is not None:
            metadata["reasoning_usage"] = {
                "tokens": reasoning_tokens,
                "kind": "reasoning",
                "source": ("openai.responses.usage.output_tokens_details.reasoning_tokens"),
            }

        metadata.update(
            provider_accounting(
                self.PROVIDER,
                self.model,
                usage,
                provider_model=metadata.get("provider_model"),
                service_tier=metadata.get("service_tier"),
                tools=bool(api_params.get("tools")),
            )
        )

        metadata["token_counts"] = token_counts(
            metadata.get("prompt_tokens"),
            metadata.get("completion_tokens"),
            metadata.get("tokens_used"),
            basis="estimated" if metadata.get("estimated") else "reported",
        )
        metadata["cost_estimate"] = estimate_provider_cost(
            self.PROVIDER,
            self.model,
            usage,
            request=api_params,
            service_tier=metadata.get("service_tier"),
        )

        try:
            response_text = self._extract_response_text(response)
        except RuntimeError as exc:
            raise _ProviderResponseProjectionError(
                str(exc), response_text="", metadata=metadata
            ) from None

        return response_text, metadata

    @staticmethod
    def _project_content_blocks(response: Any) -> List[Dict[str, Any]]:
        """Preserve readable returned content without retaining opaque SDK state."""
        blocks = []
        for item in getattr(response, "output", None) or []:
            item_type = getattr(item, "type", None)
            captured: Dict[str, Any] = {"type": str(item_type or "unknown")}
            field = "summary" if item_type == "reasoning" else "content"
            readable = []
            for part in getattr(item, field, None) or []:
                part_data = {"type": str(getattr(part, "type", None) or "unknown")}
                refusal = getattr(part, "refusal", None)
                if isinstance(refusal, str):
                    part_data["refusal"] = refusal
                text = getattr(part, "text", None)
                if isinstance(text, str):
                    part_data["text"] = text
                readable.append(part_data)
            if readable:
                captured[field] = readable
            blocks.append(captured)
        return blocks

    def _validate_and_remap_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """Validate OpenAI Responses API params and normalize token limit aliases."""
        normalized: Dict[str, Any] = {}
        max_output_tokens = None

        for key, value in config.items():
            if key not in self._RESPONSES_API_ALLOWLIST:
                allowed = ", ".join(sorted(self._RESPONSES_API_ALLOWLIST))
                raise ValueError(
                    f"Unsupported OpenAI Responses API config key: '{key}'. "
                    f"Allowed keys: {allowed}"
                )

            if key in {"max_tokens", "max_completion_tokens", "max_output_tokens"}:
                if max_output_tokens is None:
                    max_output_tokens = value
                elif max_output_tokens != value:
                    raise ValueError(
                        "Conflicting token limit keys in OpenAI config: "
                        "max_tokens/max_completion_tokens/max_output_tokens."
                    )
                continue

            normalized[key] = value

        if max_output_tokens is not None:
            normalized["max_output_tokens"] = max_output_tokens

        return normalized

    def _extract_response_text(self, response: Any) -> str:
        """Extract plain text from Responses API response with robust fallback."""
        output_text = getattr(response, "output_text", None)
        if isinstance(output_text, str) and output_text.strip():
            return output_text

        collected: List[str] = []
        for item in getattr(response, "output", []) or []:
            item_type = getattr(item, "type", None)
            if item_type != "message":
                continue

            for chunk in getattr(item, "content", []) or []:
                chunk_type = getattr(chunk, "type", None)
                if chunk_type in {"output_text", "text"}:
                    text = getattr(chunk, "text", None)
                    if isinstance(text, str) and text:
                        collected.append(text)

        joined = "\n".join(part for part in collected if part).strip()
        if joined:
            return joined

        # A received response with no text still crosses custody and Controller validation.
        return ""
