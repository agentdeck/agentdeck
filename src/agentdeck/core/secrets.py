"""Credential redaction at provider observability boundaries (SPEC-LOCAL-SAFETY)."""

import base64
import json
import os
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote

_SECRET_ENV = (
    "OPENAI_API_KEY",
    "TYPESAFE_API_KEY",
    "OLLAMA_API_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS_B64",
)


def credential_values(*explicit: str | None) -> tuple[str, ...]:
    """Collect only known credential fields; never enumerate arbitrary environment data."""
    values = {value for value in explicit if isinstance(value, str) and value}
    values.update(os.environ[name] for name in _SECRET_ENV if os.environ.get(name))
    encoded = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS_B64")
    if encoded:
        try:
            payload = json.loads(base64.b64decode("".join(encoded.split()), validate=True))
            if isinstance(payload, dict):
                values.update(
                    payload[name]
                    for name in ("private_key", "private_key_id", "client_secret", "refresh_token")
                    if isinstance(payload.get(name), str) and payload[name]
                )
        except (ValueError, UnicodeError):
            pass  # The adapter supplies the actionable configuration error.
    variants = set(values)
    for value in values:
        variants.add(quote(value, safe=""))
        variants.add(json.dumps(value)[1:-1])
    return tuple(sorted(variants, key=len, reverse=True))


def redact(value: Any, secrets: Iterable[str]) -> Any:
    """Copy JSON-like observability values, replacing known credentials with a marker."""
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, dict):
        return {redact(key, secrets): redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item, secrets) for item in value)
    return value
