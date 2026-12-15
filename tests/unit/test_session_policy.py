"""Session policy, seed ownership and Match evidence (PC07–10, PC15, S4/T1)."""

import json
from pathlib import Path

import pytest

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    ConfigurationError,
    FixedDamageGame,
    LogLevel,
    MockPlayer,
    Recorder,
    SessionContext,
)
from agentdeck.core.console import Console
from agentdeck.monitors import Monitor


def _players():
    return [MockPlayer(name, actions=["ATTACK"]) for name in ("A", "B")]


def _match(directory):
    return json.loads(next(Path(directory).glob("match_*.json")).read_bytes())


@pytest.mark.parametrize(
    ("session_seed", "override", "origin"),
    [(None, None, "generated_session_seed"), (42, None, "session_seed"), (42, 0, "play_seed")],
)
def test_checkpoint_reports_original_seed_source(tmp_path, session_seed, override, origin):
    config = AgentDeckConfig(run_dir=str(tmp_path), seed=session_seed, log_level=None)
    with AgentDeck(session=config) as deck:
        deck.run_checkpointed(
            FixedDamageGame(), _players(), checkpoint=tmp_path / "checkpoint.json", seed=override
        )
        record = _match(deck.session.record_directory)
        assert record["seed"] == (deck.seed if override is None else override)
        assert record["metadata"]["execution_configuration"]["resolution"]["seed_source"] == origin


@pytest.mark.parametrize(
    ("kwargs", "location"),
    [
        ({"conclusion": None}, "session.conclusion"),
        ({"conclusion": ConclusionPolicy(enabled="false")}, "session.conclusion.enabled"),
        ({"first_player_policy": []}, "session.first_player_policy"),
    ],
)
def test_malformed_session_policies_have_structured_errors(kwargs, location):
    with pytest.raises(ConfigurationError) as error:
        AgentDeckConfig(**kwargs)
    assert [item.location for item in error.value.diagnostics] == [location]


@pytest.mark.parametrize("use_context", [False, True])
@pytest.mark.parametrize("concurrency", [1, 2])
def test_match_policy_stays_bound_to_activated_session(tmp_path, use_context, concurrency):
    class Observer(Monitor):
        started = False

        def on_console_batch_start(self, event):
            self.started = True

        def __deepcopy__(self, memo):
            raise AssertionError("Live observers cannot be cloned")

    observer = Observer()
    config = AgentDeckConfig(
        run_dir=str(tmp_path),
        log_level=None,
        log_file_levels=[LogLevel.INFO],
        concurrency=concurrency,
        monitors=[observer],
        seed=41,
    )
    owner = SessionContext.create(config) if use_context else config
    with AgentDeck(game=FixedDamageGame(), session=owner) as deck:
        policies = [config, deck.config, deck.session.config, deck.console.config]
        if use_context:
            policies.append(owner.config)
        for policy in policies:
            policy.seed = 99
            policy.max_turns = 1
            policy.provider_call_custody = "durable"
            policy.conclusion.enabled = False
            policy.log_file_levels.clear()
            policy.monitors.clear()
        result = deck.play(_players()).single
        assert result.metadata["turns"] > 1
        assert observer.started
        activation = deck.session.read_record()["activation"]["configuration"]
        record = _match(deck.session.record_directory)
        assert record["metadata"]["execution_configuration"]["session"] == activation
        assert record["metadata"]["session"]["seed"] == record["seed"] == 41
        assert deck.session.config.log_file_levels == [LogLevel.INFO]
        assert deck.session.config.monitors == [observer]
        assert deck.session.max_turns == activation["max_turns"]


def test_reusing_unseeded_config_does_not_reclassify_generated_seed(tmp_path, monkeypatch):
    seeds = iter([251, 967])
    monkeypatch.setattr("agentdeck.core.console._entropy_seed", lambda: next(seeds))
    config = AgentDeckConfig(run_dir=str(tmp_path), log_level=None)
    for expected in (251, 967):
        with AgentDeck(session=config) as deck:
            deck.play(_players(), game=FixedDamageGame())
            record = _match(deck.session.record_directory)
            snapshot = record["metadata"]["execution_configuration"]
            assert snapshot["resolution"]["seed_source"] == "generated_session_seed"
            assert snapshot["session"]["seed"] == deck.seed == expected
            assert config.seed is None


def test_standalone_console_records_effective_seed_override_and_policy(tmp_path):
    config = AgentDeckConfig(run_dir=str(tmp_path), log_level=None, seed=12)
    recorder = Recorder(output_dir=str(tmp_path))
    console = Console(config=config, seed=53, recorder=recorder, spectators=[])
    try:
        config.max_turns = 1
        result = console.run(FixedDamageGame(), _players())[0]
        assert result.metadata["turns"] > 1
        record = _match(console.session_state.record_directory)
        snapshot = record["metadata"]["execution_configuration"]
        assert snapshot["resolution"]["seed_source"] == "console_seed"
        assert snapshot["session"]["seed"] == record["metadata"]["session"]["seed"] == 53
        assert snapshot["session"]["max_turns"] == 1000
        assert config.seed == 12
    finally:
        console.close()


@pytest.mark.parametrize("entry", ["facade", "adopt", "standalone", "bind"])
def test_mutated_logging_is_rejected_before_activation_or_output(tmp_path, entry):
    config = AgentDeckConfig(run_dir=str(tmp_path), log_level=None)
    context = SessionContext.reserve(tmp_path) if entry in ("adopt", "bind") else None
    if entry == "adopt":
        config = context.config
    config.log_level = "warning"
    config.log_file_levels = ["debug"]
    with pytest.raises(ConfigurationError) as caught:
        if entry == "standalone":
            Console(config=config)
        elif entry == "bind":
            context.bind_configuration(config)
        else:
            AgentDeck(session=context or config)
    assert [d.location for d in caught.value.diagnostics] == [
        "session.log_level",
        "session.log_file_levels[0]",
    ]
    assert not list(tmp_path.rglob("activation.json"))
    assert not list(tmp_path.rglob("*.log"))
    if context is None:
        assert not list(tmp_path.iterdir())
    else:
        context.require_unused()
