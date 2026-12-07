"""Native TypeSafe transport using AgentDeck's observable interaction lifecycle."""

import math

from ..controllers.typesafe_choice import TypeSafeChoiceController
from ..core.base.player import Player
from ..utils.usage import provider_accounting
from ..core.usage import token_counts
from .llm_player import LLMPlayer, _ProviderResponseProjectionError


class TypeSafePlayer(LLMPlayer):
    """Play through structured decisions, retaining the native provider response.

    LLMPlayer supplies history, retries, and custody; no chat/completion endpoint
    or generated explanation is used. Select a model explicitly.
    """

    PROVIDER = "typesafe"
    api_key_env_var = "TYPESAFE_API_KEY"

    def __init__(
        self,
        name,
        *,
        api_key=None,
        model=None,
        controller=None,
        timeout=10.0,
        instructions=None,
        prompt=None,
        context_policy=None,
        renderer=None,
        handshake_template=None,
        turn_template=None,
        conclusion_template=None,
        max_retries=3,
        retry_delay=1.0,
        temperature=None,
        max_tokens=None,
    ):
        if temperature is not None or max_tokens is not None:
            raise ValueError("TypeSafe does not support temperature or max_tokens")
        if conclusion_template is not None:
            raise ValueError("TypeSafe does not generate conclusions; use conclusion_template=None")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout must be a finite positive number of seconds")
        if controller is None:
            controller = TypeSafeChoiceController()
        if not isinstance(controller, TypeSafeChoiceController):
            raise TypeError("TypeSafePlayer requires a TypeSafeChoiceController")
        super().__init__(
            name,
            api_key=api_key,
            model=model,
            controller=controller,
            temperature=None,
            max_tokens=None,
            instructions=instructions,
            prompt=prompt,
            context_policy=context_policy,
            renderer=renderer,
            handshake_template=handshake_template,
            turn_template=turn_template,
            conclusion_template=None,
            max_retries=max_retries,
            retry_delay=retry_delay,
            timeout=timeout,
        )

    def _initialize_client(self):
        try:
            from typesafe_sdk import RetryPolicy, TypeSafeClient
        except ImportError as exc:
            raise ImportError(
                'Install the TypeSafe SDK with: pip install "agentdeck-ai[typesafe]"'
            ) from exc
        self.client = TypeSafeClient(
            api_key=self.api_key,
            model=self.model,
            timeout=self.config["timeout"],
            retry=RetryPolicy(max_retries=0),
        )

    def _build_request_arguments(self, messages):
        """Build the default native request; scoped subclasses may project state."""
        phase = getattr(self, "_active_phase", None) or "turn"
        state = {"player": self.name, "messages": messages}
        if self.instructions is not None:
            state["instructions"] = self.instructions
        return {
            "model": self.model,
            "state": state,
            "questions": self.controller.get_questions(phase),
        }

    def _make_api_call(self, messages):
        arguments = self._build_request_arguments(messages)
        self._capture_sdk_request("typesafe_sdk.TypeSafeClient.system_one", arguments)
        response = self.client.system_one(**arguments)
        raw = ""
        metadata = {"model": self.model, "response_complete": True}
        try:
            raw = response.raw_http_response.text
            metadata.update(
                provider_model=response.model,
                provider_response_id=response.raw_http_response.headers.get(
                    "x-typesafe-request-id"
                ),
                provider_content_blocks=response.raw_http_response.json(),
            )
            usage = response.usage
            metadata.update(
                provider_accounting(self.PROVIDER, self.model, usage, provider_model=response.model)
            )
            metadata["token_counts"] = token_counts(
                metadata.get("prompt_tokens"), metadata.get("completion_tokens")
            )
            cost = metadata["cost_breakdown"]
            metadata["cost_estimate"] = {
                "status": "known" if cost["complete"] else "unknown",
                "total_usd": cost["total"],
                "known_subtotal_usd": cost["known_subtotal"],
                "unknown_reasons": list(cost["unknown_reasons"]),
                "currency": "USD",
            }
        except Exception as exc:
            raise _ProviderResponseProjectionError(
                str(exc), response_text=raw, metadata=metadata
            ) from exc
        return raw, metadata

    def conclude(self, result, *, match_context):
        return Player.conclude(self, result, match_context=match_context)

    def describe(self):
        result = super().describe()
        for key in ("temperature", "max_tokens"):
            result.pop(key, None)
            result["config"].pop(key, None)
        # Generation defaults do not apply to native Choice requests.
        result.pop("request_defaults", None)
        result["provider_config"] = {"timeout": self.config["timeout"], "sdk_max_retries": 0}
        return result

    def get_summary(self):
        result = super().get_summary()
        result.pop("temperature", None)
        result.pop("max_tokens", None)
        return result

    def close(self):
        """Release the provider HTTP client after the player's final match."""
        self.client.close()
