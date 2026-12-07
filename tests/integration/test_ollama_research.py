"""Run the installed Ollama SDK against a synthetic daemon, through the public Study API."""

import hashlib
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from agentdeck import (
    FilesystemProviderCallJournal,
    Recorder,
    ReplayEngine,
    StudyExecutionError,
    TokenUsageTracker,
    build_record_corpus,
    derive_evidence,
    execute_prepared_study,
    inspect_provider_call_custody,
    load_measure,
    load_study_execution,
    prepare_measure,
    prepare_study,
    select_study,
)
from agentdeck.debug_viewer import export_debug
from agentdeck.spectators.match_surface import InMemorySink, MatchSurfaceProjector

ASSEMBLY = """
from agentdeck import (
    ActionOnlyController, AgentDeckConfig, Assembly, AssemblyRun, ConclusionPolicy,
    FixedDamageGame, MockPlayer, OllamaPlayer, PlayerFactory,
)

def create_assembly():
    local = PlayerFactory(OllamaPlayer, {
        "name": "local-AO", "model": "gpt-4o-mini", "controller": ActionOnlyController(),
        "host": HOST, "max_retries": 1, "retry_delay": 0, "context_policy": "no_history",
        "instructions": "Use only the observed position.",
        "conclusion_template": "Describe the finished game.",
    })
    bot = PlayerFactory(MockPlayer, {"name": "control", "actions": ["ATTACK"]})
    return Assembly(runs=(AssemblyRun(
        name="duel", game=FixedDamageGame(max_health=20, attack_damage=20),
        players=(local, bot), seed=32, session=AgentDeckConfig(
            first_player_policy="fixed", provider_call_custody=CUSTODY,
            conclusion=ConclusionPolicy(enabled=True, mode="specific", player="local-AO"),
            log_level=None, log_file_levels=[],
        ),
    ),))
"""

STUDY = """
schema_version: 1
study:
  id: ollama-stack
  title: Local chat integration
  question: Can we trace the returned action across the installed stack?
  intent: exploratory
phases: [{id: offline, kind: preflight}]
execution_groups: [{id: main, phase: offline, entrypoint: assembly.py}]
cells: [{id: duel, execution_group: main, assembly_run: duel}]
"""


@pytest.fixture
def daemon():
    requests, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, request))
            if len(requests) > len(replies):
                self.send_error(500, "unexpected inference")
                return
            payload = json.dumps(replies[len(requests) - 1]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests, replies
        finally:
            server.shutdown()
            thread.join()


def _response(text, **fields):
    return {
        "model": "local-tag:resolved",
        "message": {"role": "assistant", "content": text},
        **fields,
    }


def _prepare(tmp_path, host, custody="durable"):
    root = tmp_path / "study"
    root.mkdir()
    (root / "assembly.py").write_text(
        ASSEMBLY.replace("HOST", repr(host)).replace("CUSTODY", repr(custody)), encoding="utf-8"
    )
    manifest = root / "study.yaml"
    manifest.write_text(STUDY, encoding="utf-8")
    (root / "measures.yaml").write_text(
        "schema_version: 1\nmeasures:\n  - id: total-cost\n    implementation: {builtin: total-cost}\n",
        encoding="utf-8",
    )
    return manifest, prepare_study(manifest)


def _embedded(html, identifier):
    match = re.search(
        rf'<script id="{identifier}" type="application/json">(.*?)</script>', html, re.S
    )
    return json.loads(match[1])


@pytest.mark.integration
def test_ollama_study_custody_replay_evidence_and_debug(tmp_path, daemon):
    host, requests, replies = daemon
    replies.extend(
        [
            _response("OK", done=True, prompt_eval_count=0, eval_count=0),
            _response(
                "ACTION: ATTACK",
                done=True,
                done_reason="length",
                prompt_eval_count=11,
                eval_count=2,
            ),
            _response("Reflection", prompt_eval_count=5),  # Missing done and output count.
        ]
    )
    manifest, prepared = _prepare(tmp_path, host)
    assert [dict(row) for row in prepared.provider_requirements] == [
        {"provider": "ollama", "model": "gpt-4o-mini"}
    ]
    assert not requests
    execution = execute_prepared_study(
        manifest, prepared, select_study(prepared, all_groups=True), output_root=tmp_path / "runs"
    )
    assert execution.complete and len(execution.records) == 1
    receipt = execution.records[0]
    source = receipt.path.read_bytes()
    record = json.loads(source)
    assert hashlib.sha256(source).hexdigest() == receipt.record_sha256
    assert record["winner"] == "local-AO" and record["final_state"]["health"]["control"] == 0
    config = record["metadata"]["player_configs"]["local-AO"]
    assert (config["type"], config["provider"], config["model"]) == (
        "OllamaPlayer",
        "ollama",
        "gpt-4o-mini",
    )

    root = next(tmp_path.rglob("provider_calls"))
    entries = FilesystemProviderCallJournal(root).entries()
    journal = {entry["call_id"]: entry for entry in entries}
    assert len(entries) == len(requests) == len(journal) == 3
    events = [e["data"].get("interaction", e["data"]) for e in record["events"]]
    observed = [e for e in events if e.get("provider_call")]
    assert [e["provider_call"]["phase"] for e in observed] == ["handshake", "turn", "conclusion"]
    for event, (path, wire), reply in zip(observed, requests, replies):
        call, usage = event["provider_call"], event["usage_info"]
        assert path == "/api/chat"
        assert wire == {**call["sdk_request"]["arguments"], "tools": []}  # SDK serialization
        assert wire["messages"][0] == {
            "role": "system",
            "content": "Use only the observed position.",
        }
        assert len(wire["messages"]) == 2
        assert call["sdk_response"]["response_text"] == reply["message"]["content"]
        assert call["sdk_response"]["provider_model"] == "local-tag:resolved"
        assert call["sdk_response"].get("response_complete") == reply.get("done")
        assert call["sdk_response"].get("stop_reason") == reply.get("done_reason")
        stored = journal[call["call_id"]]
        assert stored["state"] == "response_committed"
        assert stored["result"]["provider_call"] == call
        assert stored["result"]["usage_info"] == usage
        assert usage["cost"] is None and usage["provider"] == "ollama"
    assert [e["usage_info"].get("tokens") for e in observed] == [0, 13, None]
    summary = record["api_usage_summary"]
    assert summary["total_calls"] == 3 and summary["total_tokens"] is None
    assert summary["known_total_tokens"] == 18
    assert summary["total_prompt_tokens"] == 16 and summary["total_completion_tokens"] is None
    assert summary["total_cost"] is None and summary["known_total_cost"] == 0
    assert not summary.get("reasoning_usage")

    recovered = inspect_provider_call_custody(tmp_path / "runs")
    usage = load_study_execution(execution.receipt_path).as_dict()["usage"]
    assert recovered["usage"] == usage
    assert (usage["calls"], usage["tokens"], usage["cost_usd"], usage["known_cost_usd"]) == (
        3,
        18,
        None,
        0,
    )
    sink = InMemorySink()
    tracker = TokenUsageTracker()
    ReplayEngine(Recorder.load_match(receipt.path)).replay(
        spectators=[MatchSurfaceProjector(sink=sink), tracker], speed=0
    )
    assert tracker.total_calls == 3 and tracker.total_cost is None and tracker.total_tokens is None
    assert len(sink.document["frames"]) == 1

    corpus = build_record_corpus(prepared, cell_ids=["duel"], study_executions=[execution])
    evidence = derive_evidence(
        prepared, prepare_measure(load_measure(manifest.parent, "total-cost")), corpus
    )
    assert (
        evidence.corpus_sha256 == corpus.corpus_sha256 and evidence.derivation_status == "complete"
    )
    assert (
        evidence.results[0].status == "unavailable" and "value" not in evidence.results[0].as_dict()
    )
    html_path = tmp_path / "ollama-debug.html"
    export_debug([receipt.path], html_path)
    html = html_path.read_text(encoding="utf-8")
    assert next(iter(_embedded(html, "poc-files").values())).encode() == source
    assert next(iter(_embedded(html, "debug-surfaces").values()))["surface"] == sink.document
    assert len(requests) == 3 and receipt.path.read_bytes() == source


@pytest.mark.integration
@pytest.mark.parametrize("custody", ["durable", "volatile"])
@pytest.mark.parametrize("failed_phase", ["handshake", "turn", "conclusion"])
def test_nonfinal_ollama_response_in_original_record(tmp_path, daemon, custody, failed_phase):
    host, requests, replies = daemon
    phases = ["handshake", "turn", "conclusion"]
    failed_at = phases.index(failed_phase)
    texts = ["OK", "ACTION: ATTACK", "Reflection"]
    for index, text in enumerate(texts[: failed_at + 1]):
        replies.append(_response(text, done=index < failed_at, prompt_eval_count=3, eval_count=4))
    manifest, prepared = _prepare(tmp_path, host, custody)
    try:
        execution = execute_prepared_study(
            manifest,
            prepared,
            select_study(prepared, all_groups=True),
            output_root=tmp_path / "runs",
        )
    except StudyExecutionError as exc:
        execution = exc.execution
    assert len(requests) == len(replies) and len(execution.records) == 1
    receipt = execution.records[0]
    record = json.loads(receipt.path.read_bytes())
    actions = [e for e in record["events"] if e["type"] == "gameplay"]
    terminal = failed_phase == "conclusion"
    assert len(actions) == int(terminal)
    assert record["winner"] == ("local-AO" if terminal else None)
    assert record["final_state"]["health"]["control"] == (0 if terminal else 20)
    rejected = record["metadata"]["match"]["failed_provider_response"]
    call = rejected["provider_call"]
    assert (call["player"], call["phase"]) == ("local-AO", failed_phase)
    assert call["sdk_response"]["response_text"] == texts[failed_at]
    assert (
        call["sdk_response"]["response_complete"] is False
        and call["sdk_response"]["projection_error"]
    )
    assert rejected["usage_info"]["tokens"] == 7
    summary = record["api_usage_summary"]
    assert (summary["total_calls"], summary["total_tokens"], summary["total_cost"]) == (
        len(replies),
        len(replies) * 7,
        None,
    )
    journals = list(tmp_path.rglob("provider_calls"))
    if custody == "durable":
        entries = FilesystemProviderCallJournal(journals[0]).entries()
        failed = next(e for e in entries if e["call_id"] == call["call_id"])
        assert failed["state"] == "response_committed" and failed["result"] == rejected
    else:
        assert not journals
    recovered = inspect_provider_call_custody(tmp_path / "runs")
    assert recovered["outcome_unknown"] == 0
    assert recovered["usage"]["calls"] == len(replies) and recovered["usage"]["tokens"] == 7 * len(
        replies
    )
    study_usage = load_study_execution(execution.receipt_path).as_dict()["usage"]
    assert {key: value for key, value in study_usage.items() if key != "coverage"} == {
        key: value for key, value in recovered["usage"].items() if key != "coverage"
    }
    # The selected Study failed, while custody can close every locally returned call.
    assert study_usage["coverage"]["calls"]["stream_complete"] is False
    assert recovered["usage"]["coverage"]["calls"]["stream_complete"] is True
    assert study_usage["coverage"]["calls"]["observed"] == len(replies)

    tracker = TokenUsageTracker()
    ReplayEngine(Recorder.load_match(receipt.path)).replay(spectators=[tracker], speed=0)
    assert (tracker.total_calls, tracker.total_tokens, tracker.total_cost) == (
        len(replies),
        7 * len(replies),
        None,
    )
    html_path = tmp_path / "rejected-debug.html"
    export_debug([receipt.path], html_path)
    html = html_path.read_text(encoding="utf-8")
    surface = next(iter(_embedded(html, "debug-surfaces").values()))["surface"]
    assert len(surface["frames"]) == len(actions)
    assert surface["match"]["metadata"]["failed_provider_response"] == rejected
    assert next(iter(_embedded(html, "poc-files").values())).encode() == receipt.path.read_bytes()
    assert len(requests) == len(replies)
