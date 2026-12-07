"""Composition negatives through native preparation, recording and replay; no providers."""

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    MockPlayer,
    PlayerFactory,
    Recorder,
    SessionContext,
    prepare_assembly,
    execute_prepared_assembly,
    AssemblyExecutionError,
)
from agentdeck.core.composition import code_identity
from agentdeck.core.prompt_builder import PromptBuilder
from agentdeck.core.replay import ReplayEngine
from agentdeck.core.types import LifecyclePhase, RenderResult
from agentdeck.games.examples.hangman import HangmanGame
from agentdeck.players import ClaudePlayer, GPTPlayer
from agentdeck.players.llm_player import LLMPlayer


class CountingFormat(ActionOnlyController):
    def __init__(self):
        super().__init__()
        self.calls = 0
        self.handshake_calls = 0

    def get_format_instructions(self):
        self.calls += 1
        return super().get_format_instructions() + f"\nformat-call-{self.calls}"

    def get_handshake_format_instructions(self):
        self.handshake_calls += 1
        return (
            super().get_handshake_format_instructions() + f"\nhandshake-call-{self.handshake_calls}"
        )


class LocalTransport(LLMPlayer):
    default_model = "synthetic-only"

    def _get_api_key_from_env(self):
        return "synthetic-not-a-credential"

    def _initialize_client(self):
        self.requests = []
        self.index = 0

    def _make_api_call(self, messages):
        self.requests.append(copy.deepcopy(messages))
        self._capture_sdk_request("synthetic.create", {"messages": messages})
        if self._active_phase == "turn":
            text = "ACTION: " + "CAT"[self.index % 3]
            self.index += 1
        elif self._active_phase == "conclusion":
            text = "Finished."
        else:
            text = "OK"
        return text, {}  # Deliberately no usage; response must still survive.


class InvalidLocalTransport(LocalTransport):
    def _make_api_call(self, messages):
        text, metadata = super()._make_api_call(messages)
        return ("not an action" if self._active_phase == "turn" else text), metadata


class Capture:
    def __init__(self):
        self.events = []

    def on_player_handshake_complete(self, event):
        self._capture("handshake", event)

    def on_gameplay(self, event):
        self._capture("turn", event)

    def on_player_conclusion(self, event):
        self._capture("conclusion", event)

    def _capture(self, phase, event):
        data = copy.deepcopy(event.data)
        data.setdefault("match_id", event.context.get("match_id"))
        self.events.append((phase, data))


def run_game(root, players, *, concurrency=1, conclusion=True):
    live = Capture()
    with AgentDeck(
        game=HangmanGame(word_list=["CAT"]),
        spectators=[live],
        session=AgentDeckConfig(
            run_dir=root,
            seed=41,
            max_turns=5,
            concurrency=concurrency,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=conclusion),
        ),
    ) as deck:
        result = deck.play(players, matches=concurrency)
        producer = deck.session.producer
    assert result.recording_health["status"] == "complete"
    paths = sorted(root.rglob("match_*.json"))
    return paths, producer, live


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("override", [False, True])
def test_selected_templates_through_record_replay_and_parallel_clone(
    tmp_path, concurrency, override
):
    raw = b"SOURCE\r\n{game_view}\r\n{controller_format}\r\n"
    file = tmp_path / "turn.txt"
    file.write_bytes(raw)
    player = LocalTransport(
        "Same alias",
        prompt="System instruction A",
        controller=CountingFormat(),
        handshake_template=(
            "EXPLICIT {game_instructions} {handshake_controller_format}" if override else None
        ),
        turn_template=file,
        conclusion_template="AFTER {outcome}",
    )
    file.unlink()  # Clones and later composition must use the loaded source, not reread it.
    paths, producer, live = run_game(tmp_path / "run", [player], concurrency=concurrency)
    for path in paths:
        record = Recorder.load_match(path)
        config = record["metadata"]["execution_configuration"]
        assert config["producer"] == producer
        p = config["players"][player.name]
        assert p["system_instruction"] == "System instruction A"
        hs = p["composition"]["handshake"]
        assert hs["origin"]["kind"] == ("inline" if override else "game_default")
        assert hs["text"] == p["templates"]["handshake"]
        assert p["composition"]["turn"]["origin"]["content_utf8"].encode() == raw
        assert p["composition"]["turn"]["origin"]["sha256"] == hashlib.sha256(raw).hexdigest()
        handshake = next(
            e["data"] for e in record["events"] if e["type"] == "player_handshake_complete"
        )
        assert handshake["prompt_composition"]["text"] == hs["text"]
        assert handshake["prompt_composition"]["sha256"] == hs["sha256"]
        assert "format-call-1" in handshake["prompt_text"] or override
        assert "handshake-call-1" in handshake["controller_format"]
        assert handshake["controller_format"] in handshake["prompt_text"]
        turns = [e["data"]["interaction"] for e in record["events"] if e["type"] == "gameplay"]
        assert len(turns) == 3
        for number, interaction in enumerate(turns, start=2):
            composition = interaction["prompt_composition"]
            assert interaction["template_id"] == composition["template_id"] == "turn"
            assert composition["inputs"]["controller_format"] == interaction["controller_format"]
            assert f"format-call-{number}" in interaction["controller_format"]
            assert interaction["controller_format"] in interaction["prompt_text"]
            assert "\r" not in composition["text"]
            assert composition["origin"]["content_utf8"].encode() == raw
        ending = next(e["data"] for e in record["events"] if e["type"] == "player_conclusion")
        assert ending["prompt_composition"]["text"] == "AFTER {outcome}"
        # SDK input carries the same observed composition and separate system instruction.
        for data in [handshake, *turns, ending]:
            call = data["provider_call"]
            assert call["composed_input"]["prompt_composition"] == data["prompt_composition"]
            assert call["composed_input"]["instructions"] == "System instruction A"
            assert all(
                message["role"] != "system" for message in call["composed_input"]["messages"]
            )
        replay = Capture()
        ReplayEngine(record).replay([replay], speed=0)
        original = [entry for entry in live.events if entry[1].get("match_id") == path.stem]

        # Replay data may add lifecycle compatibility fields; observed composition is exact.
        def compositions(events):
            return [
                (phase, data.get("interaction", data).get("prompt_composition"))
                for phase, data in events
            ]

        assert compositions(replay.events) == compositions(original)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_parse_failure_retains_actual_template_without_retry_for_metadata(tmp_path, concurrency):
    paths, _, _ = run_game(
        tmp_path,
        [InvalidLocalTransport("P", controller=ActionOnlyController())],
        concurrency=concurrency,
        conclusion=False,
    )
    for path in paths:
        record = Recorder.load_match(path)
        failures = [
            e["data"] for e in record["events"] if e["type"] == "player_action_parse_failed"
        ]
        assert failures
        assert failures[0]["prompt_composition"]["text"] == PromptBuilder.DEFAULT_TURN
        assert (
            failures[0]["provider_call"]["composed_input"]["prompt_composition"]
            == failures[0]["prompt_composition"]
        )


def test_dynamic_description_never_evaluates_and_cannot_claim_default_template():
    calls = []

    def dynamic(ctx):
        calls.append("dynamic")
        return "actual dynamic text"

    def bound(ctx):
        calls.append("bound")
        return "actual bound value"

    builder = PromptBuilder.from_function(dynamic)
    assert builder.describe_selection(LifecyclePhase.TURN)["kind"] == "dynamic_function"
    assert builder.describe_selection(LifecyclePhase.TURN)["text"] is None
    assert calls == []
    bundle = builder.compose(
        phase=LifecyclePhase.TURN, render_result=RenderResult("view"), controller_format="format"
    )
    assert calls == ["dynamic"]
    assert bundle.text == "actual dynamic text"
    assert bundle.metadata["composition"]["implementation"]["sha256"]
    builder = PromptBuilder(turn_template="{custom}").bind("custom", bound)
    assert builder.describe()["phases"]["turn"]["kind"] == "template_with_bindings"
    assert calls == ["dynamic"]
    assert (
        builder.compose(
            phase=LifecyclePhase.TURN, render_result=RenderResult("view"), controller_format=""
        ).text
        == "actual bound value"
    )
    assert calls == ["dynamic", "bound"]
    assert code_identity(len)["sha256"] is None
    assert (
        code_identity(CountingFormat().get_format_instructions)["scope"] == "function_source_only"
    )


def test_system_instructions_and_adapter_defaults_are_offline_comparable(monkeypatch):
    for cls in (ClaudePlayer, GPTPlayer):
        monkeypatch.setattr(cls, "_initialize_client", lambda self: None)
    a = ClaudePlayer(
        "P",
        api_key="synthetic",
        controller=ActionOnlyController(),
        model="claude-sonnet-5",
        prompt="Instruction A",
        max_tokens=None,
    )
    b = ClaudePlayer(
        "P",
        api_key="synthetic",
        controller=ActionOnlyController(),
        model="claude-sonnet-5",
        prompt="Instruction B",
        max_tokens=None,
    )
    assert a.describe()["system_instruction"] != b.describe()["system_instruction"]
    assert a.describe()["request_defaults"]["max_tokens"] == {
        "declared": None,
        "effective": 4096,
        "origin": "adapter",
    }
    c = GPTPlayer(
        "P",
        api_key="synthetic",
        controller=ActionOnlyController(),
        model="gpt-4o-mini",
        max_tokens=None,
    )
    assert (
        c.describe()["request_defaults"]["max_tokens"]["origin"] == "omitted_remote_default_unknown"
    )
    b.max_tokens = 128
    assert b.describe()["request_defaults"]["max_tokens"]["origin"] == "player"
    assert (
        MockPlayer("P", actions=["A"]).describe()["actions"]
        != MockPlayer("P", actions=["B"]).describe()["actions"]
    )


FILE_ASSEMBLY = """
from pathlib import Path
from agentdeck import *
from agentdeck.games.examples.hangman import HangmanGame
def create_assembly():
    return Assembly([AssemblyRun("letters", HangmanGame(word_list=["CAT"]),
        [PlayerFactory(MockPlayer, {"name": "P", "actions": list("CAT"),
            "turn_template": Path("turn.txt"), "conclusion_template": None})],
        seed=41, session=AgentDeckConfig(seed=41, log_level=None, log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False)))])
"""


def write_assembly(root, raw=b"A\r\n{game_view}\r\n{controller_format}\r\n"):
    root.mkdir(parents=True, exist_ok=True)
    entry = root / "assembly.py"
    entry.write_text(FILE_ASSEMBLY)
    (root / "turn.txt").write_bytes(raw)
    return entry


def test_file_preparation_no_player_portable_and_preserves_original_plan(tmp_path, monkeypatch):
    entry = write_assembly(tmp_path / "source")
    raw = (entry.parent / "turn.txt").read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(
            MockPlayer,
            "__init__",
            lambda *a, **k: pytest.fail("Player constructed during preparation"),
        )
        a = prepare_assembly(entry)
    source = a.as_dict()["assembly"]["runs"][0]["players"][0]["template_sources"]["turn_template"]
    assert source["content_utf8"].encode() == raw
    assert source["path"] == "turn.txt"
    assert {p.path for p in a.artifacts} == {"assembly.py", "turn.txt"}
    relocated = tmp_path / "relocated"
    shutil.copytree(entry.parent, relocated)
    assert prepare_assembly(relocated / entry.name).plan_sha256 == a.plan_sha256
    session = SessionContext.reserve(tmp_path / "output")
    session.preserve_plan(a)
    saved = list(session.directory.glob("prepared/*.json"))
    assert len(saved) == 1
    original = saved[0].read_bytes()
    (entry.parent / "turn.txt").write_text("B {game_view} {controller_format}")
    b = prepare_assembly(entry)
    session.preserve_plan(b)
    assert a.plan_sha256 != b.plan_sha256
    assert saved[0].read_bytes() == original
    with monkeypatch.context() as patch:
        patch.setattr(
            MockPlayer,
            "__init__",
            lambda *a, **k: pytest.fail("Player constructed after source mismatch"),
        )
        with pytest.raises(ValueError, match="changed before execution"):
            execute_prepared_assembly(entry, a, output_root=tmp_path / "blocked")
    result = execute_prepared_assembly(relocated / entry.name, a, output_root=tmp_path / "executed")
    assert result.complete
    record = Recorder.load_match(next((tmp_path / "executed").rglob("match_*.json")))
    origin = record["metadata"]["execution_configuration"]["players"]["P"]["composition"]["turn"][
        "origin"
    ]
    assert origin == source


def test_file_outside_source_root_rejected_and_constructor_race_blocked(tmp_path, monkeypatch):
    entry = write_assembly(tmp_path / "source")
    external = tmp_path / "outside.txt"
    external.write_text("{game_view}")
    entry.write_text(FILE_ASSEMBLY.replace('Path("turn.txt")', 'Path("../outside.txt")'))
    with pytest.raises(ValueError, match="outside|inside"):
        prepare_assembly(entry)
    entry.write_text(FILE_ASSEMBLY)
    a = prepare_assembly(entry)
    original_init = MockPlayer.__init__

    def changing_init(self, *args, **kwargs):
        kwargs["turn_template"].write_text("CHANGED {game_view}")
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(MockPlayer, "__init__", changing_init)
    monkeypatch.setattr(
        MockPlayer, "get_response", lambda *a, **k: pytest.fail("inference after mismatch")
    )
    with pytest.raises(AssemblyExecutionError, match="differs from loaded"):
        execute_prepared_assembly(entry, a, output_root=tmp_path / "blocked")
    assert not list((tmp_path / "blocked").rglob("match_*.json"))


def test_loaded_source_replacement_is_not_attributed_to_original_file(tmp_path):
    file = tmp_path / "turn.txt"
    file.write_text("original")
    builder = PromptBuilder(turn_template=file, conclusion_template=None)
    builder._turn_template = "replacement"
    selection = builder.describe_selection(LifecyclePhase.TURN)
    assert selection["origin"] == {"kind": "in_memory_override"}
    assert selection["text"] == "replacement"
    assert builder.describe_selection(LifecyclePhase.CONCLUSION)["kind"] == "disabled"
