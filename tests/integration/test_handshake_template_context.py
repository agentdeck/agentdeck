"""Native handshake identity through text, human/model transport, Record and replay.

All response sources are local. Returning OK is not the assertion: inspect the
exact prompt, blocks and transmitted messages independently of that response.
"""

import copy
import hashlib

import pytest

from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    HumanPlayer,
    Recorder,
)
from agentdeck.core.mechanics.turn_based import TurnBasedGame
from agentdeck.core.prompt_builder import PromptBuilder
from agentdeck.core.replay import ReplayEngine
from agentdeck.core.types import GameStatus, HandshakeContext, LifecyclePhase, RenderResult
from agentdeck.games.examples.archivist_choice import ArchivistChoiceGame
from agentdeck.games.examples.fixed_damage import FixedDamageGame
from agentdeck.games.examples.hangman import HangmanGame
from agentdeck.games.examples.variable_damage import VariableDamageGame
from agentdeck.players.llm_player import LLMPlayer

NAMES = ("North", "South", "East {literal}")


class ThreeSeats(TurnBasedGame):
    instructions = "Each participant may PASS once. Rules mention South literally."
    allowed_actions = ["PASS"]

    @property
    def default_handshake_template(self):
        return PromptBuilder.DEFAULT_HANDSHAKE

    def on_action_parse_failure(self, player, error, turn_context):
        from agentdeck.core.types import ParseFailurePolicy

        return ParseFailurePolicy.ABORT_MATCH

    def setup(self, players, seed):
        return {"players": list(players), "seen": [], "secret": "HIDDEN-CANARY"}

    def get_view(self, game_state, player):
        return {"remaining": len(game_state["players"]) - len(game_state["seen"])}

    def update(self, game_state, player, action, *, rng):
        state = copy.deepcopy(game_state)
        assert action.action == "PASS"
        state["seen"].append(player)
        return state

    def status(self, game_state):
        return GameStatus(is_over=len(game_state["seen"]) == len(game_state["players"]))


class LocalModel(LLMPlayer):
    default_model = "synthetic-only"

    def _get_api_key_from_env(self):
        return "synthetic-not-a-credential"

    def _initialize_client(self):
        pass

    def _make_api_call(self, messages):
        self._capture_sdk_request(
            "synthetic.create", {"instructions": self.instructions, "messages": messages}
        )
        return ("ACTION: PASS" if self._active_phase == "turn" else "OK"), {}


def context(name):
    return HandshakeContext(
        match_id="match-context",
        player_name=name,
        opponent_names=[n for n in NAMES if n != name],
        game_name="ThreeSeats",
        seed=990087,
        metadata={
            "game_instructions": ThreeSeats.instructions + " Nested {player_name} stays literal.",
            "player_instructions": "Use the role assigned in the view.",
            "secret": "METADATA-CANARY",
        },
    )


@pytest.mark.parametrize("name", NAMES)
def test_native_handshake_identity_is_available_without_response_or_text_rewriting(name):
    received = []
    player = HumanPlayer(name, controller=ActionOnlyController(), response_reader=received.append)
    bundle = player.build_handshake_bundle(context(name))
    assert received == []
    assert f"Your participant name is {name}." in bundle.text
    assert "Rules mention South literally." in bundle.text
    assert "Nested {player_name} stays literal." in bundle.text
    blocks = {b.key: b.content for b in bundle.blocks}
    assert blocks["player_name"] == name
    assert blocks["player_instructions"] == "Use the role assigned in the view."
    assert "METADATA-CANARY" not in bundle.text
    assert "990087" not in bundle.text
    assert bundle.text.index("When gameplay begins") < bundle.text.index("ACTION:")
    assert bundle.text.index("For this initial acknowledgement:") < bundle.text.rindex("OK")


def test_authored_template_provider_precedence_and_custom_composition_remain_explicit():
    player = HumanPlayer(
        "North", controller=ActionOnlyController(), handshake_template="{player_name}|{unknown}"
    )
    ctx = context("North")
    ctx.metadata["default_handshake_template"] = "IGNORED GAME DEFAULT"
    assert player.build_handshake_bundle(ctx).text == "North|"
    player.prompt_builder.bind("player_name", lambda c: "alias-" + c.extras["player_name"])
    assert player.build_handshake_bundle(ctx).text == "alias-North|"
    player.prompt_builder = PromptBuilder.from_function(lambda c: c.extras["player_name"])
    assert player.build_handshake_bundle(ctx).text == "North"


def test_omitted_identity_and_unrelated_metadata_are_not_injected():
    player = HumanPlayer(
        "North",
        controller=ActionOnlyController(),
        handshake_template="Literal North|{opponent_names}|{seed}|{secret}|{handshake_controller_format}",
    )
    bundle = player.build_handshake_bundle(context("South"))
    assert bundle.text.startswith("Literal North||||")
    assert "Your participant name" not in bundle.text
    assert "METADATA-CANARY" not in bundle.text


def test_direct_builder_cannot_infer_a_player_and_respects_explicit_extras():
    builder = PromptBuilder(handshake_template="{player_name}")
    args = dict(
        phase=LifecyclePhase.HANDSHAKE, render_result=RenderResult(text=""), controller_format=""
    )
    assert builder.compose(**args).text == ""
    assert (
        builder.compose(**args, extras={"player_name": "Caller supplied"}).text == "Caller supplied"
    )


@pytest.mark.parametrize(
    "game",
    [
        FixedDamageGame(),
        VariableDamageGame(),
        HangmanGame(),
        ArchivistChoiceGame(),
    ],
)
def test_authored_game_default_is_preserved_and_explicit_standard_template_supplies_identity(game):
    player = HumanPlayer("Inspector", controller=ActionOnlyController())
    player.controller.bind_game(game)
    ctx = context("Inspector")
    ctx.metadata["default_handshake_template"] = game.default_handshake_template
    bundle = player.build_handshake_bundle(ctx)
    # A Game-authored template still determines its content. No hidden prefixing.
    assert "player_name" not in {b.key for b in bundle.blocks}
    assert "Your participant name" not in bundle.text
    assert bundle.metadata["composition"]["text"] == game.default_handshake_template
    assert bundle.metadata["composition"]["origin"]["kind"] == "game_default"

    player = HumanPlayer(
        "Inspector",
        controller=ActionOnlyController(),
        handshake_template=PromptBuilder.DEFAULT_HANDSHAKE,
    )
    player.controller.bind_game(game)
    bundle = player.build_handshake_bundle(ctx)
    assert "Your participant name is Inspector." in bundle.text
    assert bundle.text.index("When gameplay begins") < bundle.text.index("ACTION:")
    assert bundle.text.index("For this initial acknowledgement:") < bundle.text.rindex("OK")
    assert "Use the role assigned in the view." in bundle.text
    assert bundle.metadata["composition"]["origin"]["kind"] == "inline"


class Handshakes:
    def __init__(self):
        self.entries = []

    def on_player_handshake_complete(self, event):
        self.entries.append(copy.deepcopy(event.data))


@pytest.mark.parametrize("concurrency", [1, 2])
def test_each_native_player_receives_its_identity_in_record_transport_and_replay(
    tmp_path, concurrency
):
    live = Handshakes()
    players = [
        LocalModel(n, controller=ActionOnlyController(), prompt="Separate system text")
        for n in NAMES
    ]
    with AgentDeck(
        game=ThreeSeats(),
        spectators=[live],
        session=AgentDeckConfig(
            run_dir=tmp_path,
            seed=91,
            max_turns=8,
            concurrency=concurrency,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False),
        ),
    ) as deck:
        results = deck.play(players, matches=concurrency)
    assert results.recording_health["status"] == "complete"
    paths = sorted(tmp_path.rglob("match_*.json"))
    assert len(paths) == concurrency
    for path in paths:
        record = Recorder.load_match(path)
        events = [e["data"] for e in record["events"] if e["type"] == "player_handshake_complete"]
        assert {e["player"] for e in events} == set(NAMES)
        for e in events:
            expected = f"Your participant name is {e['player']}."
            assert expected in e["prompt_text"]
            assert "HIDDEN-CANARY" not in e["prompt_text"]
            assert {b["key"]: b["content"] for b in e["prompt_blocks"]}["player_name"] == e[
                "player"
            ]
            composition = e["prompt_composition"]
            assert hashlib.sha256(composition["text"].encode()).hexdigest() == composition["sha256"]
            selected = record["metadata"]["execution_configuration"]["players"][e["player"]][
                "composition"
            ]["handshake"]
            assert selected["text"] == composition["text"]
            messages = e["provider_call"]["sdk_request"]["arguments"]["messages"]
            assert messages == [{"role": "user", "content": e["prompt_text"]}]
            assert (
                e["provider_call"]["sdk_request"]["arguments"]["instructions"]
                == "Separate system text"
            )
            assert e["provider_call"]["composed_input"]["instructions"] == "Separate system text"
        replay = Handshakes()
        ReplayEngine(record).replay([replay], speed=0)
        assert [(e["player"], e["prompt_text"], e["prompt_blocks"]) for e in replay.entries] == [
            (e["player"], e["prompt_text"], e["prompt_blocks"]) for e in events
        ]
    assert len(live.entries) == 3 * concurrency


def test_human_receives_the_same_native_identity_and_controller_contract(tmp_path):
    prompts = []

    def reader(prompt):
        prompts.append(prompt)
        return "OK" if "ready to begin" in prompt else "ACTION: PASS"

    with AgentDeck(
        game=ThreeSeats(),
        session=AgentDeckConfig(
            run_dir=tmp_path,
            seed=91,
            max_turns=8,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False),
        ),
    ) as deck:
        results = deck.play(
            [HumanPlayer("Human", controller=ActionOnlyController(), response_reader=reader)]
        )
    assert results.recording_health["status"] == "complete"
    assert len(prompts) == 2
    assert "Your participant name is Human." in prompts[0]
    record = Recorder.load_match(next(tmp_path.rglob("match_*.json")))
    event = next(e["data"] for e in record["events"] if e["type"] == "player_handshake_complete")
    assert event["prompt_text"] == prompts[0]
