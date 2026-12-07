"""Verify chosen Battle targets across actual decision inputs, Records and replay."""

import pytest

from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    AgentDeckConfig,
    BattleGame,
    ConclusionPolicy,
    ReasoningController,
    Recorder,
    ReplayEngine,
    Team,
)
from agentdeck.core.types import MatchAbortedError
from agentdeck.players.llm_player import LLMPlayer

ROSTER = ("model-A-AO", "model-B-RC", "model-C-AO", "model-D-RC")


class ScriptedBattlePlayer(LLMPlayer):
    """Run the normal LLM lifecycle with only its inference boundary replaced."""

    PROVIDER = "offline"
    default_model = "scripted"
    api_key_env_var = "UNUSED_FIXTURE_CREDENTIAL"

    def _initialize_client(self):
        self.client = None

    def _make_api_call(self, messages):
        self._capture_sdk_request(
            "fixture.reply", {"messages": messages}, assurance="offline_fixture"
        )
        response = "OK" if self._active_phase == "handshake" else self.config["reply"]
        return response, {"response_complete": True}


def attack(target, reasoning=False):
    return ("REASONING: Test choice.\n" if reasoning else "") + f"ACTION: ATTACK\nTARGET: {target}"


def play(path, *, team_mode=False, second_reply=None):
    a, b, c, d = ROSTER
    game = BattleGame(
        max_health=20,
        attack_damage=20,
        information_level="partial",
        teams=[Team("blue", (a, c)), Team("red", (b, d))] if team_mode else (),
    )
    config = AgentDeckConfig(
        run_dir=str(path),
        first_player_policy="fixed",
        conclusion=ConclusionPolicy(enabled=False),
        monitors=[],
        log_level=None,
        log_file_levels=[],
    )
    players = [
        ScriptedBattlePlayer(
            name,
            reply=reply,
            api_key="offline-fixture-credential",
            controller=ReasoningController() if name.endswith("-RC") else ActionOnlyController(),
            context_policy="no_history",
            max_retries=0,
        )
        for name, reply in zip(
            ROSTER, [attack(c), second_reply or attack(b, True), attack(a), attack(d, True)]
        )
    ]
    with AgentDeck(game=game, session=config) as deck:
        return deck.play(players=players, matches=1, seed=7).single


def recorded_turns(path):
    (file,) = path.rglob("match_*.json")
    record = Recorder.load_match(file)
    return record, [e["data"] for e in record["events"] if e["type"] == "gameplay"]


@pytest.mark.parametrize("team_mode", [False, True], ids=["free-for-all", "two-teams"])
def test_declared_targets_match_effective_prompt_damage_result_and_replay(tmp_path, team_mode):
    a, b, c, d = ROSTER
    result = play(tmp_path, team_mode=team_mode)
    record, turns = recorded_turns(tmp_path)
    attacks = [(a, c), (b, b), (d, d)]
    assert [(turn["player"], turn["action"]["metadata"]["target"]) for turn in turns] == attacks
    for turn, (actor, recipient) in zip(turns, attacks):
        interaction = turn["interaction"]
        assert interaction["response_text"] == attack(recipient, actor in (b, d))
        assert interaction["controller_metadata"]["target"] == recipient
        assert interaction["controller_metadata"]["contract_satisfied"] is True
        resolution = turn["state_after"]["last_resolution"]
        assert (resolution["actor"], resolution["recipient"], resolution["damage"]) == (
            actor,
            recipient,
            20,
        )
        assert turn["state_after"]["last_attack_target"][actor] == recipient
        assert turn["state_before"]["health"][recipient] == 20
        assert turn["state_after"]["health"][recipient] == 0
        call = interaction["provider_call"]
        assert call["context_selection"]["selected_history_messages"] == 0
        (message,) = call["sdk_request"]["arguments"]["messages"]
        prompt = message["content"]
        assert prompt == interaction["prompt_text"]
        assert "TARGET:" in prompt
        living = [name for name in ROSTER if turn["state_before"]["health"][name] > 0]
        assert prompt.split("Living Players:\n")[1].split("\n\n")[0].splitlines() == [
            f"  - {name}" for name in living
        ]
        assert prompt.split("Health:\n")[1].split("\n\n")[0] == "  You: 20"
    # B can see A hit C despite having no history and no private HP for C.
    prompt_b = turns[1]["interaction"]["prompt_text"]
    assert f"  {a}: {c}" in prompt_b.split("Last Attack Target:\n")[1].split("\n\n")[0]
    if team_mode:
        assert result.team_outcomes == {"blue": "win", "red": "loss"}
        assert result.winner is None
    else:
        assert result.winner == a

    class Capture:
        def __init__(self):
            self.attacks = []

        def on_gameplay(self, event):
            self.attacks.append((event.data["player"], event.data["action"]["metadata"]["target"]))

    capture = Capture()
    ReplayEngine(record).replay([capture], speed=0)
    assert capture.attacks == attacks


@pytest.mark.parametrize(
    ("second_reply", "error"),
    [
        ("REASONING: Test choice.\nACTION: ATTACK", MatchAbortedError),
        (attack("unknown", True), ValueError),
        (attack(ROSTER[2], True), ValueError),
    ],
    ids=["missing-target", "unknown-target", "eliminated-target"],
)
def test_failed_attack_preserves_declared_response_and_preceding_kill(
    tmp_path, second_reply, error
):
    a, b, c, d = ROSTER
    with pytest.raises(error):
        play(tmp_path, team_mode=True, second_reply=second_reply)
    record, turns = recorded_turns(tmp_path)
    final = record["final_state"]
    assert final["health"] == {a: 20, b: 20, c: 0, d: 20}
    assert final["turn"] == 2
    assert final["last_attack_target"] == {a: c, b: None, c: None, d: None}
    assert record["winner"] is None
    if error is MatchAbortedError:
        assert len(turns) == 1
        (failed,) = [
            e["data"] for e in record["events"] if e["type"] == "player_action_parse_failed"
        ]
        assert failed["parse_result"]["success"] is False
        assert failed["raw_response"] == second_reply
        assert record["metadata"]["match"]["outcome"] == "aborted"
    else:
        assert len(turns) == 2
        rejected = turns[-1]
        assert rejected["state_before"] == rejected["state_after"]
        assert rejected["action"]["metadata"]["application_error"]["committed"] is False
        assert (
            rejected["interaction"]["controller_metadata"]["target"]
            == second_reply.split("TARGET: ")[1]
        )
        assert rejected["interaction"]["response_text"] == second_reply
        assert record["metadata"]["match"]["outcome"] == "execution_error"
