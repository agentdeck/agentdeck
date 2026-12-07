"""Google Gemini player for AgentDeck."""

from __future__ import annotations

import base64
import binascii
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from ..utils.pricing import _estimate_cost, load_pricing_data
from ..utils.usage import provider_accounting
from ..utils.provider_pricing import estimate_provider_cost
from ..core.usage import token_counts
from .llm_player import LLMPlayer


class GeminiPlayer(LLMPlayer):
    """Google Gemini player backed by the Google Gen AI SDK in Vertex mode."""

    PROVIDER = "google"
    default_model = None
    api_key_env_var = None  # Vertex AI uses ADC/Project configuration instead of API keys
    _SERVICE_ACCOUNT_B64_ENV_VAR = "GOOGLE_APPLICATION_CREDENTIALS_B64"
    _VERTEX_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

    def __init__(
        self,
        name: str,
        *,
        project_id: Optional[str] = None,
        location: Optional[str] = None,
        generation_config: Optional[Dict[str, Any]] = None,
        **kwargs,
    ):
        self._service_account_info = self._load_service_account_info_from_env()
        self._project_id = (
            project_id
            or os.getenv("VERTEX_PROJECT_ID")
            or self._project_id_from_service_account(self._service_account_info)
        )
        self._location = location or os.getenv("VERTEX_LOCATION", "us-central1")
        if not self._project_id:
            raise ValueError(
                "GeminiPlayer requires a Vertex AI project ID. "
                "Set VERTEX_PROJECT_ID, pass project_id= explicitly, or provide "
                "GOOGLE_APPLICATION_CREDENTIALS_B64 with a service-account JSON payload "
                "that includes project_id."
            )
        self._generation_overrides = generation_config or {}
        # LLMPlayer.clone() reconstructs the player from its provider config (CL1).
        super().__init__(
            name=name,
            project_id=self._project_id,
            location=self._location,
            generation_config=self._generation_overrides,
            **kwargs,
        )

    def _clone_provider_configuration(self):
        import copy

        return {
            "project_id": self._project_id,
            "location": self._location,
            "generation_config": copy.deepcopy(self._generation_overrides),
        }

    def _get_api_key_from_env(self) -> str:
        """Override base requirement for API keys (Vertex AI uses ADC)."""
        return ""

    def _initialize_client(self):
        """Initialize Google Gen AI client in Vertex mode."""
        try:
            from google import genai
            from google.oauth2 import service_account
        except ImportError as exc:
            raise ImportError(
                "google-genai is not installed. "
                'Install it via the optional extra: pip install "agentdeck-ai[google]"'
            ) from exc

        credentials = None
        if self._service_account_info is not None:
            credentials = service_account.Credentials.from_service_account_info(
                self._service_account_info,
                scopes=[self._VERTEX_SCOPE],
            )

        self.client = genai.Client(
            vertexai=True,
            project=self._project_id,
            location=self._location,
            credentials=credentials,
            # One transport attempt; LLMPlayer owns the declared retry budget.
            http_options={"retry_options": {"attempts": 1}},
        )

    @classmethod
    def _project_id_from_service_account(
        cls, service_account_info: Optional[Dict[str, Any]]
    ) -> Optional[str]:
        if not service_account_info:
            return None
        project_id = service_account_info.get("project_id")
        if not project_id:
            return None
        return str(project_id)

    @classmethod
    def _load_service_account_info_from_env(cls) -> Optional[Dict[str, Any]]:
        encoded = os.getenv(cls._SERVICE_ACCOUNT_B64_ENV_VAR)
        if not encoded:
            return None
        normalized = "".join(encoded.split())

        try:
            decoded = base64.b64decode(normalized, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(
                "GOOGLE_APPLICATION_CREDENTIALS_B64 must be valid base64-encoded JSON."
            ) from None

        try:
            payload = json.loads(decoded.decode("utf-8"))
        except UnicodeDecodeError:
            raise ValueError(
                "GOOGLE_APPLICATION_CREDENTIALS_B64 must decode to UTF-8 JSON."
            ) from None
        except json.JSONDecodeError:
            raise ValueError(
                "GOOGLE_APPLICATION_CREDENTIALS_B64 must decode to a JSON object."
            ) from None

        if not isinstance(payload, dict):
            raise ValueError("GOOGLE_APPLICATION_CREDENTIALS_B64 must decode to a JSON object.")

        return payload

    def _make_api_call(self, messages: List[Dict[str, str]]) -> Tuple[str, Dict]:
        """Call Gemini through the Google Gen AI SDK using Vertex credentials."""
        from google.genai import types

        load_pricing_data()
        contents: List[types.Content] = []
        instructions = self.instructions if self.instructions is not None else ""
        for msg in messages:
            role = str(msg.get("role", "user")).strip().lower()
            content = str(msg.get("content", "")).strip()
            if not content:
                continue

            if role == "assistant":
                contents.append(types.ModelContent(parts=[types.Part.from_text(text=content)]))
                continue

            contents.append(types.UserContent(parts=[types.Part.from_text(text=content)]))

        generation_config_dict = {
            "temperature": self.temperature,
        }
        if self.max_tokens is not None:
            generation_config_dict["max_output_tokens"] = self.max_tokens

        # Allow users to override Vertex generation settings via kwargs
        generation_config_dict.update(self._generation_overrides or {})
        if instructions:
            generation_config_dict["system_instruction"] = instructions
        generation_config = types.GenerateContentConfig.model_validate(generation_config_dict)

        sdk_arguments = {
            "model": self.model,
            "contents": [
                (
                    content.model_dump(mode="json", exclude_none=True)
                    if hasattr(content, "model_dump")
                    else str(content)
                )
                for content in contents
            ],
            "config": generation_config.model_dump(mode="json", exclude_none=True),
        }
        self._capture_sdk_request(
            "google.genai.models.generate_content",
            sdk_arguments,
        )
        response = self.client.models.generate_content(
            model=self.model,
            contents=contents,
            config=generation_config,
        )

        response_text = getattr(response, "text", "") or ""

        usage = getattr(response, "usage_metadata", None)
        if usage:
            provider_prompt_tokens = getattr(usage, "prompt_token_count", None)
            tool_prompt_tokens = getattr(usage, "tool_use_prompt_token_count", None)
            candidate_tokens = getattr(usage, "candidates_token_count", None)
            thoughts_tokens = getattr(usage, "thoughts_token_count", None)
            prompt_tokens = (
                (provider_prompt_tokens or 0) + (tool_prompt_tokens or 0)
                if provider_prompt_tokens is not None or tool_prompt_tokens is not None
                else None
            )
            completion_tokens = (
                (candidate_tokens or 0) + (thoughts_tokens or 0)
                if candidate_tokens is not None or thoughts_tokens is not None
                else None
            )
            provider_total_tokens = getattr(usage, "total_token_count", None)
            total_tokens = (
                provider_total_tokens
                if provider_total_tokens is not None
                else (
                    prompt_tokens + completion_tokens
                    if prompt_tokens is not None and completion_tokens is not None
                    else None
                )
            )
            estimated = False
        else:
            # Fallback estimate: 1 token ≈ 4 characters
            instruction_parts = [instructions] if instructions else []
            serialized_prompt = "\n\n".join(
                instruction_parts + [str(content) for content in contents]
            )
            prompt_tokens = len(serialized_prompt) // 4
            completion_tokens = len(response_text) // 4
            total_tokens = prompt_tokens + completion_tokens
            thoughts_tokens = None
            estimated = True

        cost, cost_basis = _estimate_cost(
            provider=self.PROVIDER,
            model=self.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

        candidates = getattr(response, "candidates", None) or []
        finish_reason = getattr(candidates[0], "finish_reason", None) if candidates else None
        if finish_reason is not None:
            finish_reason = getattr(finish_reason, "name", None) or str(finish_reason)

        content_blocks = []
        for candidate in candidates:
            for part in getattr(getattr(candidate, "content", None), "parts", None) or []:
                text = getattr(part, "text", None)
                if isinstance(text, str):
                    if getattr(part, "thought", False):
                        content_blocks.append({"type": "thinking", "thinking": text})
                    else:
                        content_blocks.append({"type": "text", "text": text})
                else:
                    for field in (
                        "function_call",
                        "function_response",
                        "inline_data",
                        "file_data",
                        "executable_code",
                        "code_execution_result",
                    ):
                        if getattr(part, field, None) is not None:
                            content_blocks.append({"type": field})
                            break

        metadata: Dict[str, Any] = {
            "tokens_used": total_tokens,
            "cost": cost,
            "cost_basis": cost_basis,
            "model_used": self.model,
            "provider_model": getattr(response, "model_version", None),
            "provider_response_id": getattr(response, "response_id", None),
            "stop_reason": finish_reason,
            "response_complete": None if finish_reason is None else finish_reason == "STOP",
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "provider_content_blocks": content_blocks,
            "estimated": estimated,
            "project_id": self._project_id,
            "location": self._location,
            "credential_source": (
                self._SERVICE_ACCOUNT_B64_ENV_VAR if self._service_account_info else "adc"
            ),
        }
        if thoughts_tokens is not None:
            metadata["reasoning_usage"] = {
                "tokens": thoughts_tokens,
                "kind": "thinking",
                "source": "google.generate_content.usage_metadata.thoughts_token_count",
            }

        if usage is not None:
            metadata.update(
                provider_accounting(
                    self.PROVIDER,
                    self.model,
                    usage,
                    provider_model=metadata.get("provider_model"),
                    location=self._location,
                    tools=bool(self._generation_overrides.get("tools")),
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
            request=generation_config_dict,
            endpoint="vertex",
            region="global" if self._location == "global" else "non-global",
            service_tier=getattr(usage, "traffic_type", None)
            or getattr(usage, "service_tier", None),
            text_only=not generation_config_dict.get("response_modalities"),
        )
        return response_text, metadata
