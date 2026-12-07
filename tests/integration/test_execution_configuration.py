"""PC07-11: resolved configuration through Console, portable Record and replay."""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    ConfigurationError,
    FixedDamageGame,
    MockPlayer,
    Recorder,
    execute_prepared_assembly,
    prepare_assembly,
)
from agentdeck.core.configuration import canonical_bytes
from agentdeck.core.replay import ReplayEngine


class Capture:
    def __init__(self):
        self.configurations = []

    def on_match_start(self, event):
        self.configurations.append(copy.deepcopy(event.data["execution_configuration"]))


class DescribedBinding(ActionOnlyController):
    def describe(self):
        return {"type": type(self).__name__, "allowed_actions": sorted(self._allowed_actions or [])}


def players():
    return [
        MockPlayer(name, actions=["ATTACK"], controller=DescribedBinding()) for name in ["A", "B"]
    ]


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize(
    ("session_seed", "play_seed", "origin"),
    [
        (42, 11, "play_seed"),
        (42, None, "session_seed"),
        (None, None, "generated_session_seed"),
    ],
)
def test_direct_play_configuration_live_record_replay(
    tmp_path, concurrency, session_seed, play_seed, origin
):
    capture = Capture()
    config = AgentDeckConfig(
        run_dir=tmp_path,
        seed=session_seed,
        concurrency=concurrency,
        max_turns=7,
        first_player_policy="fixed",
        fixed_first_player_index=1,
        pairing_policy="paired_side_swap",
        conclusion=ConclusionPolicy(enabled=False),
        log_level=None,
        log_file_levels=[],
    )
    game = FixedDamageGame(max_health=20, attack_damage=20)
    with AgentDeck(game=game, session=config, spectators=[capture]) as deck:
        results = deck.play(players(), matches=2, seed=play_seed)
        record_paths = list(Path(deck.session.record_directory).glob("match_*.json"))
    assert len(capture.configurations) == len(record_paths) == 2
    by_index = {v["resolution"]["match_index"]: v for v in capture.configurations}
    for record_path in record_paths:
        original = record_path.read_bytes()
        record = Recorder.load_match(record_path)
        snapshot = record["metadata"]["execution_configuration"]
        index = snapshot["resolution"]["match_index"]
        assert snapshot == by_index[index]
        assert snapshot["preparation"] is None
        assert snapshot["session"]["max_turns"] == 7
        assert snapshot["session"]["concurrency"] == concurrency
        assert snapshot["session"]["unavailable_match_policy"] == "continue"
        assert snapshot["resolution"]["seed"] == record["seed"]
        assert snapshot["resolution"]["seed_source"] == origin
        assert snapshot["resolution"]["player_order"] == ([1, 0] if index == 0 else [0, 1])
        assert snapshot["resolution"]["player_order_source"] == "console"
        assert snapshot["players"] == record["metadata"]["player_configs"]
        for descriptor in snapshot["players"].values():
            assert descriptor["controller"]["allowed_actions"] == ["ATTACK", "POTION"]
        assert snapshot["game"] == record["metadata"]["game_config"]
        digest_payload = copy.deepcopy(snapshot)
        digest = digest_payload.pop("sha256")
        assert hashlib.sha256(canonical_bytes(digest_payload)).hexdigest() == digest
        # Move a single Record away from its run/package; no sidecar dependency.
        standalone = tmp_path / "standalone.json"
        standalone.write_bytes(original)
        for source in [
            Recorder.load_match(standalone),
            results[index],
        ]:
            replay = Capture()
            ReplayEngine(source).replay([replay], speed=0)
            assert replay.configurations == [snapshot]
        assert record_path.read_bytes() == original
    assert by_index[0]["resolution"]["seed"] == by_index[1]["resolution"]["seed"]


class OwnOrder(FixedDamageGame):
    def get_player_order(self, players, *, rng, match_context):
        return list(players)


class DelegatingOrder(FixedDamageGame):
    def get_player_order(self, players, *, rng, match_context):
        return None


def test_same_result_two_authorities_blocks_before_handshake(tmp_path, monkeypatch):
    roster = players()
    monkeypatch.setattr(
        MockPlayer, "execute_handshake", lambda *a, **k: pytest.fail("handshake called")
    )
    config = AgentDeckConfig(
        run_dir=tmp_path,
        first_player_policy="fixed",
        fixed_first_player_index=0,
        log_level=None,
        log_file_levels=[],
    )
    with AgentDeck(game=OwnOrder(), session=config, spectators=[]) as deck:
        with pytest.raises(ConfigurationError, match="Matching orders do not remove") as caught:
            deck.play(roster)
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "ordering_authority_conflict"
    assert "'first_player_policy': 'fixed'" in diagnostic.message
    assert "return None" in diagnostic.message
    assert not list(tmp_path.rglob("match_*.json"))


def test_override_returning_none_preserves_console_authority(tmp_path):
    capture = Capture()
    with AgentDeck(
        game=DelegatingOrder(max_health=20),
        session=AgentDeckConfig(
            run_dir=tmp_path,
            first_player_policy="fixed",
            fixed_first_player_index=1,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False),
        ),
        spectators=[capture],
    ) as deck:
        deck.play(players(), seed=9)
    assert capture.configurations[0]["resolution"]["player_order"] == [1, 0]
    assert capture.configurations[0]["resolution"]["player_order_source"] == "console"


def test_prepared_record_binds_plan_and_original_descriptor(tmp_path):
    entry = tmp_path / "assembly.py"
    entry.write_text("""
from agentdeck import *
def create_assembly():
    return Assembly([AssemblyRun("declared", FixedDamageGame(max_health=20),
        [PlayerFactory(MockPlayer, {"name": n, "actions": ["ATTACK"]}) for n in ["A", "B"]],
        session=AgentDeckConfig(max_turns=8, seed=10, log_level=None, log_file_levels=[], conclusion=ConclusionPolicy(enabled=False)))])
""")
    prepared = prepare_assembly(entry, output_path=tmp_path / "preparation.json")
    execute_prepared_assembly(entry, prepared, output_root=tmp_path / "execution")
    record = Recorder.load_match(next((tmp_path / "execution").rglob("match_*.json")))
    snapshot = record["metadata"]["execution_configuration"]
    assert snapshot["preparation"]["plan_sha256"] == prepared.plan_sha256
    assert snapshot["preparation"]["run_name"] == "declared"
    assert snapshot["preparation"]["declaration"] == prepared.as_dict()["assembly"]["runs"][0]
    assert snapshot["game_version"] == prepared.as_dict()["assembly"]["runs"][0]["game"]["version"]


def test_old_record_load_does_not_invent_configuration(tmp_path):
    with AgentDeck(
        game=FixedDamageGame(max_health=20),
        session=AgentDeckConfig(
            run_dir=tmp_path,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False),
        ),
        spectators=[],
    ) as deck:
        deck.play(players(), seed=1)
        path = next(Path(deck.session.record_directory).glob("match_*.json"))
    value = json.loads(path.read_bytes())
    del value["metadata"]["execution_configuration"]
    for event in value["events"]:
        event["data"].pop("execution_configuration", None)
    historical = tmp_path / "historical-shape.json"
    historical.write_bytes(canonical_bytes(value))
    before = historical.read_bytes()
    assert "execution_configuration" not in Recorder.load_match(historical)["metadata"]
    assert historical.read_bytes() == before
