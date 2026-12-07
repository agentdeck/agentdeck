"""Logging configuration obeys SPEC-AGENTDECK §4 and shared PC05/PC07 validation."""

import json
import logging
from pathlib import Path

import pytest

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    ConfigurationError,
    FixedDamageGame,
    LogLevel,
    MockPlayer,
    PlayerFactory,
    validate_assembly,
)


@pytest.mark.parametrize("value", ["warning", "info", "debug", logging.WARNING, False, [], {}])
def test_invalid_console_level_is_rejected_at_configuration_construction(tmp_path, value):
    run_dir = tmp_path / "must-not-be-created"
    with pytest.raises(ConfigurationError) as caught:
        AgentDeckConfig(run_dir=str(run_dir), log_level=value)

    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "invalid_log_level"
    assert diagnostic.location == "session.log_level"
    assert diagnostic.severity == "error"
    assert all(
        option in diagnostic.message for option in ("LogLevel.INFO", "LogLevel.DEBUG", "None")
    )
    assert not run_dir.exists()


@pytest.mark.parametrize(
    ("value", "location"),
    [
        ("debug", "session.log_file_levels"),
        (logging.DEBUG, "session.log_file_levels"),
        ({"debug": True}, "session.log_file_levels"),
        (["warning"], "session.log_file_levels[0]"),
        ([LogLevel.INFO, "debug"], "session.log_file_levels[1]"),
        ([None], "session.log_file_levels[0]"),
    ],
)
def test_invalid_file_levels_have_structured_configuration_diagnostics(tmp_path, value, location):
    run_dir = tmp_path / "must-not-be-created"
    with pytest.raises(ConfigurationError) as caught:
        AgentDeckConfig(run_dir=str(run_dir), log_file_levels=value)

    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.location == location
    assert diagnostic.severity == "error"
    assert "LogLevel.INFO" in diagnostic.message and "LogLevel.DEBUG" in diagnostic.message
    assert not run_dir.exists()


def test_all_invalid_logging_fields_are_reported_together():
    with pytest.raises(ConfigurationError) as caught:
        AgentDeckConfig(log_level="warning", log_file_levels=["debug", None])

    assert [d.location for d in caught.value.diagnostics] == [
        "session.log_level",
        "session.log_file_levels[0]",
        "session.log_file_levels[1]",
    ]


@pytest.mark.parametrize(
    ("console_level", "file_levels"),
    [(LogLevel.INFO, None), (LogLevel.DEBUG, [LogLevel.INFO, LogLevel.DEBUG]), (None, [])],
)
def test_supported_logging_values_keep_their_meaning(console_level, file_levels):
    config = AgentDeckConfig(log_level=console_level, log_file_levels=file_levels)
    assert config.log_level is console_level
    assert config.log_file_levels == file_levels


def test_preparation_rechecks_logging_values_changed_after_construction(tmp_path, monkeypatch):
    entrypoint = tmp_path / "assembly.py"
    entrypoint.write_text(
        "from agentdeck import Assembly, AssemblyRun, AgentDeckConfig, FixedDamageGame, "
        "LogLevel, MockPlayer, PlayerFactory\n"
        "def create_assembly():\n"
        "    config = AgentDeckConfig()\n"
        "    config.log_level = 'warning'\n"
        "    config.log_file_levels = [LogLevel.INFO, 'debug']\n"
        "    return Assembly(runs=[AssemblyRun(name='logging', game=FixedDamageGame(),\n"
        "        players=[PlayerFactory(MockPlayer, {'name': n}) for n in ['A', 'B']],\n"
        "        session=config)])\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(PlayerFactory, "create", lambda _: pytest.fail("Player construction"))

    report = validate_assembly(entrypoint)

    assert not report.ready and report.prepared is None
    assert {d.location for d in report.diagnostics if d.severity == "error"} == {
        "assembly.runs[0].session.log_level",
        "assembly.runs[0].session.log_file_levels[1]",
    }
    assert not list(tmp_path.rglob("match_*.json"))


def test_quiet_console_preserves_results_records_and_default_file_logs(tmp_path, capsys):
    outcomes = []
    for name, level in [("visible", LogLevel.INFO), ("quiet", None)]:
        config = AgentDeckConfig(
            seed=41, run_dir=str(tmp_path / name), log_level=level, monitors=[]
        )
        with AgentDeck(
            game=FixedDamageGame(max_health=20, attack_damage=20), session=config
        ) as deck:
            matches = deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
            record_dir = Path(deck.session.record_directory)
            log_dir = Path(deck.session.log_directory)
            deck.logger.warning("logging-contract-warning")
            print("caller output stays visible")

        captured = capsys.readouterr()
        assert captured.out == "caller output stays visible\n"
        assert bool(captured.err) is (level is not None)
        assert {p.name for p in log_dir.glob("*.log")} == {"info.log", "debug.log"}
        for path in log_dir.glob("*.log"):
            assert "logging-contract-warning" in path.read_text(encoding="utf-8")

        records = [
            json.loads(p.read_text(encoding="utf-8")) for p in record_dir.glob("match_*.json")
        ]
        assert len(records) == len(matches) == 2
        assert all(any(e["type"] == "gameplay" for e in record["events"]) for record in records)
        assert sorted(record["winner"] for record in records) == sorted(m.winner for m in matches)
        outcomes.append([(m.winner, m.final_state) for m in matches])

    assert outcomes[0] == outcomes[1]
