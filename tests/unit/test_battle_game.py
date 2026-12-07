"""Observable rules and effective inputs for configurable BattleGame combat."""

import copy
import json

import pytest

from agentdeck import (
    ActionOnlyController,
    ActionResult,
    AgentDeck,
    AgentDeckConfig,
    BattleGame,
    ConclusionPolicy,
    MockPlayer,
    ReasoningController,
    Team,
    TextRenderer,
)
from agentdeck.core.types import ParseFailurePolicy, RandomGenerator

NAMES = ["model-a-AO", "model-b-AO", "model-b-RC", "model-a-RC"]


def make_game(**kwargs):
    return BattleGame(max_health=40, attack_damage=20, potion_heal=20, starting_potions=1, **kwargs)


def fixed_teams():
    return [Team("blue", (NAMES[0], NAMES[2])), Team("red", (NAMES[1], NAMES[3]))]


def act(game, state, player, choice, rng=None, *, target=None):
    return game.update(
        state,
        player,
        ActionResult(
            action=choice,
            metadata={"target": target} if target is not None else {},
        ),
        rng=rng or RandomGenerator(42),
    )


def run_game(tmp_path, game, *, turns=20):
    # This script explicitly chooses the same recipients as the old rotation.
    scripted_targets = {
        NAMES[0]: [NAMES[1], NAMES[1], NAMES[2]],
        NAMES[1]: [NAMES[2]],
        NAMES[2]: [NAMES[3], NAMES[3]],
        NAMES[3]: [NAMES[0]],
    }

    class ScriptedAttacker(MockPlayer):
        def get_response(self, prompt):
            response = super().get_response(prompt)
            if response == "OK":
                return response
            return f"{response}\nTARGET: {scripted_targets[self.name][self.action_index - 1]}"

    config = AgentDeckConfig(
        run_dir=str(tmp_path),
        seed=42,
        first_player_policy="fixed",
        fixed_first_player_index=0,
        max_turns=turns,
        conclusion=ConclusionPolicy(enabled=False),
        monitors=[],
        log_level=None,
        log_file_levels=[],
    )
    players = [
        ScriptedAttacker(
            name,
            actions=["ATTACK"],
            controller=ReasoningController() if name.endswith("-RC") else ActionOnlyController(),
        )
        for name in NAMES
    ]
    with AgentDeck(game=game, session=config) as deck:
        return deck.play(players=players, matches=1, seed=42).single


def test_four_player_attack_rotation_and_actual_no_history_input(tmp_path):
    game = make_game()
    result = run_game(tmp_path, game)
    steps = [event.data for event in result.events if event.type == "gameplay"]
    expected = [NAMES[i] for i in [0, 1, 2, 3, 0, 2, 0]]
    recipients = [NAMES[i] for i in [1, 2, 3, 0, 1, 3, 2]]
    assert [step["player"] for step in steps] == expected
    assert [step["state_after"]["last_resolution"]["recipient"] for step in steps] == recipients
    assert result.winner == NAMES[0]
    assert result.final_state["health"] == dict(zip(NAMES, [20, 0, 0, 0]))
    for step in steps:
        # Rules are present in this decision alone, regardless of retained history.
        prompt = step["interaction"]["prompt_text"]
        assert game.instructions in prompt
        assert "Allowed actions: ATTACK, POTION" in prompt
        assert step["state_after"]["last_resolution"]["recipient"] in prompt
        assert "last living Player wins" in prompt
        assert step["state_before"]["health"][step["player"]] > 0


def test_team_win_does_not_invent_individual_winner_with_eliminated_member(tmp_path):
    game = make_game(teams=fixed_teams())
    result = run_game(tmp_path, game)
    assert result.winner is None
    assert result.team_outcomes == {"blue": "win", "red": "loss"}
    assert result.final_state["health"][NAMES[0]] > 0
    assert result.final_state["health"][NAMES[1]] == 0
    state = game.setup(NAMES, 42)
    state["health"] = dict(zip(NAMES, [20, 0, 0, 0]))
    status = game.status(state)
    assert status.is_over and status.winner is None
    assert status.team_outcomes == {"blue": "win", "red": "loss"}
    assert state["teams"][0]["members"] == [NAMES[0], NAMES[2]]


def test_help_spends_actor_inventory_and_heals_only_the_displayed_ally():
    game = make_game(teams=fixed_teams())
    state = game.setup(NAMES, 42)
    state["health"][NAMES[0]] = 20
    state["health"][NAMES[2]] = 25
    before = copy.deepcopy(state)
    view = game.get_view(state, NAMES[0])
    assert view["living_players"] == NAMES
    assert view["help_target"] == NAMES[2]
    assert view["potion_recipient"] == NAMES[0]
    assert view["your_team"] == "blue"
    assert "your own potions" in view["rules"] and "last team" in view["rules"]
    after = act(game, state, NAMES[0], "HELP")
    assert state == before
    assert after["health"][NAMES[2]] == 40
    assert after["health"][NAMES[0]] == 20
    assert after["potions"][NAMES[0]] == 0
    assert after["potions"][NAMES[2]] == 1
    assert after["last_resolution"]["healing"] == 15
    assert after["last_resolution"]["damage"] == 0
    self_heal = act(game, state, NAMES[0], "POTION")
    assert self_heal["health"][NAMES[0]] == 40
    assert self_heal["health"][NAMES[2]] == 25
    assert self_heal["potions"][NAMES[0]] == 0


def test_four_opening_attacks_create_equal_self_and_ally_healing_opportunities():
    game = make_game(teams=fixed_teams())
    state = game.setup(NAMES, 42)
    for index, player in enumerate(NAMES):
        state = act(game, state, player, "ATTACK", target=NAMES[(index + 1) % len(NAMES)])
    assert state["health"] == dict.fromkeys(NAMES, 20)
    before = copy.deepcopy(state)
    self_heal = act(game, state, NAMES[0], "POTION")
    ally_heal = act(game, state, NAMES[0], "HELP")
    assert self_heal["last_resolution"]["healing"] == 20
    assert ally_heal["last_resolution"]["healing"] == 20
    assert self_heal["health"][NAMES[0]] == ally_heal["health"][NAMES[2]] == 40
    assert self_heal["potions"][NAMES[0]] == ally_heal["potions"][NAMES[0]] == 0
    assert self_heal["potions"][NAMES[2]] == ally_heal["potions"][NAMES[2]] == 1
    assert state == before


@pytest.mark.parametrize("missing", ["ally", "potion"])
def test_help_without_recipient_or_inventory_consumes_turn_without_spending(missing):
    game = make_game(teams=fixed_teams())
    state = game.setup(NAMES, 42)
    if missing == "ally":
        state["health"][NAMES[2]] = 0
    else:
        state["potions"][NAMES[0]] = 0
    before = copy.deepcopy(state)
    after = act(game, state, NAMES[0], "HELP")
    assert state == before
    assert after["health"] == before["health"]
    assert after["potions"] == before["potions"]
    assert after["turn"] == before["turn"] + 1
    assert after["last_resolution"]["healing"] == 0
    if missing == "ally":
        assert after["last_resolution"]["recipient"] is None


def test_healing_at_full_health_spends_potion_without_inventing_hp_gain():
    game = make_game(teams=fixed_teams())
    state = game.setup(NAMES, 42)
    after = act(game, state, NAMES[0], "HELP")
    assert after["health"] == state["health"]
    assert after["potions"][NAMES[0]] == 0
    assert after["last_resolution"]["healing"] == 0


def test_partial_view_preserves_public_team_facts_without_resolution_hp_leak():
    game = make_game(teams=fixed_teams(), information_level="partial")
    state = game.setup(NAMES, 42)
    state["health"][NAMES[1]] = 27
    state = act(game, state, NAMES[0], "ATTACK", target=NAMES[1])
    before = copy.deepcopy(state)
    view = game.get_view(state, NAMES[2])
    assert view["health"] == {NAMES[2]: 40}
    assert view["potions"] == {NAMES[2]: 1}
    assert view["living_players"] == NAMES
    assert view["teams"] == state["teams"]
    assert "last_resolution" not in view
    assert view["last_attack_target"][NAMES[0]] == NAMES[1]
    view["last_action"][NAMES[0]] = "corrupted"
    view["last_attack_target"][NAMES[0]] = "corrupted"
    view["teams"][0]["members"].clear()
    view["seat_order"].reverse()
    assert state == before


def test_elimination_wraparound_skips_dead_players_in_turn_order():
    game = make_game(teams=fixed_teams())
    state = game.setup(NAMES, 42)
    state["health"][NAMES[0]] = 0
    state = act(game, state, NAMES[3], "ATTACK", target=NAMES[2])
    assert state["last_resolution"]["recipient"] == NAMES[2]
    assert (
        game.get_current_player(state, NAMES, rng=RandomGenerator(42), match_context=None)
        == NAMES[1]
    )
    state["_turn_count"] = 1
    state["_first_player_idx"] = 0
    state["last_resolution"] = None
    assert (
        game.get_current_player(state, NAMES, rng=RandomGenerator(42), match_context=None)
        == NAMES[1]
    )


def test_variable_damage_is_seeded_and_fixed_damage_avoids_rng():
    game = BattleGame(attack_damage=(10, 30))
    state = game.setup(NAMES, 42)
    first = act(game, state, NAMES[0], "ATTACK", RandomGenerator(93), target=NAMES[2])
    second = act(game, state, NAMES[0], "ATTACK", RandomGenerator(93), target=NAMES[2])
    assert first == second
    assert 10 <= first["last_resolution"]["sampled_damage"] <= 30
    assert json.loads(json.dumps(game.describe()))["config"]["attack_damage"] == [10, 30]

    class NoRandomness:
        def randint(self, *_):
            raise AssertionError("Fixed damage or healing must not sample")

    fixed = BattleGame(max_health=10, attack_damage=20)
    fixed_state = fixed.setup(NAMES, 42)
    attacked = act(fixed, fixed_state, NAMES[0], "ATTACK", NoRandomness(), target=NAMES[1])
    assert attacked["last_resolution"]["sampled_damage"] == 20
    assert attacked["last_resolution"]["damage"] == 10
    act(game, state, NAMES[0], "POTION", NoRandomness())
    with pytest.raises(ValueError, match="exact name"):
        act(game, state, NAMES[0], "ATTACK", NoRandomness(), target="not in roster")


@pytest.mark.parametrize("healing", ["POTION", "HELP"])
def test_nonattack_only_clears_the_acting_players_public_attack_target(healing):
    game = make_game(teams=fixed_teams())
    state = game.setup(NAMES, 42)
    state = act(game, state, NAMES[0], "ATTACK", target=NAMES[2])
    state = act(game, state, NAMES[1], "ATTACK", target=NAMES[3])
    after = act(game, state, NAMES[0], healing)
    view = game.get_view(after, NAMES[3])
    assert view["last_action"][NAMES[0]] == healing
    assert view["last_attack_target"] == dict(zip(NAMES, [None, NAMES[3], None, None]))


def test_player_can_copy_a_target_with_line_breaks_from_the_rendered_view():
    names = ["attacker", '  rival\n"blue" ']
    game = make_game()
    state = game.setup(names, 42)
    controller = ActionOnlyController()
    controller.bind_game(game)
    rendered = TextRenderer().render(game.get_view(state, names[0]), player=names[0]).text
    literal = json.dumps(names[1])
    assert f"  - {literal}\n" in rendered.split("Target Literals:\n")[1]
    action = controller.parse(f"ACTION: ATTACK\nTARGET: {literal}").to_action_result()
    after = game.update(state, names[0], action, rng=RandomGenerator(42))
    assert after["last_resolution"]["recipient"] == names[1]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_health": True},
        {"potion_heal": 0},
        {"starting_potions": -1},
        {"starting_potions": False},
        {"attack_damage": True},
        {"attack_damage": (30, 10)},
        {"attack_damage": (1, False)},
        {"attack_damage": (10,)},
        {"attack_damage": [10, 20]},
        {"information_level": "private"},
    ],
)
def test_invalid_configuration_rejected_before_execution(kwargs):
    with pytest.raises(ValueError):
        BattleGame(**kwargs)


def test_invalid_roster_and_team_coverage_fail_before_play():
    for names in ([], ["only"], ["a", "a"], ["a", " "]):
        with pytest.raises(ValueError, match="at least 2"):
            BattleGame().setup(names, 42)
    with pytest.raises(ValueError, match="at least 2 teams"):
        BattleGame(teams=[Team("crew", tuple(NAMES))]).setup(NAMES, 42)
    with pytest.raises(ValueError, match="cover every Player"):
        BattleGame(teams=[Team("blue", (NAMES[0],)), Team("red", (NAMES[1],))]).setup(NAMES, 42)
    unequal = BattleGame(teams=[Team("blue", (NAMES[0],)), Team("red", tuple(NAMES[1:]))])
    assert len(unequal.setup(NAMES, 42)["teams"][1]["members"]) == 3


def test_invalid_or_eliminated_actor_rejected_without_state_changes():
    game = make_game()
    state = game.setup(NAMES, 42)
    state["health"][NAMES[1]] = 0
    before = copy.deepcopy(state)
    for actor, action, reason in (
        ("unknown", "ATTACK", "Unknown Player"),
        (NAMES[1], "ATTACK", "Eliminated Player"),
        (NAMES[0], "HELP", "Invalid action"),
    ):
        with pytest.raises(ValueError, match=reason):
            act(game, state, actor, action)
    assert state == before


def test_mutated_teams_and_inconsistent_state_are_rejected():
    game = make_game(teams=fixed_teams())
    state = game.setup(NAMES, 42)
    state["teams"][0]["members"].pop()
    with pytest.raises(ValueError, match="configured teams"):
        game.validate_state(state)
    state = game.setup(NAMES, 42)
    state["health"][NAMES[0]] = -1
    with pytest.raises(ValueError, match="HP"):
        game.validate_state(state)


def test_dead_all_draw_is_explicit_for_teams():
    game = make_game(teams=fixed_teams())
    state = game.setup(NAMES, 42)
    state["health"] = dict.fromkeys(NAMES, 0)
    assert game.status(state).team_outcomes == {"blue": "draw", "red": "draw"}
    assert game.status(state).winner is None


def test_turn_limit_is_inconclusive_and_parse_failure_has_no_forfeit_winner(tmp_path):
    game = make_game(teams=fixed_teams())
    result = run_game(tmp_path, game, turns=1)
    assert result.metadata["truncated_by_max_turns"]
    assert result.winner is None and not result.team_outcomes
    assert game.on_action_parse_failure(NAMES[0], None, None) == ParseFailurePolicy.ABORT_MATCH
    assert (
        make_game().on_action_parse_failure(NAMES[0], None, None) == ParseFailurePolicy.ABORT_MATCH
    )
