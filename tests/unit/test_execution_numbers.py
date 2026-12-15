"""B1/B2 and PC07: reject invalid counts and seeds before execution leaves evidence."""

import pytest

from agentdeck import AgentDeck, AgentDeckConfig, ConfigurationError, FixedDamageGame, MockPlayer
from agentdeck.core.console import Console


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("seed", 3.5),
        ("seed", True),
        ("seed", "42"),
        ("max_turns", 1.5),
        ("concurrency", True),
        ("concurrency", "4"),
        ("fixed_first_player_index", 0.5),
    ],
)
def test_session_rejects_unusable_numeric_policies(field, value):
    with pytest.raises(ConfigurationError) as error:
        AgentDeckConfig(**{field: value})
    assert [d.location for d in error.value.diagnostics] == [f"session.{field}"]


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({"matches": True}, ValueError),
        ({"matches": 1.5}, ValueError),
        ({"seed": True}, TypeError),
        ({"seed": 1.5}, TypeError),
    ],
)
def test_invalid_batch_leaves_no_started_batch_or_record(tmp_path, direct, arguments, error):
    config = AgentDeckConfig(run_dir=str(tmp_path), log_level=None)
    with AgentDeck(session=config) as deck:
        play = deck.console.run if direct else deck.play
        with pytest.raises(error):
            play(game=FixedDamageGame(), players=[MockPlayer("A"), MockPlayer("B")], **arguments)
        assert deck.session.read_record()["batches"] == []
    assert not list(tmp_path.rglob("batch_*.json"))
    assert not list(tmp_path.rglob("match_*.json"))


def test_console_rejects_invalid_seed_override_before_creating_session(tmp_path):
    with pytest.raises(TypeError, match="seed"):
        Console(config=AgentDeckConfig(run_dir=str(tmp_path)), seed=0.5)
    assert not list(tmp_path.iterdir())


def test_invalid_checkpoint_seed_cannot_occupy_checkpoint_path(tmp_path):
    checkpoint = tmp_path / "checkpoint.json"
    with AgentDeck(session=AgentDeckConfig(run_dir=str(tmp_path), log_level=None)) as deck:
        with pytest.raises(TypeError, match="seed"):
            deck.run_checkpointed(
                FixedDamageGame(),
                [MockPlayer("A"), MockPlayer("B")],
                checkpoint=checkpoint,
                seed=True,
            )
        assert deck.session.read_record()["batches"] == []
    assert not checkpoint.exists()
