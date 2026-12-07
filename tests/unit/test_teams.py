"""Fixed Game affiliations preserve identity without owning executable Players."""

import copy
from dataclasses import FrozenInstanceError
import json

import pytest

from agentdeck import FixedDamageGame, Game, GameStatus, Team
from agentdeck.core.mechanics import TurnBasedGame
from agentdeck.core.types import ParseFailurePolicy


class CooperativeProbe(TurnBasedGame):
    """A minimal non-combat owner of the generic team capability."""

    instructions = "Choose READY."
    allowed_actions = ["READY"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def setup(self, players, seed):
        return {"teams": self.setup_teams(players), "ready": False}

    def update(self, game_state, player, action, *, rng):
        return {**game_state, "ready": True}

    def status(self, game_state):
        return GameStatus(
            is_over=game_state["ready"],
            team_outcomes={"crew": "success"} if game_state["ready"] else {},
        )

    def get_view(self, game_state, player):
        return copy.deepcopy(game_state)


def test_team_freezes_members_and_keeps_display_name_separate():
    members = ["model-a", "model-b"]
    team = Team("stable-id", members, name="Display Label")
    members.append("outsider")
    assert team.members == ("model-a", "model-b")
    with pytest.raises(FrozenInstanceError):
        team.name = "changed"
    payload = team.as_dict()
    payload["members"].clear()
    assert team.as_dict() == {
        "id": "stable-id",
        "name": "Display Label",
        "members": ["model-a", "model-b"],
    }
    assert Team("fallback", ("model-a",)).as_dict()["name"] == "fallback"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"id": "", "members": ("a",)},
        {"id": "crew", "members": ()},
        {"id": "crew", "members": "a"},
        {"id": "crew", "members": ("a", "a")},
        {"id": "crew", "members": ("a", None)},
        {"id": "crew", "members": ("a",), "name": " "},
    ],
)
def test_invalid_team_description_is_rejected(kwargs):
    with pytest.raises(ValueError):
        Team(**kwargs)


def test_base_game_accepts_one_team_and_unaffiliated_players():
    game = CooperativeProbe(teams=[Team("crew", ("a", "b"))])
    state = game.setup(["a", "b", "observer"], seed=42)
    assert state == {
        "teams": [{"id": "crew", "name": "crew", "members": ["a", "b"]}],
        "ready": False,
    }
    assert game.describe()["config"]["teams"] == state["teams"]
    assert game.on_action_parse_failure("a", None, None) == ParseFailurePolicy.ABORT_MATCH
    assert isinstance(game.teams, tuple)
    with pytest.raises(AttributeError):
        game.teams = ()
    state["teams"][0]["members"].clear()
    assert game.setup(["a", "b", "observer"], seed=42)["teams"][0]["members"] == ["a", "b"]
    json.dumps(game.describe(), allow_nan=False)


def test_team_identity_is_independent_of_player_order():
    game = CooperativeProbe(teams=[Team("crew", ("a", "b"))])
    assert game.setup_teams(["a", "b"]) == game.setup_teams(["b", "a"])
    assert copy.deepcopy(game).teams == game.teams


def test_unknown_and_duplicate_members_fail_at_setup():
    game = CooperativeProbe(teams=[Team("crew", ("a", "unknown"))])
    with pytest.raises(ValueError, match="unknown Player"):
        game.setup(["a", "b"], seed=42)
    duplicate = CooperativeProbe(teams=[Team("one", ("a",)), Team("two", ("a", "b"))])
    with pytest.raises(ValueError, match="more than one team"):
        duplicate.setup(["a", "b"], seed=42)
    with pytest.raises(ValueError, match="IDs must be unique"):
        CooperativeProbe(teams=[Team("crew", ("a",)), Team("crew", ("b",))])
    with pytest.raises(ValueError, match="Team descriptions"):
        CooperativeProbe(teams=[{"id": "crew", "members": ["a"]}])


def test_legacy_game_does_not_acquire_team_configuration_or_rules():
    game = FixedDamageGame()
    assert game.teams == ()
    assert "teams" not in game.describe()["config"]
    assert game.on_action_parse_failure("a", None, None) == ParseFailurePolicy.FORFEIT
    with pytest.raises(TypeError):
        FixedDamageGame(teams=[Team("crew", ("a", "b"))])
    assert Game.setup_teams(game, ["a", "b"]) == []


def test_legacy_constructor_without_super_keeps_descriptor_and_failure_policy():
    class LegacyGame(CooperativeProbe):
        def __init__(self):
            self.custom_option = 42

    game = LegacyGame()
    assert game.teams == ()
    assert game.describe()["config"] == {"custom_option": 42}
    assert game.setup_teams(["a", "b"]) == []
    assert game.on_action_parse_failure("a", None, None) == ParseFailurePolicy.FORFEIT
