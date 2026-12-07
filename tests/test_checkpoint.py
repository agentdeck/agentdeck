"""Process-restart and fail-closed acceptance for SPEC-CHECKPOINT."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentdeck import AgentDeck, AgentDeckConfig, CheckpointError, ConclusionPolicy
from agentdeck.core.checkpoint import _CheckpointSession
from agentdeck.core.provider_call_journal import FilesystemProviderCallJournal
from agentdeck.games.examples.fixed_damage import FixedDamageGame
from agentdeck.players import MockPlayer

PROCESS = r"""
import json, os, sys
from dataclasses import asdict
from pathlib import Path
from agentdeck import AgentDeck, AgentDeckConfig, ConclusionPolicy
from agentdeck.controllers import ActionOnlyController
from agentdeck.core.checkpoint import _CheckpointSession
from agentdeck.core.provider_call_journal import FilesystemProviderCallJournal
from agentdeck.games.examples.variable_damage import VariableDamageGame
from agentdeck.players import GPTPlayer, MockPlayer
root, mode, kind = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
root.mkdir(parents=True, exist_ok=True)
if kind != 'mock':
    GPTPlayer._initialize_client = lambda self: None
    def call(self, messages):
        self._capture_sdk_request('responses.create', {'model':self.model, 'messages':messages})
        with (root/'calls.jsonl').open('a') as stream:
            stream.write(json.dumps({'phase':self._active_phase, 'turn':self._active_turn_number, 'messages':messages})+'\n')
        return ('OK' if self._active_phase == 'handshake' else 'ACTION: ATTACK'), {'cost':None,'known_cost':0.02,'tokens_used':10,'prompt_tokens':7,'completion_tokens':3}
    GPTPlayer._make_api_call = call
    players = [GPTPlayer('A', model='stub-model', api_key='secret-test-key', controller=ActionOnlyController(), max_retries=0, context_policy='no_history' if kind == 'no_history' else 'full_history'), MockPlayer('B')]
else:
    players = [MockPlayer('A', actions=['ATTACK', 'POTION', 'ATTACK']), MockPlayer('B')]
if mode == 'crash':
    original = _CheckpointSession.capture
    def capture(self, state):
        original(self, state)
        turns = [event for event in self.saved['runtime']['events'] if event['type'] == 'gameplay']
        if len(turns) == 3:
            os._exit(71)
    _CheckpointSession.capture = capture
config = AgentDeckConfig(run_dir=str(root/mode),log_level=None,seed=123,provider_call_custody='durable',first_player_policy='fixed',conclusion=ConclusionPolicy(enabled=False))
with AgentDeck(session=config,spectators=[],provider_call_journal=FilesystemProviderCallJournal(root/'journal')) as deck:
    result = deck.run_checkpointed(VariableDamageGame(max_health=70),players,checkpoint=root/'checkpoint.json',resume=mode=='resume',seed=None if mode=='resume' else 123)
    (root/'result.json').write_text(json.dumps({'final_state':result.final_state,'events':[asdict(event) for event in result.events if event.type != 'match_end'],'metadata':result.metadata,'players':{player.name: {'history':player.conversation_manager.history_entries(),'tokens':getattr(player,'total_tokens',None),'cost':getattr(player,'total_cost',None),'known_cost':getattr(player,'known_total_cost',None)} for player in players},'record_path':str(Path(deck.session.record_directory)/f"{result.events[0].context['match_id']}.json")}))
"""


def _process(root, mode, kind="mock"):
    return subprocess.run(
        [sys.executable, "-c", PROCESS, str(root), mode, kind], capture_output=True, text=True
    )


@pytest.mark.parametrize("kind", ["mock", "llm", "no_history"])
def test_fresh_process_restores_complete_match_and_record(tmp_path, kind):
    baseline, interrupted = tmp_path / "baseline", tmp_path / "interrupted"
    run = _process(baseline, "start", kind)
    assert run.returncode == 0, run.stderr
    run = _process(interrupted, "crash", kind)
    assert run.returncode == 71, run.stderr
    saved = json.loads((interrupted / "checkpoint.json").read_text())["payload"]
    original_path = Path(saved["record_path"])
    original_bytes = original_path.read_bytes()
    old_calls = (interrupted / "calls.jsonl").read_text().splitlines() if kind != "mock" else []
    run = _process(interrupted, "resume", kind)
    assert run.returncode == 0, run.stderr
    actual = json.loads((interrupted / "result.json").read_text())
    expected = json.loads((baseline / "result.json").read_text())
    assert actual["final_state"] == expected["final_state"]
    assert actual["players"] == expected["players"]
    assert actual["events"][: len(saved["runtime"]["events"])] == saved["runtime"]["events"]
    assert original_path.read_bytes() == original_bytes
    resumed_record = json.loads(Path(actual["record_path"]).read_text())
    baseline_record = json.loads(Path(expected["record_path"]).read_text())
    assert (
        resumed_record["api_usage_summary"]["coverage"]
        == baseline_record["api_usage_summary"]["coverage"]
    )
    assert resumed_record["events"][: len(saved["record"]["events"])] == saved["record"]["events"]
    assert resumed_record["metadata"]["continuations"][-1]["source_record"] == str(original_path)
    assert (
        len([event for event in actual["events"] if event["type"] == "player_handshake_complete"])
        == 2
    )
    assert (
        json.loads((interrupted / "checkpoint.json").read_text())["payload"]["status"] == "complete"
    )
    run = _process(interrupted, "resume", kind)
    assert run.returncode != 0 and "status=complete" in run.stderr
    if kind != "mock":
        calls = (interrupted / "calls.jsonl").read_text().splitlines()
        assert calls[: len(old_calls)] == old_calls
        baseline_calls = (baseline / "calls.jsonl").read_text().splitlines()
        assert len(calls) == len(baseline_calls)
        assert actual["players"]["A"]["cost"] is None
        assert actual["players"]["A"]["known_cost"] > 0
        assert resumed_record["api_usage_summary"]["total_cost"] is None
        assert resumed_record["api_usage_summary"]["total_calls"] == len(calls)
        assert "secret-test-key" not in (interrupted / "checkpoint.json").read_text()


def _deck(tmp_path):
    return AgentDeck(
        session=AgentDeckConfig(
            run_dir=str(tmp_path),
            log_level=None,
            seed=42,
            first_player_policy="fixed",
            provider_call_custody="durable",
        ),
        spectators=[],
        provider_call_journal=FilesystemProviderCallJournal(tmp_path.parent / "journal"),
    )


def _interrupt(tmp_path, monkeypatch):
    checkpoint = tmp_path / "checkpoint.json"
    original = _CheckpointSession.capture

    def capture(self, state):
        original(self, state)
        if any(event["type"] == "gameplay" for event in self.saved["runtime"]["events"]):
            raise KeyboardInterrupt("after committed boundary")

    with monkeypatch.context() as patch:
        patch.setattr(_CheckpointSession, "capture", capture)
        with _deck(tmp_path / "initial") as deck, pytest.raises(KeyboardInterrupt):
            deck.run_checkpointed(
                FixedDamageGame(), [MockPlayer("A"), MockPlayer("B")], checkpoint=checkpoint
            )
    return checkpoint


def _rewrite(checkpoint, mutate):
    document = json.loads(checkpoint.read_text())
    mutate(document["payload"])
    document["payload_sha256"] = hashlib.sha256(
        json.dumps(
            document["payload"],
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    checkpoint.write_text(json.dumps(document))


@pytest.mark.parametrize("state", ["dispatch_started", "response_committed", "attempt_failed"])
def test_post_boundary_provider_dispatch_never_retried(tmp_path, monkeypatch, state):
    checkpoint = _interrupt(tmp_path, monkeypatch)
    saved = json.loads(checkpoint.read_text())["payload"]
    journal = FilesystemProviderCallJournal(tmp_path / "journal")
    call_id = "ambiguous-call"
    journal.begin_attempt(
        call_id=call_id, attempt_index=1, intent={"match_id": saved["runtime"]["match_id"]}
    )
    journal.mark_dispatch_started(call_id=call_id, attempt_index=1, sdk_request={"model": "test"})
    if state == "response_committed":
        journal.commit_response(
            call_id=call_id,
            attempt_index=1,
            provider_call={"call_id": call_id, "sdk_request": {"model": "test"}},
            usage_info={"call_id": call_id},
        )
    elif state == "attempt_failed":
        journal.commit_error(call_id=call_id, attempt_index=1, error={"message": "lost response"})
    before = journal.entries()
    with (
        _deck(tmp_path / "resume") as deck,
        pytest.raises(CheckpointError, match=f"{call_id}/1 is {state}"),
    ):
        deck.run_checkpointed(
            FixedDamageGame(),
            [MockPlayer("A"), MockPlayer("B")],
            checkpoint=checkpoint,
            resume=True,
        )
    assert journal.entries() == before


@pytest.mark.parametrize(
    "mutation",
    [
        lambda p: p["players"]["A"]["conversation"].update(exchange_sequence=999),
        lambda p: p["players"]["A"]["fields"].pop("action_index"),
        lambda p: p["players"]["A"]["conversation"]["history"][0].update(content=None),
        lambda p: p["runtime"].update(rng_state=[]),
        lambda p: p["game_state"].update(_turn_count=-1),
        lambda p: p["configuration"].update(execution_sources_sha256="changed"),
        lambda p: p["usage_state"].update(known_total_tokens=-1),
        lambda p: p["players"]["A"]["fields"]["_last_exchange"]["turn"].update(
            prompt_composition=[]
        ),
        lambda p: p["record"]["api_usage_summary"]["coverage"]["calls"].update(observed=999),
    ],
)
def test_malformed_or_incompatible_resume_rejected_before_response(tmp_path, monkeypatch, mutation):
    checkpoint = _interrupt(tmp_path, monkeypatch)
    _rewrite(checkpoint, mutation)

    def forbidden(*args, **kwargs):
        pytest.fail("Recovery dispatched a response before validating state")

    monkeypatch.setattr(MockPlayer, "get_response", forbidden)
    with _deck(tmp_path / "resume") as deck, pytest.raises(CheckpointError):
        deck.run_checkpointed(
            FixedDamageGame(),
            [MockPlayer("A"), MockPlayer("B")],
            checkpoint=checkpoint,
            resume=True,
        )


def test_support_declaration_not_inherited_and_custom_player_rejected(tmp_path):
    class UndeclaredGame(FixedDamageGame):
        pass

    class CustomPlayer(MockPlayer):
        pass

    with _deck(tmp_path / "unsupported") as deck:
        with pytest.raises(CheckpointError, match="concrete class"):
            deck.run_checkpointed(
                UndeclaredGame(),
                [MockPlayer("A"), MockPlayer("B")],
                checkpoint=tmp_path / "one.json",
            )
        with pytest.raises(CheckpointError, match="Unsupported checkpoint Player"):
            deck.run_checkpointed(
                FixedDamageGame(),
                [CustomPlayer("A"), MockPlayer("B")],
                checkpoint=tmp_path / "two.json",
            )


def test_finalization_window_rejected(tmp_path, monkeypatch):
    checkpoint = tmp_path / "checkpoint.json"
    original = _CheckpointSession.begin_finalization

    def crash(self):
        original(self)
        raise KeyboardInterrupt("finalization interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(_CheckpointSession, "begin_finalization", crash)
        with _deck(tmp_path / "initial") as deck, pytest.raises(KeyboardInterrupt):
            deck.run_checkpointed(
                FixedDamageGame(max_health=20),
                [MockPlayer("A"), MockPlayer("B")],
                checkpoint=checkpoint,
            )
    with (
        _deck(tmp_path / "resume") as deck,
        pytest.raises(CheckpointError, match="status=finalizing"),
    ):
        deck.run_checkpointed(
            FixedDamageGame(max_health=20),
            [MockPlayer("A"), MockPlayer("B")],
            checkpoint=checkpoint,
            resume=True,
        )


def test_malformed_cost_baseline_rejected_before_provider_dispatch(tmp_path):
    run = _process(tmp_path, "crash", "llm")
    assert run.returncode == 71, run.stderr
    before = (tmp_path / "calls.jsonl").read_bytes()
    _rewrite(
        tmp_path / "checkpoint.json",
        lambda p: p["cost_baseline"]["A"].update(known_total_cost="broken"),
    )
    run = _process(tmp_path, "resume", "llm")
    assert run.returncode != 0 and "cost baseline" in run.stderr
    assert (tmp_path / "calls.jsonl").read_bytes() == before


def test_missing_included_custody_rejected(tmp_path):
    run = _process(tmp_path, "crash", "llm")
    assert run.returncode == 71, run.stderr
    before = (tmp_path / "calls.jsonl").read_bytes()
    next((tmp_path / "journal").glob("attempt_*.json")).unlink()
    run = _process(tmp_path, "resume", "llm")
    assert run.returncode != 0 and "included custody is missing or changed" in run.stderr
    assert (tmp_path / "calls.jsonl").read_bytes() == before


def test_writer_lock_and_initialization_window(tmp_path):
    checkpoint = tmp_path / "checkpoint.json"
    with _deck(tmp_path / "first") as first, _deck(tmp_path / "second") as second:
        game, players = FixedDamageGame(), [MockPlayer("A"), MockPlayer("B")]
        with _CheckpointSession(
            first.console, game, players, checkpoint=checkpoint, resume=False, seed=42
        ):
            with pytest.raises(CheckpointError, match="another writer"):
                second.run_checkpointed(game, players, checkpoint=checkpoint, resume=True)
        with pytest.raises(CheckpointError, match="status=initializing"):
            second.run_checkpointed(game, players, checkpoint=checkpoint, resume=True)


def test_forfeit_finalization_window_is_terminal(tmp_path, monkeypatch):
    from agentdeck.core.console import Console
    from agentdeck.core.types import EventType

    checkpoint = tmp_path / "checkpoint.json"
    original = Console._dispatch_event

    def dispatch(self, event_type, **kwargs):
        original(self, event_type, **kwargs)
        if event_type == EventType.MATCH_END:
            raise KeyboardInterrupt("after forfeit Match end")

    with monkeypatch.context() as patch:
        patch.setattr(Console, "_dispatch_event", dispatch)
        with _deck(tmp_path / "initial") as deck, pytest.raises(KeyboardInterrupt):
            deck.run_checkpointed(
                FixedDamageGame(),
                [MockPlayer("A", actions=["INVALID"]), MockPlayer("B")],
                checkpoint=checkpoint,
            )
    with (
        _deck(tmp_path / "resume") as deck,
        pytest.raises(CheckpointError, match="status=finalizing"),
    ):
        deck.run_checkpointed(
            FixedDamageGame(),
            [MockPlayer("A", actions=["INVALID"]), MockPlayer("B")],
            checkpoint=checkpoint,
            resume=True,
        )


def test_provider_sdk_version_mismatch_rejected_before_dispatch(tmp_path):
    run = _process(tmp_path, "crash", "llm")
    assert run.returncode == 71, run.stderr
    before = (tmp_path / "calls.jsonl").read_bytes()
    _rewrite(
        tmp_path / "checkpoint.json",
        lambda p: p["configuration"]["provider_sdk_versions"].update(openai="different-version"),
    )
    run = _process(tmp_path, "resume", "llm")
    assert run.returncode != 0 and "identity mismatch" in run.stderr
    assert (tmp_path / "calls.jsonl").read_bytes() == before


@pytest.mark.parametrize("extra", [{"value": (1, 2)}, {1: "integer key"}])
def test_game_state_must_preserve_json_roundtrip(tmp_path, extra):
    class DeclaredGame(FixedDamageGame):
        CHECKPOINT_SUPPORT = "canonical-state-v1"

        def setup(self, players, seed):
            state = super().setup(players, seed)
            state["extra"] = extra
            return state

    players = [MockPlayer("A"), MockPlayer("B")]
    with (
        _deck(tmp_path / "initial") as deck,
        pytest.raises(CheckpointError, match="changes under JSON"),
    ):
        deck.run_checkpointed(DeclaredGame(), players, checkpoint=tmp_path / "checkpoint.json")
    assert all(player.action_index == 0 for player in players)


def test_checkpoint_completion_requires_terminal_record_delivery(tmp_path, monkeypatch):
    from agentdeck import Recorder

    checkpoint = tmp_path / "terminal-delivery.json"

    def fail_terminal(self, *args, **kwargs):
        raise OSError("injected terminal Record persistence failure")

    monkeypatch.setattr(Recorder, "on_match_end", fail_terminal)
    with _deck(tmp_path / "terminal") as deck:
        with pytest.raises(CheckpointError, match="Record|recording"):
            deck.run_checkpointed(
                FixedDamageGame(max_health=10),
                [MockPlayer("A"), MockPlayer("B")],
                checkpoint=checkpoint,
            )
    payload = json.loads(checkpoint.read_text())["payload"]
    assert payload["status"] == "finalizing"


def test_checkpoint_boundary_rejects_known_incomplete_record(tmp_path, monkeypatch):
    from agentdeck import Recorder

    checkpoint = tmp_path / "boundary-delivery.json"

    def fail_gameplay(self, *args, **kwargs):
        raise OSError("injected gameplay Record delivery failure")

    monkeypatch.setattr(Recorder, "on_gameplay", fail_gameplay)
    with _deck(tmp_path / "boundary") as deck:
        with pytest.raises(CheckpointError, match="Record|recording"):
            deck.run_checkpointed(
                FixedDamageGame(max_health=100),
                [MockPlayer("A"), MockPlayer("B")],
                checkpoint=checkpoint,
            )
    payload = json.loads(checkpoint.read_text())["payload"]
    assert payload["status"] != "complete"
    assert not [e for e in payload["runtime"]["events"] if e["type"] == "gameplay"]


def test_copied_checkpoint_cannot_bypass_active_match_writer(tmp_path):
    import shutil
    import time

    run = _process(tmp_path, "crash", "llm")
    assert run.returncode == 71, run.stderr
    shutil.copyfile(tmp_path / "checkpoint.json", tmp_path / "checkpoint-copy.json")
    before = (tmp_path / "calls.jsonl").read_bytes()
    copied_process = PROCESS.replace(
        "checkpoint=root/'checkpoint.json'", "checkpoint=root/'checkpoint-copy.json'"
    )
    paused_process = PROCESS.replace(
        "    def call(self, messages):",
        """    def call(self, messages):
        import time
        (root/'resume-entered').touch()
        while not (root/'resume-release').exists():
            time.sleep(0.02)""",
    )
    first = subprocess.Popen(
        [sys.executable, "-c", paused_process, str(tmp_path), "resume", "llm"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 15
        while not (tmp_path / "resume-entered").exists():
            if first.poll() is not None or time.monotonic() >= deadline:
                pytest.fail("First continuation did not reach the controlled SDK boundary")
            time.sleep(0.02)
        second = subprocess.run(
            [sys.executable, "-c", copied_process, str(tmp_path), "resume", "llm"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert second.returncode != 0, "Copied checkpoint bypassed the active Match writer"
        assert "writer is already active" in second.stderr
        assert (tmp_path / "calls.jsonl").read_bytes() == before
    finally:
        (tmp_path / "resume-release").touch()
        stdout, stderr = first.communicate(timeout=30)
    assert first.returncode == 0, stderr
    after = (tmp_path / "calls.jsonl").read_bytes()
    # Once the lease is released, new custody must still reject the old snapshot.
    stale = subprocess.run(
        [sys.executable, "-c", copied_process, str(tmp_path), "resume", "llm"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert stale.returncode != 0 and "after the saved boundary" in stale.stderr
    assert (tmp_path / "calls.jsonl").read_bytes() == after


def test_inactive_checkpoint_backup_remains_usable_with_original_custody(tmp_path):
    import shutil

    run = _process(tmp_path, "crash", "llm")
    assert run.returncode == 71, run.stderr
    shutil.copyfile(tmp_path / "checkpoint.json", tmp_path / "checkpoint-copy.json")
    copied_process = PROCESS.replace(
        "checkpoint=root/'checkpoint.json'", "checkpoint=root/'checkpoint-copy.json'"
    )
    resumed = subprocess.run(
        [sys.executable, "-c", copied_process, str(tmp_path), "resume", "llm"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert resumed.returncode == 0, resumed.stderr
    assert (
        json.loads((tmp_path / "checkpoint-copy.json").read_text())["payload"]["status"]
        == "complete"
    )


def test_interrupted_restore_retains_batch_reference_to_continuation_prefix(tmp_path):
    from agentdeck import Recorder

    crashed = _process(tmp_path, "crash", "mock")
    assert crashed.returncode == 71, crashed.stderr
    saved = json.loads((tmp_path / "checkpoint.json").read_text())["payload"]
    script = PROCESS.replace(
        "config = AgentDeckConfig(",
        """original_restore = _CheckpointSession.restore
def stop_after_restore(self, *args):
    original_restore(self, *args)
    os._exit(72)
_CheckpointSession.restore = stop_after_restore
config = AgentDeckConfig(""",
    )
    stopped = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), "resume", "mock"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert stopped.returncode == 72, stopped.stderr
    batch = next((tmp_path / "resume").glob("*/records/batch_*.json"))
    inspected = Recorder.inspect_batch(batch)
    assert inspected["status"] == "inconclusive"
    assert len(inspected["references"]) == 1
    ref = inspected["references"][0]
    assert ref["match_id"] == saved["runtime"]["match_id"]
    assert ref["state"] == "mutable_path"
    assert ref["continuation"]["resumed"] is True
    assert ref["continuation"]["source_record"] == saved["record_path"]
    prefix = json.loads((batch.parent / ref["filename"]).read_text())
    assert prefix["events"] == saved["record"]["events"]


def test_checkpoint_rejects_credential_before_initial_artifact_or_dispatch(tmp_path, monkeypatch):
    from agentdeck import ActionOnlyController, GPTPlayer

    secret = "checkpoint-secret-sentinel-not-for-persistence"
    calls = []
    monkeypatch.setattr(GPTPlayer, "_initialize_client", lambda self: None)

    def call(player, messages):
        calls.append(messages)
        player._capture_sdk_request("synthetic.create", {"messages": messages})
        return "OK", {}

    monkeypatch.setattr(GPTPlayer, "_make_api_call", call)
    game = FixedDamageGame()
    game.note = secret
    player = GPTPlayer(
        "A", model="synthetic", api_key=secret, controller=ActionOnlyController(), max_retries=0
    )
    checkpoint = tmp_path / "checkpoint.json"
    with _deck(tmp_path / "initial") as deck, pytest.raises(CheckpointError, match="credential"):
        deck.run_checkpointed(game, [player, MockPlayer("B")], checkpoint=checkpoint)
    assert calls == []
    assert not checkpoint.exists()
