"""SPEC-LLM OL1–OL5 at the official synchronous SDK boundary."""

import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest

from agentdeck import ActionOnlyController, OllamaPlayer, ProviderResponseProjectionError
from agentdeck.core.types import PlayerResponseUnavailableError

ollama = pytest.importorskip("ollama")
pytestmark = pytest.mark.spec_llm
MISSING_CONTENT = object()


def player(**kwargs):
    return OllamaPlayer("Local", model="test:local", controller=ActionOnlyController(), **kwargs)


def reply(content="ACTION: GO", **fields):
    return {
        "model": "test:resolved",
        "message": {"role": "assistant", "content": content},
        **fields,
    }


@pytest.fixture
def sdk_wire(monkeypatch):
    """Substitute HTTP transport only. The installed SDK builds and reads real HTTP objects."""
    original = ollama.Client
    requests = []
    responses = []

    def handle(request):
        requests.append(json.loads(request.content))
        return responses.pop(0)

    def make_client(**kwargs):
        return original(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(ollama, "Client", make_client)
    return requests, responses


@pytest.mark.parametrize(
    ("instructions", "context_policy", "temperature", "limit", "options"),
    [
        (None, "full_history", 1.0, None, {"temperature": 1.0}),
        ("", "no_history", None, None, {}),
        ("First.\nSecond.", "full_history", 0.0, 0, {"temperature": 0.0, "num_predict": 0}),
    ],
)
def test_sdk_input_and_exact_answer(
    sdk_wire, instructions, context_policy, temperature, limit, options
):
    requests, responses = sdk_wire
    controlled = reply(
        "  ACTION: GO\n", done=True, done_reason="length", prompt_eval_count=0, eval_count=3
    )
    controlled["message"]["thinking"] = "separate evidence"
    responses.append(httpx.Response(200, json=controlled))
    p = player(
        instructions=instructions,
        context_policy=context_policy,
        temperature=temperature,
        max_tokens=limit,
    )
    prior = {"role": "assistant", "content": "Ready."}
    p._local_history.append(prior.copy())
    assert p.get_response("Choose.") == "  ACTION: GO\n"
    assert p._local_history == [prior]

    call = p.last_provider_call
    selected = [prior] if context_policy == "full_history" else []
    selected.append({"role": "user", "content": "Choose."})
    assert call["composed_input"]["instructions"] == instructions
    assert call["composed_input"]["messages"] == selected
    system = [] if instructions is None else [{"role": "system", "content": instructions}]
    args = {"model": "test:local", "messages": system + selected, "stream": False}
    if options:
        args["options"] = options
    assert call["sdk_request"]["arguments"] == args
    # SDK 0.6.3 omits empty content on the wire and supplies its own empty tools list.
    wire_system = [{"role": "system"}] if instructions == "" else system
    assert requests == [{**args, "messages": wire_system + selected, "tools": []}]
    observed = call["sdk_response"]
    assert observed["response_text"] == controlled["message"]["content"]
    assert observed["provider_model"] == "test:resolved"
    assert observed["response_complete"] is True
    assert observed["stop_reason"] == "length"
    assert observed["provider_usage"] == {"prompt_eval_count": 0, "eval_count": 3}
    assert observed["content_blocks"] == [
        {"type": "text", "text": "  ACTION: GO\n"},
        {"type": "thinking", "thinking": "separate evidence"},
    ]
    assert "reasoning_usage" not in observed["usage"]


def test_unknown_completion_and_usage_remain_distinct_from_zero(sdk_wire):
    requests, responses = sdk_wire
    responses.append(httpx.Response(200, json=reply(eval_count=0)))
    p = player()
    assert p.get_response("Choose.") == "ACTION: GO"
    observed = p.last_provider_call["sdk_response"]
    assert "response_complete" not in observed
    assert "stop_reason" not in observed
    assert observed["provider_usage"] == {"eval_count": 0}
    assert observed["usage"].pop("token_counts") == {
        "input_tokens": None,
        "output_tokens": 0,
        "total_tokens": None,
        "basis": "reported",
    }
    assert observed["usage"] == {"output_tokens": 0}
    assert p.last_usage_info["cost"] is None
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("done", "content", "message"),
    [
        (False, "ACTION: GO", "non-final"),
        (True, MISSING_CONTENT, "no usable"),
        (True, None, "no usable"),
        (True, "", "no usable"),
        (True, " \n ", "no usable"),
    ],
)
def test_no_retry_after_unusable_return(sdk_wire, done, content, message):
    requests, responses = sdk_wire
    controlled = reply(content, done=done, prompt_eval_count=5, eval_count=2)
    if content is MISSING_CONTENT:
        del controlled["message"]["content"]
    controlled["message"]["thinking"] = "ACTION: TRY"
    responses.append(httpx.Response(200, json=controlled))
    p = player(max_retries=2, retry_delay=0)
    with pytest.raises(ProviderResponseProjectionError, match=message) as caught:
        p.get_response("Choose.")
    assert len(requests) == 1
    (entry,) = p.provider_call_journal.entries()
    assert entry["state"] == "response_committed"
    observed = entry["result"]["provider_call"]["sdk_response"]
    assert observed["response_complete"] is done
    assert observed["response_text"] == (controlled["message"].get("content") or "")
    assert observed["content_blocks"][-1] == {"type": "thinking", "thinking": "ACTION: TRY"}
    assert observed["provider_usage"] == {"prompt_eval_count": 5, "eval_count": 2}
    assert message in observed["projection_error"]
    assert caught.value.usage_info == entry["result"]["usage_info"]
    assert caught.value.provider_call == entry["result"]["provider_call"]
    assert caught.value.provider_call is not p.last_provider_call
    if content is None or content is MISSING_CONTENT:
        assert observed["content_blocks"] == [{"type": "thinking", "thinking": "ACTION: TRY"}]
    else:
        assert observed["content_blocks"][0] == {"type": "text", "text": content}


@pytest.mark.parametrize(
    "options",
    [
        {"host": "http://192.0.2.4:11434"},
        {"host": "https://127.0.0.1"},
        {"host": "http://who:secret@127.0.0.1"},
        {"host": "http://[::1]/different"},
        {"host": "http://localhost?token=secret"},
        {"api_key": "explicit-secret"},
        {"timeout": 0},
        {"timeout": float("inf")},
        {"timeout": True},
        {"options": {"num_predict": 1}},
        {"system": "override"},
        {"think": True},
    ],
)
def test_invalid_configuration_precedes_client_creation(monkeypatch, options):
    monkeypatch.setattr(
        ollama, "Client", lambda **kw: pytest.fail("unexpected SDK client creation")
    )
    with pytest.raises(ValueError) as caught:
        player(**options)
    assert "secret" not in str(caught.value)


def test_modified_options_are_rejected_before_dispatch(sdk_wire):
    requests, _ = sdk_wire
    p = player()
    p.config["messages"] = []
    with pytest.raises(ValueError, match="Unsupported Ollama options"):
        p.get_response("Choose.")
    del p.config["messages"]
    p.config["host"] = "http://example.invalid"
    with pytest.raises(ValueError, match="host or timeout"):
        p.get_response("Choose.")
    assert requests == []


def test_clone_preserves_settings_with_a_fresh_client(sdk_wire):
    requests, responses = sdk_wire
    p = player(host="http://[::1]:9910", timeout=13, instructions="", context_policy="no_history")
    responses.append(httpx.Response(200, json=reply(prompt_eval_count=2, eval_count=3)))
    p.get_response("First.")
    clone = p.clone()
    assert clone.api_key is None and clone.client is not p.client
    assert clone.describe() == p.describe()
    assert clone.describe()["config"]["host"] == "http://[::1]:9910"
    assert clone.describe()["config"]["timeout"] == 13
    assert clone.instructions == ""
    assert clone.get_stats() == p.get_stats()
    assert len(requests) == 1


@contextmanager
def local_server():
    """Capture the exact HTTP recipient and headers, including redirects or proxy visits."""
    hits = []
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append((self.path, dict(self.headers)))
            status, headers, body = replies.pop(0)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", hits, replies
        finally:
            server.shutdown()
            thread.join()


def test_actual_sdk_ignores_ambient_recipient_auth_and_redirect(monkeypatch):
    secret = "ambient-ollama-secret"
    with local_server() as (host, hits, replies), local_server() as (sink, sink_hits, _):
        for name in ("HTTP_PROXY", "ALL_PROXY", "OLLAMA_HOST"):
            monkeypatch.setenv(name, sink)
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("OLLAMA_API_KEY", secret)
        returned = reply()
        returned["message"]["thinking"] = f"echoed secret {secret}"
        replies.extend([(200, {}, returned), (307, {"Location": sink + "/target"}, {})])
        p = player(host=host, timeout=2, max_retries=0)
        assert p.get_response("Choose.") == "ACTION: GO"
        assert p.last_provider_call["sdk_response"]["assurance"] == "redacted_before_recording"
        with pytest.raises(PlayerResponseUnavailableError) as caught:
            p.get_response("Next.")
        assert caught.value.cause_type == "ResponseError"
        assert sink_hits == []
        assert len(hits) == 2
        for path, headers in hits:
            assert path == "/api/chat"
            assert "authorization" not in {name.lower() for name in headers}
            assert secret not in str(headers)
        assert secret not in json.dumps(p.provider_call_journal.entries())


def test_missing_model_and_stopped_daemon_are_distinct_failures():
    with local_server() as (host, hits, replies):
        replies.extend([(404, {}, {"error": "model unavailable"})] * 2)
        p = player(host=host, timeout=1, max_retries=1, retry_delay=0)
        with pytest.raises(PlayerResponseUnavailableError) as missing_model:
            p.get_response("Choose.")
        assert missing_model.value.cause_type == "ResponseError"
        assert "model unavailable" in missing_model.value.cause_message
        assert [path for path, _ in hits] == ["/api/chat"] * 2
        assert [a["outcome"] for a in p.last_provider_call["attempts"]] == ["failed"] * 2
    # Keep the endpoint reserved without a listener. Reusing the released HTTP
    # server port could race another process, and a refused connect may surface
    # as a timeout on Windows rather than the SDK's wrapped ConnectionError.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stopped_endpoint:
        stopped_endpoint.bind(("127.0.0.1", 0))
        stopped_host = f"http://127.0.0.1:{stopped_endpoint.getsockname()[1]}"
        q = player(host=stopped_host, timeout=1, max_retries=0)
        with pytest.raises(PlayerResponseUnavailableError) as unavailable:
            q.get_response("Choose.")
    assert unavailable.value.cause_type in {"ConnectionError", "ConnectTimeout"}
    assert [a["outcome"] for a in q.last_provider_call["attempts"]] == ["failed"]
    (entry,) = q.provider_call_journal.entries()
    assert entry["provider_outcome"] == "unknown"


@pytest.mark.parametrize("phase", ["handshake", "turn", "conclusion"])
@pytest.mark.parametrize("concurrency", [1, 2])
def test_terminal_error_preserves_only_its_own_response(tmp_path, monkeypatch, phase, concurrency):
    from agentdeck import AgentDeck, AgentDeckConfig, ConclusionPolicy, FixedDamageGame, MockPlayer

    replies = {"handshake": "OK", "turn": "ACTION: ATTACK", "conclusion": "Finished."}
    sdk_client = ollama.Client

    def dispatch(request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        marker = next(mark for mark in replies if mark.upper() in prompt)
        return httpx.Response(
            200, json=reply(replies[marker], done=(marker != phase), eval_count=5)
        )

    monkeypatch.setattr(
        ollama, "Client", lambda **kw: sdk_client(transport=httpx.MockTransport(dispatch), **kw)
    )
    local = player(
        handshake_template="HANDSHAKE", turn_template="TURN", conclusion_template="CONCLUSION"
    )
    config = AgentDeckConfig(
        run_dir=str(tmp_path),
        concurrency=concurrency,
        first_player_policy="fixed",
        conclusion=ConclusionPolicy(enabled=True, mode="specific", player="Local"),
        log_level=None,
        log_file_levels=[],
    )
    with AgentDeck(game=FixedDamageGame(max_health=20, attack_damage=20), session=config) as deck:
        with pytest.raises(ProviderResponseProjectionError):
            deck.play(
                [local, MockPlayer("control", actions=["ATTACK"])], matches=concurrency, seed=7
            )
    records = list(tmp_path.rglob("records/match_*.json"))
    assert records
    for path in records:
        record = json.loads(path.read_text(encoding="utf-8"))
        evidence = record["metadata"]["match"]["failed_provider_response"]
        call = evidence["provider_call"]
        assert call["phase"] == phase and call["match_id"] == record["match_id"]
        assert evidence["usage_info"]["call_id"] == call["call_id"]
        assert call["sdk_response"]["response_text"] == replies[phase]
        assert call["sdk_response"]["response_complete"] is False
        assert record["winner"] == ("Local" if phase == "conclusion" else None)


@pytest.mark.parametrize(
    "bad_options",
    [
        {"host": "http://user:fixture-bearer@127.0.0.1:11434"},
        {"host": "http://127.0.0.1:11434/?private=fixture-bearer"},
        {"headers": {"Authorization": "Bearer fixture-bearer"}},
        {"headers": {"X-Private-Header": "fixture-bearer"}},
    ],
)
def test_preparation_rejects_secrets_before_serializing_the_plan(tmp_path, bad_options):
    from agentdeck import PlayerFactory, prepare_assembly

    kwargs = dict(name="Local", model="fixture", controller=ActionOnlyController())
    factory = PlayerFactory(OllamaPlayer, kwargs)
    kwargs.update(bad_options)
    for action in (factory.describe, factory.create):
        with pytest.raises(ValueError) as caught:
            action()
        assert "fixture-bearer" not in str(caught.value)

    entrypoint = tmp_path / "entry.py"
    entrypoint.write_text(
        "from agentdeck import ActionOnlyController, Assembly, AssemblyRun, FixedDamageGame, OllamaPlayer, PlayerFactory\n"
        "def create_assembly():\n"
        "    cfg = dict(name='Local', model='fixture', controller=ActionOnlyController())\n"
        "    factory = PlayerFactory(OllamaPlayer, cfg)\n"
        f"    cfg.update({bad_options!r})\n"
        "    return Assembly(runs=(AssemblyRun(name='check', game=FixedDamageGame(), players=(factory,)),))\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as caught:
        prepare_assembly(entrypoint)
    assert "fixture-bearer" not in str(caught.value)


def test_ollama_rejects_added_key_before_any_dispatch(sdk_wire):
    captured, _ = sdk_wire
    p = player(max_retries=0)
    p.api_key = "fixture-bearer"
    with pytest.raises((ValueError, PlayerResponseUnavailableError)) as caught:
        p.get_response("OK")
    assert not captured and "fixture-bearer" not in str(caught.value)


def test_cold_sdk_import_failure_distinguishes_environment_from_installation():
    # Exercise the SDK's module-level default Client as well as our lazy import.
    program = (
        "import socket\n"
        "def no_network(*a, **k): raise AssertionError('unexpected network during import')\n"
        "socket.socket.connect = no_network\n"
        "from agentdeck import OllamaPlayer, ActionOnlyController\n"
        "OllamaPlayer('Local', model='fixture', controller=ActionOnlyController())"
    )
    env = dict(os.environ, ALL_PROXY="broken://user:fixture-bearer@127.0.0.1:9")
    result = subprocess.run(
        [sys.executable, "-c", program], env=env, text=True, capture_output=True
    )
    assert result.returncode != 0 and "SDK initialization failed" in result.stderr
    assert "fixture-bearer" not in result.stderr and "Install the Ollama SDK" not in result.stderr
