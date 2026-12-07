"""Actual Core lifecycle and SDK adapters; only the external transport is synthetic."""

import copy
import socket
from types import SimpleNamespace as NS

import pytest

from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    AgentDeckConfig,
    Choice,
    ChoiceGame,
    ClaudePlayer,
    ConclusionPolicy,
    GameStatus,
    GeminiPlayer,
    GPTPlayer,
    OllamaPlayer,
    InteractionContractError,
    ParseResult,
    Recorder,
    ResolvedInteraction,
    ResponseContract,
)
from agentdeck.core.interaction import check_prompt, sdk_current_text


class ResourceGame(ChoiceGame):
    instructions = "Choose a permitted attempt. Your secret target is not revealed."
    # Deliberately describes future syntax, and has no acknowledgement placeholder.
    default_handshake_template = "{game_instructions}\nLater gameplay uses ACTION: SPEND."

    def on_action_parse_failure(self, player, error, turn_context):
        from agentdeck.core.types import ParseFailurePolicy

        return ParseFailurePolicy.ABORT_MATCH

    def setup(self, players, seed):
        return {
            "stock": dict.fromkeys(players, 2),
            "counts": dict.fromkeys(players, 0),
            "secret": seed,
        }

    def get_view(self, state, player):
        return {"stock": state["stock"][player], "count": state["counts"][player]}

    def get_choices(self, view, player):
        return ([Choice("SPEND", "Spend one unit")] if view["stock"] else []) + [
            Choice("WAIT", "Keep stock")
        ]

    def update(self, state, player, action, *, rng):
        result = copy.deepcopy(state)
        if action.action == "SPEND":
            assert result["stock"][player] > 0
            result["stock"][player] -= 1
        result["counts"][player] += 1
        return result

    def status(self, state):
        return GameStatus(is_over=all(n == 3 for n in state["counts"].values()))


@pytest.fixture
def offline(monkeypatch):
    captured = []

    def forbidden(*args, **kwargs):
        raise AssertionError("External network is forbidden in these tests")

    monkeypatch.setattr(socket.socket, "connect", forbidden)

    def initialize(player):
        def create(**kwargs):
            interaction = player._active_interaction
            if interaction is None:
                assert player._active_phase == "conclusion"
                captured.append(
                    (player.name, "conclusion", copy.deepcopy(player._pending_sdk_request), None)
                )
                return NS(
                    id="synthetic",
                    model=player.model,
                    output_text="Finished",
                    output=[],
                    usage=None,
                    status="completed",
                )
            answer = (
                "OK"
                if interaction.contract.phase == "handshake"
                else "ACTION: " + interaction.contract.choices[0].action
            )
            observed = copy.deepcopy(player._pending_sdk_request)
            captured.append((player.name, player._active_phase, observed, interaction.as_dict()))
            if isinstance(player, OllamaPlayer):
                from ollama import ChatResponse

                return ChatResponse(
                    model=player.model, done=True, message={"role": "assistant", "content": answer}
                )
            return NS(
                id="synthetic",
                model=player.model,
                output_text=answer,
                output=[],
                text=answer,
                content=[NS(type="text", text=answer)],
                usage=None,
                usage_metadata=None,
                candidates=[],
                status="completed",
                stop_reason="end_turn",
            )

        player.client = NS(
            chat=create,
            responses=NS(create=create),
            messages=NS(create=create),
            models=NS(generate_content=create),
        )

    for cls in (GPTPlayer, ClaudePlayer, GeminiPlayer, OllamaPlayer):
        monkeypatch.setattr(cls, "_initialize_client", initialize)
    return captured


def config(path, concurrency=1):
    return AgentDeckConfig(
        run_dir=path,
        seed=37,
        concurrency=concurrency,
        conclusion=ConclusionPolicy(enabled=False),
        log_level=None,
        log_file_levels=[],
        first_player_policy="fixed",
        fixed_first_player_index=0,
    )


def players(cls=GPTPlayer):
    return [
        cls(
            name=n,
            model="offline-test",
            api_key=None if cls is OllamaPlayer else "synthetic-placeholder",
            controller=ActionOnlyController(),
            **({"project_id": "offline-project"} if cls is GeminiPlayer else {}),
        )
        for n in ("North", "South")
    ]


@pytest.mark.parametrize("cls", [GPTPlayer, ClaudePlayer, GeminiPlayer, OllamaPlayer])
@pytest.mark.parametrize("concurrency", [1, 2])
def test_real_lifecycle_adapters_choices_history_and_records(tmp_path, offline, cls, concurrency):
    with AgentDeck(
        game=ResourceGame(), session=config(tmp_path, concurrency), spectators=[]
    ) as deck:
        results = deck.play(players(cls), matches=2)
    assert len(results) == 2
    assert results.recording_health["status"] == "complete"
    assert len(offline) == 16  # two handshakes + six decisions per match; no terminal call
    for name, phase, request, raw in offline:
        resolved = ResolvedInteraction.from_dict(raw)
        assert resolved.player == name and resolved.contract.phase == phase
        text = sdk_current_text(request["method"], request["arguments"])
        check_prompt(text, resolved)
        if phase == "handshake":
            assert "Later gameplay uses ACTION: SPEND." in text
            assert "Reply with exactly 'OK'" in text
        else:
            assert "secret" not in str(resolved.view)
            assert [c.action for c in resolved.contract.choices] == (
                ["SPEND", "WAIT"] if resolved.view["stock"] else ["WAIT"]
            )
    records = [Recorder.load_match(p) for p in tmp_path.rglob("match_*.json")]
    assert len(records) == 2
    for record in records:
        turns = [e["data"] for e in record["events"] if e["type"] == "gameplay"]
        assert len(turns) == 6
        for event in turns:
            data = event["interaction"]
            resolved = data["prompt_composition"]["interaction"]
            assert resolved["interaction_id"]
            assert (
                data["provider_call"]["composed_input"]["prompt_composition"]["interaction"]
                == resolved
            )
            assert data["prompt_text"].endswith(resolved["contract"]["block"])


def test_single_resolution_and_hidden_state_equivalence(tmp_path, offline):
    class Counted(ResourceGame):
        views = []
        choices = []

        def get_view(self, state, player):
            self.views.append((player, state["counts"][player]))
            return super().get_view(state, player)

        def get_choices(self, view, player):
            self.choices.append((player, view["count"]))
            return super().get_choices(view, player)

    with AgentDeck(game=Counted(), session=config(tmp_path), spectators=[]) as deck:
        deck.play(players(), matches=1)
    assert len(Counted.views) == len(Counted.choices) == 6
    game = ResourceGame()
    a, b = game.setup(["North"], 1), game.setup(["North"], 9)
    assert a != b
    assert game.get_view(a, "North") == game.get_view(b, "North")
    assert game.get_choices(game.get_view(a, "North"), "North") == game.get_choices(
        game.get_view(b, "North"), "North"
    )


def test_contract_tolerance_and_invalid_examples():
    ack = ResponseContract("handshake")
    assert ack.validate_handshake(" ok!!! ").accepted
    assert not ack.validate_handshake("ACTION: B").accepted
    turn = ResponseContract("turn", (Choice("B"), Choice("C")))
    assert turn.parse("ACTION: b").metadata["contract_satisfied"]
    tolerated = turn.parse("Explanation\nACTION: C\nMore text")
    assert tolerated.success and not tolerated.metadata["contract_satisfied"]
    assert not turn.parse("I would choose B").success
    assert not turn.parse("ACTION: X").success
    with pytest.raises(InteractionContractError):
        ResponseContract("turn", ())
    with pytest.raises(InteractionContractError):
        ResponseContract("turn", (Choice("b"), Choice("B")))


def test_unavailable_action_cannot_escape_parser_mutation(monkeypatch):
    contract = ResponseContract("turn", (Choice("WAIT"),))
    monkeypatch.setattr(
        ActionOnlyController,
        "parse",
        lambda self, text: ParseResult(success=True, action="SPEND", raw_response=text),
    )
    with pytest.raises(InteractionContractError, match="outside"):
        contract.parse("ACTION: SPEND")


def test_sdk_block_removed_fails_before_external_call(tmp_path, offline, monkeypatch):
    original = GPTPlayer._make_api_call

    def strip_current(self, messages):
        messages = copy.deepcopy(messages)
        messages[-1]["content"] = "Reply ACTION: SPEND"
        return original(self, messages)

    monkeypatch.setattr(GPTPlayer, "_make_api_call", strip_current)
    participants = players()
    with AgentDeck(game=ResourceGame(), session=config(tmp_path), spectators=[]) as deck:
        with pytest.raises(InteractionContractError, match="missing or changed"):
            deck.play(participants, matches=1)
    assert offline == []
    # No SDK dispatch occurred; preserve the failed local attempt without calling it
    # a provider response or transport outage.
    entries = participants[0].provider_call_journal.entries()
    assert len(entries) == 1
    assert entries[0]["state"] == "attempt_failed"
    assert entries[0]["error"]["type"] == "InteractionContractError"
    assert entries[0]["error"]["diagnostic"]["dispatch"] == "not_started"


def test_response_contract_for_wrong_phase_rejected(tmp_path, offline, monkeypatch):
    monkeypatch.setattr(
        ActionOnlyController,
        "resolve_response_contract",
        lambda *args, **kwargs: ResponseContract("turn", (Choice("SPEND"),)),
    )
    with AgentDeck(game=ResourceGame(), session=config(tmp_path), spectators=[]) as deck:
        with pytest.raises(InteractionContractError, match="another request"):
            deck.play(players(), matches=1)
    assert offline == []


def test_custom_controller_not_claimed_as_standard():
    class Custom(ActionOnlyController):
        def parse(self, response):
            return ParseResult(success=True, action=response, raw_response=response)

    assert Custom().resolve_response_contract("turn", choices=(Choice("B"),)) is None


def test_interleaved_resolutions_are_immutable_and_independent():
    a = ResolvedInteraction.create(
        "A", "m", 1, {"stock": [1]}, ResponseContract("turn", (Choice("SEND_1"),))
    )
    b = ResolvedInteraction.create(
        "B", "m", 1, {"stock": [0]}, ResponseContract("turn", (Choice("WAIT"),))
    )
    a.view["stock"][0] = 999
    assert a.view == {"stock": [1]}
    assert a.contract.parse("ACTION: SEND_1").success
    assert not b.contract.parse("ACTION: SEND_1").success
    raw = a.as_dict()
    raw["view"]["stock"][0] = 999
    with pytest.raises(InteractionContractError, match="mismatch"):
        ResolvedInteraction.from_dict(raw)


def test_permitted_attempt_can_lose_at_application_without_format_retry(tmp_path, offline):
    class LostReservation(ResourceGame):
        def update(self, state, player, action, *, rng):
            # A competing allocation wins when the Game resolves the attempt.
            # The offered SPEND remains a legitimate attempt, with a losing outcome.
            assert action.action == "SPEND"
            result = copy.deepcopy(state)
            result["stock"][player] = 0
            result["counts"][player] += 1
            result.setdefault("outcomes", {})[player] = "reservation_lost"
            return result

        def status(self, state):
            return GameStatus(is_over=all(n == 1 for n in state["counts"].values()))

    with AgentDeck(game=LostReservation(), session=config(tmp_path), spectators=[]) as deck:
        results = deck.play(players(), matches=1)
    assert len(offline) == 4
    assert results[0].final_state["outcomes"] == dict.fromkeys(
        ("North", "South"), "reservation_lost"
    )
    record = Recorder.load_match(next(tmp_path.rglob("match_*.json")))
    assert len([e for e in record["events"] if e["type"] == "gameplay"]) == 2
    assert not [e for e in record["events"] if e["type"] == "player_action_parse_failed"]


def test_custom_dispatch_cannot_inherit_standard_coverage(tmp_path, offline):
    class Uncaptured(GPTPlayer):
        def _make_api_call(self, messages):
            return "OK", {}

    with AgentDeck(game=ResourceGame(), session=config(tmp_path), spectators=[]) as deck:
        with pytest.raises(InteractionContractError, match="Custom SDK dispatch"):
            deck.play(players(Uncaptured), matches=1)
    assert offline == []


def test_explicit_conclusion_remains_separate_without_terminal_action(tmp_path, offline):
    from dataclasses import replace

    policy = replace(config(tmp_path), conclusion=ConclusionPolicy(enabled=True))
    with AgentDeck(game=ResourceGame(), session=policy, spectators=[]) as deck:
        deck.play(players(), matches=1)
    assert len(offline) == 10
    assert len([r for r in offline if r[1] == "turn"]) == 6
    assert len([r for r in offline if r[1] == "conclusion" and r[3] is None]) == 2


@pytest.mark.parametrize("concurrency", [1, 2])
def test_parser_integrity_failure_preserves_actual_response(
    tmp_path, offline, monkeypatch, concurrency
):
    from contextlib import nullcontext
    from agentdeck.core.types import MatchAbortedError

    class IntegrityGame(ResourceGame):
        def on_action_parse_failure(self, player, error, turn_context):
            raise AssertionError("Implementation fault cannot request participant repair")

    monkeypatch.setattr(
        ActionOnlyController,
        "parse",
        lambda self, text: ParseResult(success=True, action="UNAVAILABLE", raw_response=text),
    )
    with AgentDeck(
        game=IntegrityGame(), session=config(tmp_path, concurrency), spectators=[]
    ) as deck:
        with pytest.raises(MatchAbortedError):
            deck.play(players(), matches=1)
    assert len(offline) == 3
    record = Recorder.load_match(next(tmp_path.rglob("match_*.json")))
    assert not [e for e in record["events"] if e["type"] == "gameplay"]
    failed = next(e["data"] for e in record["events"] if e["type"] == "player_action_parse_failed")
    assert failed["response_text"] == "ACTION: SPEND"
    assert failed["controller_metadata"]["contract_integrity_error"] is True
    assert failed["prompt_composition"]["interaction"]["contract"]["choices"]
    assert failed["provider_call"]
    assert failed["policy_outcome"] == "abort"


@pytest.mark.parametrize("concurrency", [1, 2])
def test_parse_retry_keeps_resolution_without_another_game_query(
    tmp_path, offline, monkeypatch, concurrency
):
    from agentdeck.core.types import ParseFailurePolicy

    counts = []

    class RetryGame(ResourceGame):
        def get_choices(self, view, player):
            counts.append((player, view["count"]))
            return super().get_choices(view, player)

        def on_action_parse_failure(self, player, error, turn_context):
            return ParseFailurePolicy.RETRY_ONCE

    original = ActionOnlyController.parse
    failed = []

    def once(self, text):
        if not failed:
            failed.append(True)
            return ParseResult(
                success=False,
                action=None,
                raw_response=text,
                error="Controlled first parse failure",
            )
        return original(self, text)

    monkeypatch.setattr(ActionOnlyController, "parse", once)
    with AgentDeck(game=RetryGame(), session=config(tmp_path, concurrency), spectators=[]) as deck:
        deck.play(players(), matches=1)
    assert len(counts) == 6
    assert len(offline) == 9
    assert offline[2][3] == offline[3][3]
    record = Recorder.load_match(next(tmp_path.rglob("match_*.json")))
    assert len([e for e in record["events"] if e["type"] == "gameplay"]) == 6
