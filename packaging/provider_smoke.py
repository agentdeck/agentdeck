#!/usr/bin/env python3
"""Exercise installed provider SDKs with synthetic HTTP responses and no network.

Run with ``agentdeck python provider_smoke.py --output NEW_DIRECTORY``. This
developer acceptance helper needs no pytest, repository imports, or real keys.
It validates adapter integration, not the availability of live provider APIs.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import importlib.metadata
import io
import json
import logging
import os
from pathlib import Path
import platform
import socket
import sys
import traceback
from unittest.mock import patch

SENTINEL = "sk-agentdeck-sentinel-NEVER-PERSIST-91&opaque"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def success_payload(provider):
    if provider == "openai":
        return {
            "id": "resp_fixture",
            "object": "response",
            "created_at": 0,
            "status": "completed",
            "model": "fixture-model",
            "output": [
                {
                    "id": "msg_fixture",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "OK", "annotations": []}],
                }
            ],
            "usage": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4},
        }
    if provider == "anthropic":
        return {
            "id": "msg_fixture",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": "OK"}],
            "model": "fixture-model",
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 3, "output_tokens": 1},
        }
    if provider == "ollama":
        return {
            "model": "fixture-model",
            "message": {"role": "assistant", "content": "OK"},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 3,
            "eval_count": 1,
        }
    return {
        "candidates": [
            {
                "content": {"parts": [{"text": "OK"}], "role": "model"},
                "finishReason": "STOP",
                "index": 0,
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 3,
            "candidatesTokenCount": 1,
            "totalTokenCount": 4,
        },
        "modelVersion": "fixture-model",
        "responseId": "google_fixture",
    }


def exercise_provider(provider, output):
    import httpx
    from agentdeck import (
        ActionOnlyController,
        AgentDeck,
        AgentDeckConfig,
        ClaudePlayer,
        ConclusionPolicy,
        FixedDamageGame,
        GeminiPlayer,
        GPTPlayer,
        LogLevel,
        MockPlayer,
        OllamaPlayer,
    )
    from agentdeck.core.types import PlayerResponseUnavailableError

    player_type = {
        "openai": GPTPlayer,
        "anthropic": ClaudePlayer,
        "google": GeminiPlayer,
        "ollama": OllamaPlayer,
    }[provider]
    missing_hint = {
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "google": "Vertex AI project ID",
    }.get(provider)
    if missing_hint:
        try:
            player_type("Missing", model="fixture-model", controller=ActionOnlyController())
        except ValueError as error:
            require(missing_hint in str(error), f"{provider}: missing credential guidance absent")
        else:
            raise AssertionError(f"{provider}: missing credentials unexpectedly accepted")

    calls = []
    mode = {"success": True}
    http = httpx

    def response(request):
        # Keep only routing metadata; request headers can contain our fake key.
        calls.append({"method": request.method, "path": request.url.path, "mode": dict(mode)})
        if provider == "ollama":
            require(request.url.host == "127.0.0.1", "ollama: unexpected destination")
            require(request.url.path == "/api/chat", "ollama: unexpected SDK route")
            require("authorization" not in request.headers, "ollama: auth header sent")
            if not mode["success"]:
                return http.Response(503, json={"error": "Synthetic daemon unavailable"})
        if mode["success"]:
            return http.Response(200, json=success_payload(provider))
        return http.Response(
            503,
            json={
                "error": {
                    "message": f"Rejected credential {SENTINEL}",
                    "status": "UNAVAILABLE",
                    "code": 503,
                }
            },
        )

    options = {
        "name": "Probe",
        "model": "fixture-model",
        "controller": ActionOnlyController(),
        "max_tokens": 10,
        "max_retries": 1,
        "retry_delay": 0,
    }
    with ExitStack() as stack:
        if provider == "openai":
            import openai

            original = openai.OpenAI
            stack.enter_context(
                patch.object(
                    openai,
                    "OpenAI",
                    lambda **kwargs: original(
                        **kwargs, http_client=http.Client(transport=http.MockTransport(response))
                    ),
                )
            )
            player = player_type(api_key=SENTINEL, **options)
        elif provider == "anthropic":
            import anthropic
            from anthropic import _base_client

            # Anthropic releases may use httpx2; match the installed SDK.
            http = getattr(_base_client, "httpx2", httpx)
            original = anthropic.Anthropic
            stack.enter_context(
                patch.object(
                    anthropic,
                    "Anthropic",
                    lambda **kwargs: original(
                        **kwargs, http_client=http.Client(transport=http.MockTransport(response))
                    ),
                )
            )
            player = player_type(api_key=SENTINEL, **options)
        elif provider == "ollama":
            # The SDK creates its own default clients on first import, even when
            # the Player uses a separate loopback-only client.
            ambient = {
                "OLLAMA_API_KEY": SENTINEL,
                "OLLAMA_HOST": "http://127.0.0.1:1",
                "ALL_PROXY": "socks5://127.0.0.1:1",
                "HTTP_PROXY": "socks5://127.0.0.1:1",
                "HTTPS_PROXY": "socks5://127.0.0.1:1",
            }
            stack.enter_context(patch.dict(os.environ, ambient))
            import ollama

            original = ollama.Client
            stack.enter_context(
                patch.object(
                    ollama,
                    "Client",
                    lambda **kwargs: original(**kwargs, transport=http.MockTransport(response)),
                )
            )
            player = player_type(**options)
        else:
            from google import genai
            from google.auth.credentials import AnonymousCredentials

            original = genai.Client

            def client(**kwargs):
                credentials = AnonymousCredentials()
                credentials.token = SENTINEL
                kwargs["credentials"] = credentials
                kwargs["http_options"] = {
                    **kwargs.get("http_options", {}),
                    "client_args": {"transport": http.MockTransport(response)},
                }
                return original(**kwargs)

            stack.enter_context(patch.dict(os.environ, {"GOOGLE_API_KEY": SENTINEL}))
            stack.enter_context(patch.object(genai, "Client", client))
            player = player_type(project_id="fixture-project", **options)
        stack.callback(player.client.close)
        require(player.get_response("Reply OK.") == "OK", f"{provider}: response adaptation failed")
        require(len(calls) == 1, f"{provider}: successful request count differs")
        success_stats = player.get_stats()
        require(success_stats["total_tokens"] == 4, f"{provider}: SDK usage adaptation failed")
        mode["success"] = False
        try:
            player.get_response("Reply OK.")
        except PlayerResponseUnavailableError as error:
            rendered = "".join(traceback.format_exception(type(error), error, error.__traceback__))
            require(SENTINEL not in rendered, f"{provider}: traceback exposed sentinel")
            if missing_hint:
                require("[REDACTED]" in rendered, f"{provider}: redacted error marker absent")
        else:
            raise AssertionError(f"{provider}: synthetic HTTP failure was swallowed")
        require(len(calls) == 3, f"{provider}: configured single retry not respected")
        journal = json.dumps(player.provider_call_journal.entries())
        require(SENTINEL not in journal, f"{provider}: journal exposed sentinel")
        run_dir = output / provider
        session = AgentDeckConfig(
            run_dir=str(run_dir),
            seed=31,
            concurrency=1,
            monitors=[],
            max_turns=2,
            log_level=None,
            log_file_levels=[LogLevel.DEBUG],
            provider_call_custody="durable",
            conclusion=ConclusionPolicy(enabled=False),
        )
        with AgentDeck(game=FixedDamageGame(), session=session) as deck:
            deck.play([player, MockPlayer("Other", actions=["ATTACK"])], matches=1)
        record_paths = sorted(run_dir.rglob("match_*.json"))
        require(len(record_paths) == 1, f"{provider}: failed match Record absent")
        checked_files = []
        for path in sorted(run_dir.rglob("*")):
            if path.is_file():
                require(
                    SENTINEL.encode() not in path.read_bytes(), f"{provider}: persisted sentinel"
                )
                checked_files.append(str(path.relative_to(output)))
        return {
            "provider": provider,
            "sdk_mock_success": True,
            "synthetic_usage_tokens": success_stats["total_tokens"],
            "missing_credential_guidance": missing_hint,
            "configured_retry_checked": True,
            "traceback_and_journal_redacted": True,
            "failed_match_records": [str(path.relative_to(output)) for path in record_paths],
            "persisted_files_checked": checked_files,
            "mock_requests": calls,
        }


def run(output):
    output.mkdir(parents=True, exist_ok=False)
    sanitized = {
        name: value
        for name, value in os.environ.items()
        if not any(token in name.upper() for token in ("API_KEY", "TOKEN", "SECRET", "CREDENTIAL"))
        and name not in ("VERTEX_PROJECT_ID", "VERTEX_LOCATION", "PYTHONPATH", "PYTHONHOME")
    }
    attempts = []
    captured = io.StringIO()

    def forbidden(*args, **kwargs):
        attempts.append("network operation blocked")
        raise AssertionError("Real network is forbidden in provider acceptance")

    root_logger = logging.getLogger()
    handler = logging.StreamHandler(captured)
    root_logger.addHandler(handler)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, sanitized, clear=True))
            stack.enter_context(redirect_stdout(captured))
            stack.enter_context(redirect_stderr(captured))
            stack.enter_context(patch.object(socket, "create_connection", forbidden))
            stack.enter_context(patch.object(socket, "getaddrinfo", forbidden))
            for name in ("connect", "connect_ex", "sendto"):
                stack.enter_context(patch.object(socket.socket, name, forbidden))
            providers = [
                exercise_provider(provider, output)
                for provider in ("openai", "anthropic", "google", "ollama")
            ]
        require(not attempts, "An SDK attempted real networking")
        require(SENTINEL not in captured.getvalue(), "Console or logging exposed sentinel")
    finally:
        root_logger.removeHandler(handler)
        handler.close()
    result = {
        "ok": True,
        "mode": "actual installed SDKs with synthetic HTTP responses",
        "live_provider_apis_tested": False,
        "real_network_attempts": len(attempts),
        "user_credentials_removed": True,
        "captured_console_and_logs_redacted": True,
        "python": sys.version,
        "executable": sys.executable,
        "platform": platform.platform(),
        "versions": {
            name: importlib.metadata.version(name)
            for name in ("agentdeck-ai", "openai", "anthropic", "google-genai", "ollama", "httpx")
        },
        "providers": providers,
    }
    (output / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = run(args.output.resolve())
    except Exception as error:
        # Never print a failed assertion's potentially sensitive captured text.
        result = {
            "ok": False,
            "error_type": type(error).__name__,
            "message": str(error).replace(SENTINEL, "[REDACTED]"),
        }
        print(json.dumps(result, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
