"""Ollama text chat Player for a preconfigured local daemon."""

import inspect
import math
from ipaddress import ip_address
from urllib.parse import urlsplit

from ..utils.pricing import load_pricing_data
from ..utils.usage import provider_accounting
from ..core.usage import token_counts
from .llm_player import LLMPlayer, _ProviderResponseProjectionError


def _loopback_endpoint(host: str) -> str:
    error = "Ollama host must be an HTTP loopback origin without credentials, path or query"
    if not isinstance(host, str) or any(c.isspace() or ord(c) < 32 for c in host):
        raise ValueError(error)
    try:
        url = urlsplit(host)
        hostname = url.hostname
        port = url.port
        if hostname == "localhost":
            hostname = "127.0.0.1"  # Pin the destination independently of DNS.
        address = ip_address(hostname or "")
    except ValueError:
        raise ValueError(error) from None
    if (
        url.scheme != "http"
        or not address.is_loopback
        or url.username is not None
        or url.path not in ("", "/")
        or any(char in host for char in "?#%\\")
        or port == 0
    ):
        raise ValueError(error)
    authority = f"[{address}]" if address.version == 6 else str(address)
    return f"http://{authority}:{port or 80}"


def _without_authorization(request):
    # The SDK honors OLLAMA_API_KEY even with an explicit local host. HTTPX
    # runs this client-local auth callback before putting headers on the wire.
    request.headers.pop("Authorization", None)
    return request


class OllamaPlayer(LLMPlayer):
    """Use an installed model through the official synchronous Ollama chat SDK."""

    PROVIDER = "ollama"

    @classmethod
    def validate_factory_config(cls, config):
        """Validate a declarative roster without importing the SDK or creating a client."""
        shared = inspect.signature(LLMPlayer.__init__).parameters
        allowed = {key for key, param in shared.items() if param.kind == param.KEYWORD_ONLY}
        unsupported = config.keys() - allowed - {"name", "host", "timeout"}
        if unsupported:
            raise ValueError("Unsupported Ollama PlayerFactory options")
        if "host" in config:
            _loopback_endpoint(config["host"])

    def __init__(
        self,
        name: str,
        *,
        host: str = "http://127.0.0.1:11434",
        timeout: float = 120.0,
        api_key: str | None = None,
        **kwargs,
    ):
        if api_key is not None:
            raise ValueError("The local Ollama Player does not accept an API key")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("Ollama timeout must be positive and finite, in seconds")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Ollama timeout must be positive and finite, in seconds")
        self._host = _loopback_endpoint(host)
        self._timeout = float(timeout)
        super().__init__(name, host=self._host, timeout=self._timeout, **kwargs)

    def _get_api_key_from_env(self) -> None:
        return None

    def _validate_options(self):
        if self.api_key is not None:
            raise ValueError("The local Ollama Player does not accept an API key")
        unknown = self.config.keys() - {"host", "timeout"}
        if unknown:
            raise ValueError(f"Unsupported Ollama options: {', '.join(sorted(unknown))}")
        if self.config != {"host": self._host, "timeout": self._timeout}:
            raise ValueError("Create a new OllamaPlayer to change its host or timeout")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("OllamaPlayer requires a nonblank model tag")

    def _initialize_client(self):
        self._validate_options()
        try:
            from ollama import Client
        except ModuleNotFoundError as exc:
            if exc.name == "ollama":
                raise ImportError(
                    'Install the Ollama SDK with pip install "agentdeck-ai[ollama]"'
                ) from None
            raise ImportError("Ollama SDK could not load a required dependency") from None
        except Exception:
            # The SDK constructs an unused global client on import. Its own
            # startup can fail before our isolated local client is constructed.
            raise ValueError(
                "Ollama SDK initialization failed. Check its installation and HTTP "
                "environment configuration (proxy or certificate settings)."
            ) from None

        self.client = Client(
            host=self._host,
            timeout=self._timeout,
            trust_env=False,
            follow_redirects=False,
            auth=_without_authorization,
        )

    def _make_api_call(self, messages):
        self._validate_options()
        load_pricing_data()  # Surface invalid accounting configuration before dispatch.
        if self.instructions is not None:
            messages = [{"role": "system", "content": self.instructions}, *messages]
        args = {"model": self.model, "messages": messages, "stream": False}
        options = {}
        if self.temperature is not None:
            options["temperature"] = self.temperature
        if self.max_tokens is not None:
            options["num_predict"] = self.max_tokens
        if options:
            args["options"] = options

        self._capture_sdk_request("ollama.Client.chat", args)
        response = self.client.chat(**args)
        native_usage = response.model_dump(
            include={"prompt_eval_count", "eval_count", "prompt_eval_cached_count"},
            exclude_unset=True,
        )
        text = response.message.content
        blocks = []
        if text is not None:
            blocks.append({"type": "text", "text": text})
        if response.message.thinking is not None:
            blocks.append({"type": "thinking", "thinking": response.message.thinking})
        metadata = provider_accounting(
            self.PROVIDER, self.model, native_usage, provider_model=response.model
        )
        metadata["token_counts"] = token_counts(
            metadata.get("prompt_tokens"),
            metadata.get("completion_tokens"),
            metadata.get("tokens_used"),
        )
        cost = metadata["cost_breakdown"]
        metadata["cost_estimate"] = {
            "status": "known" if cost["complete"] else "unknown",
            "total_usd": cost["total"],
            "known_subtotal_usd": cost["known_subtotal"],
            "unknown_reasons": list(cost["unknown_reasons"]),
            "currency": "USD",
        }
        metadata.update(
            provider_model=response.model,
            response_complete=response.done,
            stop_reason=response.done_reason,
            provider_content_blocks=blocks,
        )
        if response.done is False:
            raise _ProviderResponseProjectionError(
                "Ollama returned a non-final response (done=false) to a non-streaming request",
                response_text=text or "",
                metadata=metadata,
            )
        if not text or not text.strip():
            raise _ProviderResponseProjectionError(
                "Ollama returned no usable message content",
                response_text=text or "",
                metadata=metadata,
            )
        return text, metadata
