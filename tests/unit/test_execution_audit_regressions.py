"""Behavioral regressions found by the execution contract audit."""

import copy
from types import SimpleNamespace

import pytest

from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame, MockPlayer
from agentdeck.controllers import ActionOnlyController, ReasoningController
from agentdeck.core.base.player import Player
from agentdeck.core.console import Console
from agentdeck.core.conversation import ConversationManager
from agentdeck.core.match_runtime import MatchRuntime
from agentdeck.core.mechanics.turn_based import TurnBasedGame, TurnLoop
from agentdeck.core.session import ConclusionPolicy
from agentdeck.core.types import (
    ActionParseError,
    ActionResult,
    Event,
    EventType,
    GameStatus,
    LifecyclePhase,
    MatchContext,
    MatchResult,
    MatchResults,
    ParseFailurePolicy,
    ParseResult,
    RandomGenerator,
    RenderResult,
    TurnContext,
)
from agentdeck.core.prompt_builder import PromptBuilder
from agentdeck.monitors import ProgressMonitor
from agentdeck.renderers import TextRenderer


def test_match_results_summary_counts_wins_without_float_rounding():
    results = MatchResults(
        [
            MatchResult(
                winner="A" if index < 29 else "B",
                final_state={},
                events=[],
                seed=index,
                metadata={"players": ["A", "B"]},
            )
            for index in range(100)
        ]
    )
    assert results.win_rates == {"A": 0.29, "B": 0.71}
    assert "A: 29/100 (29.0%)" in results.summary
    assert "B: 71/100 (71.0%)" in results.summary


@pytest.mark.parametrize("concurrency", [1, 2])
def test_match_start_player_summaries_are_retained_as_observed(tmp_path, concurrency):
    class ObservedPlayer(MockPlayer):
        def get_summary(self):
            return {**super().get_summary(), "decisions_consumed": self.action_index}

    collector = Collector()
    players = [ObservedPlayer("A"), ObservedPlayer("B")]
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        session=config(tmp_path, concurrency),
        spectators=[collector],
    ) as deck:
        results = deck.play(players, matches=2)
    starts = [event for event in collector.events if event.type == "match_start"]
    for result, start in zip(results.matches, starts):
        summaries = result.metadata["player_summaries"]
        assert summaries == start.data["player_summaries"]
        assert [item["name"] for item in summaries] == result.metadata["players"]
        assert all(item["decisions_consumed"] == 0 for item in summaries)
        assert all(item["type"] == "ObservedPlayer" for item in summaries)
        start.data["player_summaries"][0]["type"] = "observer mutation"
        assert summaries[0]["type"] == "ObservedPlayer"


def config(tmp_path, concurrency=1, **kwargs):
    return AgentDeckConfig(
        run_dir=str(tmp_path),
        seed=7,
        concurrency=concurrency,
        log_level=None,
        log_file_levels=[],
        monitors=[],
        conclusion=ConclusionPolicy(enabled=False),
        **kwargs,
    )


class Collector:
    def __init__(self):
        self.events = []

    def on_event(self, event):
        self.events.append(event)


class HookGame(FixedDamageGame):
    def __init__(self):
        super().__init__(max_health=20, attack_damage=20)
        self.hooks = []

    def on_turn_start(self, context):
        self.hooks.append(("start", context.turn_number, context.player))

    def on_turn_end(self, context, events):
        self.hooks.append(("end", context.turn_number, context.player))


def test_turn_hooks_run_once_around_each_completed_turn(tmp_path):
    game = HookGame()
    with AgentDeck(game=game, session=config(tmp_path), spectators=[]) as deck:
        result = deck.play([MockPlayer("A"), MockPlayer("B")]).single
    assert game.hooks == [("start", 1, result.winner), ("end", 1, result.winner)]


def test_validation_without_logger_preserves_original_error(tmp_path):
    class Invalid(FixedDamageGame):
        def validate_state(self, state):
            raise ValueError("invalid domain state")

    console = Console(config=config(tmp_path), spectators=[])
    try:
        with pytest.raises(ValueError, match="^invalid domain state$"):
            console.run(Invalid(), [MockPlayer("A"), MockPlayer("B")])
    finally:
        console.close()


@pytest.mark.parametrize("concurrency", [1, 2])
def test_skip_policy_never_calls_game_update_for_failed_decision(tmp_path, concurrency):
    class SkipGame(FixedDamageGame):
        def on_action_parse_failure(self, player_name, error, turn_context):
            return ParseFailurePolicy.SKIP_TURN

        def update(self, state, player, action, *, rng):
            assert not action.metadata.get("_skip_turn"), "skip is not a Game action"
            return super().update(state, player, action, rng=rng)

    game = SkipGame(max_health=20, attack_damage=20)
    with AgentDeck(game=game, session=config(tmp_path, concurrency), spectators=[]) as deck:
        results = deck.play(
            [MockPlayer("A", actions=["INVALID", "ATTACK"]), MockPlayer("B")], matches=2
        )
    assert len(results.matches) == 2


@pytest.mark.parametrize("concurrency", [1, 2])
def test_game_errors_preserve_type_message_and_context_notes(tmp_path, concurrency):
    class Broken(FixedDamageGame):
        def update(self, state, player, action, *, rng):
            raise LookupError("domain lookup failed")

    session = config(tmp_path, concurrency, first_player_policy="fixed")
    with AgentDeck(game=Broken(), session=session, spectators=[]) as deck:
        with pytest.raises(LookupError, match="domain lookup failed") as caught:
            deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
    assert str(caught.value) == "domain lookup failed"
    context = caught.value.match_context
    assert context["turn_number"] == 1
    assert context["player_name"] == "A"
    assert isinstance(context["match_id"], str) and context["match_id"]
    if hasattr(BaseException, "add_note"):
        assert any(
            "turn_number=1" in note and f"match_id={context['match_id']}" in note
            for note in caught.value.__notes__
        )


@pytest.mark.parametrize("concurrency", [1, 2])
def test_retry_result_still_receives_console_validation(tmp_path, concurrency):
    class RetryGame(FixedDamageGame):
        def on_action_parse_failure(self, player_name, error, turn_context):
            return ParseFailurePolicy.RETRY_ONCE

    class InvalidRetry(MockPlayer):
        def decide(self, observation, **kwargs):
            if not getattr(self, "failed", False):
                self.failed = True
                raise ActionParseError(ParseResult(False, None, "bad", error="bad"))
            return "not an ActionResult"

    with AgentDeck(game=RetryGame(), session=config(tmp_path, concurrency), spectators=[]) as deck:
        with pytest.raises(TypeError, match="must return ActionResult"):
            deck.play([InvalidRetry("A"), InvalidRetry("B")], matches=2)


def test_inherited_order_hook_receives_previous_result(tmp_path):
    class Ordered(FixedDamageGame):
        def get_player_order(self, players, *, rng, match_context):
            if match_context.previous_match_result:
                return list(reversed(players))
            return list(players)

    class Derived(Ordered):
        pass

    with AgentDeck(
        game=Derived(max_health=20, attack_damage=20), session=config(tmp_path, 2), spectators=[]
    ) as deck:
        results = deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
    assert [m.metadata["player_order"] for m in results.matches] == [[0, 1], [1, 0]]


def test_paired_alternating_policy_still_swaps_each_pair(tmp_path):
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        session=config(
            tmp_path, pairing_policy="paired_side_swap", first_player_policy="alternating"
        ),
        spectators=[],
    ) as deck:
        results = deck.play([MockPlayer("A"), MockPlayer("B")], matches=4)
    orders = [m.metadata["player_order"] for m in results.matches]
    assert orders[1] == list(reversed(orders[0]))
    assert orders[3] == list(reversed(orders[2]))


def test_explicit_replay_spectators_are_additive(tmp_path):
    persistent, temporary = Collector(), Collector()
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        session=config(tmp_path),
        spectators=[persistent],
    ) as deck:
        result = deck.play([MockPlayer("A"), MockPlayer("B")]).single
        persistent.events.clear()
        deck.replay(result, spectators=[temporary], speed=0)
        assert [e.type for e in persistent.events] == [e.type for e in temporary.events]
        assert persistent.events


def test_reusing_session_spectator_in_batch_does_not_detach_it(tmp_path):
    observer = Collector()
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        session=config(tmp_path),
        spectators=[observer],
    ) as deck:
        players = [MockPlayer("A"), MockPlayer("B")]
        deck.play(players, spectators=[observer])
        observer.events.clear()
        deck.play(players)
        assert any(e.type == EventType.MATCH_END.value for e in observer.events)


@pytest.mark.parametrize("controller_cls", [ActionOnlyController, ReasoningController])
def test_bound_empty_action_set_rejects_every_action(controller_cls):
    controller = controller_cls()
    controller.bind_game(SimpleNamespace(allowed_actions=[]))
    result = controller.parse("ACTION: ATTACK")
    assert not result.success
    assert result.metadata["allowed_actions"] == []


def test_provider_free_player_conclusion_hides_engine_bookkeeping():
    class Local(Player):
        def get_response(self, prompt):
            return "OK"

    player = Local("A", controller=ActionOnlyController())
    state = {"score": 3, "_turn_count": 2, "_first_player_idx": 0}
    result = MatchResult(winner="A", final_state=state, seed=1, events=[], metadata={})
    player.conclude(result, match_context=SimpleNamespace(conclusion_prompt=None))
    prompt = player._get_last_exchange("conclusion")["prompt_text"]
    assert "Turn Count" not in prompt and "First Player Idx" not in prompt
    assert state == {"score": 3, "_turn_count": 2, "_first_player_idx": 0}


def test_failed_parse_preserves_response_in_history():
    player = MockPlayer("A", actions=["INVALID"])
    player.controller.bind_game(FixedDamageGame())
    context = TurnContext(
        match_id="m", turn_number=1, turn_index=0, player="A", started_at=0, duration=0
    )
    with pytest.raises(ActionParseError):
        player.decide({"hp": 20}, turn_context=context)
    assert player._local_history[-1] == {
        "role": "assistant",
        "content": "ACTION: INVALID",
        "phase": "turn",
    }


def test_text_renderer_handles_heterogeneous_json_lists():
    state = {"items": [[1, 2], 3, None]}
    result = TextRenderer().render(state, "A")
    assert "3" in result.text and "None" in result.text


def test_prompt_blocks_retain_repeated_placeholder_occurrences():
    bundle = PromptBuilder(turn_template="{game_view}|{strategy}|{game_view}").compose(
        phase=LifecyclePhase.TURN,
        render_result=RenderResult("view", {"format": "text"}),
        controller_format="",
        extras={"strategy": "plan"},
    )
    assert [b.key for b in bundle.blocks] == ["game_view", "strategy", "game_view"]


def test_progress_normal_reports_current_completion_count(capsys):
    monitor = ProgressMonitor("normal")
    monitor.on_console_batch_start(
        Event(
            context={},
            type="console_batch_start",
            data={"batch_id": "b", "total_matches": 2, "mode": "parallel", "concurrency": 2},
        )
    )
    monitor.on_console_worker_complete(
        Event(context={}, type="console_worker_complete", data={"duration": 1})
    )
    monitor.on_console_batch_progress(
        Event(context={}, type="console_batch_progress", data={"completed": 1})
    )
    output = capsys.readouterr().out
    assert "✓ 1/2" in output and "✓ 0/2" not in output


@pytest.mark.parametrize("bound", [1.5, True, float("nan"), "20"])
def test_variable_damage_rejects_non_integer_bounds(bound):
    from agentdeck.games.examples.variable_damage import VariableDamageGame

    with pytest.raises(ValueError, match="positive integers"):
        VariableDamageGame(min_attack_damage=bound)


def test_mock_declares_no_provider_model_and_resets_action_sequence():
    player = MockPlayer("A", actions=["ATTACK", "POTION"])
    assert "model" not in player.describe()
    assert "model" not in player.get_summary()
    player.get_response("first turn")
    player.reset_conversation()
    assert player.get_response("next match") == "ACTION: ATTACK"


def test_known_credentials_are_redacted_without_changing_inputs_or_history(tmp_path):
    secret = "audit-fake-configured-secret"

    class Captured(MockPlayer):
        def __init__(self, name):
            super().__init__(name, turn_template="{game_view}\n" + secret)
            self._credential_values = (secret,)
            self.seen = []

        def get_response(self, prompt):
            self.seen.append(prompt)
            if self._active_phase == "handshake":
                return "OK"
            return "ACTION: ATTACK\n" + secret

    game = FixedDamageGame(max_health=40, attack_damage=20)
    players = [Captured("A"), Captured("B")]
    observer = Collector()
    with AgentDeck(game=game, session=config(tmp_path), spectators=[observer]) as deck:
        result = deck.play(players).single
    import json

    assert all(secret in p.seen[-1] for p in players)
    assert any(secret in m["content"] for p in players for m in p.conversation_manager.history())
    assert secret not in json.dumps([e.data for e in observer.events if e.type == "gameplay"])
    assert secret not in json.dumps([p._get_last_exchange("turn") for p in players])


def test_prompt_metadata_and_provider_context_are_deep_immutable_snapshots():
    import json
    import pickle
    from agentdeck.core.types import PromptContext

    source = {"nested": [{"value": 1}]}
    render = RenderResult("state", source)
    turn = TurnContext("m", 1, 0, "A", 0, 0)
    context = PromptContext(LifecyclePhase.TURN, 1, render, "format", None, turn, source)
    source["nested"][0]["value"] = 2
    assert render.metadata["nested"][0]["value"] == 1
    assert context.extras["nested"][0]["value"] == 1
    for snapshot in (render.metadata, context.extras):
        with pytest.raises(TypeError):
            snapshot["nested"][0]["value"] = 3
        with pytest.raises(TypeError):
            snapshot["nested"].append(4)
        assert json.loads(json.dumps(copy.deepcopy(snapshot))) == {"nested": [{"value": 1}]}
        assert pickle.loads(pickle.dumps(snapshot)) == snapshot
    with pytest.raises(TypeError):
        context.turn_context.duration = 10
    turn.duration = 2
    assert context.turn_context.duration == 0
    assert context.turn_context.to_dict()["phase_index"] == 0


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("failure", ["raise", "invalid_type", "invalid_state"])
def test_failed_state_application_retains_observed_decision_and_committed_state(
    tmp_path, concurrency, failure
):
    class Broken(FixedDamageGame):
        def update(self, state, player, action, *, rng):
            if failure == "invalid_state":
                state["invalid_audit_state"] = True
                return state
            state["uncommitted"] = True
            if failure == "invalid_type":
                return 12
            raise LookupError("mutated then failed")

        def validate_state(self, state):
            super().validate_state(state)
            if state.get("invalid_audit_state"):
                raise ValueError("invalid audit state")

    observer = Collector()
    with AgentDeck(
        game=Broken(), session=config(tmp_path, concurrency), spectators=[observer]
    ) as deck:
        with pytest.raises((LookupError, TypeError, ValueError)):
            deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
    gameplay = [e for e in observer.events if e.type == "gameplay"]
    assert gameplay
    for event in gameplay:
        assert event.data["state_before"] == event.data["state_after"]
        assert "uncommitted" not in event.data["state_after"]
        assert event.data["action"]["value"] == "ATTACK"
        error = event.data["action"]["metadata"]["application_error"]
        assert error["committed"] is False and error["state_snapshot"] == "last_committed"
        assert event.data["interaction"]["response_text"] == "ACTION: ATTACK"
        assert event.data["interaction"]["prompt_text"]
        assert event.data["turn_context"]["turn_number"] == 1
    by_match = [e.context["match_id"] for e in gameplay]
    assert len(by_match) == len(set(by_match))
    for end in (e for e in observer.events if e.type == "match_end"):
        assert end.data["result"].metadata["outcome"] == "execution_error"
        assert "uncommitted" not in end.data["result"].final_state


@pytest.mark.parametrize("concurrency", [1, 2])
def test_domain_events_and_clocks_survive_match_result_record_and_worker_replay(
    tmp_path, concurrency
):
    import json

    class DomainGame(FixedDamageGame):
        def setup(self, players, seed):
            state = super().setup(players, seed)
            self.emit_event("domain_setup", detail="ready")
            return state

        def on_turn_start(self, context):
            self.emit_event("domain_start", turn=context.turn_number)

        def update(self, state, player, action, *, rng):
            self.emit_event("domain_update", player=player)
            return super().update(state, player, action, rng=rng)

        def on_turn_end(self, context, events):
            self.emit_event("domain_end", turn=context.turn_number)

    observer = Collector()
    with AgentDeck(
        game=DomainGame(max_health=20, attack_damage=20),
        session=config(tmp_path, concurrency),
        spectators=[observer],
    ) as deck:
        results = deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
        record_dir = deck.console.session_state.record_directory
    records = [
        json.loads(p.read_text()) for p in __import__("pathlib").Path(record_dir).rglob("*.json")
    ]
    records = [record for record in records if record.get("schema_type") == "match"]
    assert len(records) == 2
    for result in results.matches:
        match_id = result.events[0].context["match_id"]
        live = [e for e in observer.events if e.context.get("match_id") == match_id]
        expected = ["domain_setup", "domain_start", "domain_update", "domain_end"]
        assert [e.type for e in result.events if e.type.startswith("domain_")] == expected
        assert [e.type for e in live if e.type.startswith("domain_")] == expected
        assert all(e.context["phase_index"] == 0 for e in live if e.type in expected[1:])
        captured = {e.type: e for e in live if e.type.startswith("domain_") or e.type == "gameplay"}
        for event in result.events:
            if event.type in captured:
                assert event.timestamp == captured[event.type].timestamp
                assert event.context == captured[event.type].context
                assert event.data == captured[event.type].data
        record = next(r for r in records if r["match_id"] == match_id)
        assert [e["type"] for e in record["events"] if e["type"].startswith("domain_")] == expected


def test_session_inspection_is_read_only_resolved_and_stable_after_close(tmp_path):
    cfg = config(tmp_path)
    cfg.seed = None
    with AgentDeck(session=cfg, spectators=[]) as deck:
        session = deck.session
        assert isinstance(session.seed, int)
        assert deck.seed == session.seed == deck.console.session_state.seed
        assert session.finished_at is None
        for target, name, value in (
            (session, "seed", 9),
            (session, "session_id", "changed"),
            (deck, "session", None),
            (deck, "total_matches", 99),
        ):
            with pytest.raises((AttributeError, TypeError)):
                setattr(target, name, value)
        session.config.seed = 99
        assert deck.seed != 99
    assert deck.session is session
    assert session.finished_at == deck.console.session_state.finished_at
    assert deck.elapsed_time == session.duration


@pytest.mark.parametrize("concurrency", [1, 2])
def test_finalized_match_counter_survives_failed_batch(tmp_path, concurrency):
    class Broken(FixedDamageGame):
        def update(self, *args, **kwargs):
            raise ValueError("domain failure")

    observer = Collector()
    with AgentDeck(
        game=Broken(), session=config(tmp_path, concurrency), spectators=[observer]
    ) as deck:
        with pytest.raises(ValueError, match="domain failure"):
            deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
        ends = [event for event in observer.events if event.type == "match_end"]
        assert deck.total_matches == len(ends) > 0


def test_mock_explicit_turn_phase_overrides_legacy_prompt_heuristic():
    player = MockPlayer("A")
    player._active_phase = "turn"
    assert player.get_response("You are playing; game_name=arena") == "ACTION: ATTACK"


@pytest.mark.parametrize("malformed", [[None, None], ["A", "B"], ("A", "B")])
def test_bad_order_hook_reports_value_error_before_prompt(tmp_path, malformed):
    class BadOrder(FixedDamageGame):
        def get_player_order(self, *args, **kwargs):
            return malformed

    with AgentDeck(game=BadOrder(), session=config(tmp_path), spectators=[]) as deck:
        with pytest.raises(ValueError, match="Player"):
            deck.play([MockPlayer("A"), MockPlayer("B")])


def test_duck_typed_slot_monitor_without_logger_is_supported(tmp_path):
    class SlotMonitor:
        __slots__ = ("starts",)

        def __init__(self):
            self.starts = 0

        def on_console_batch_start(self, event):
            self.starts += 1

    monitor = SlotMonitor()
    cfg = config(tmp_path)
    cfg.monitors = [monitor]
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20), session=cfg, spectators=[]
    ) as deck:
        deck.play([MockPlayer("A"), MockPlayer("B")])
    assert monitor.starts == 1


@pytest.mark.parametrize("concurrency", [1, 2])
def test_forfeit_result_includes_its_terminal_event(tmp_path, concurrency):
    with AgentDeck(
        game=FixedDamageGame(), session=config(tmp_path, concurrency), spectators=[]
    ) as deck:
        results = deck.play(
            [MockPlayer("A", actions=["INVALID"]), MockPlayer("B", actions=["INVALID"])], matches=2
        )
    for result in results.matches:
        assert result.metadata["outcome"] == "forfeit"
        assert [event.type for event in result.events].count("match_end") == 1


def test_parallel_worker_interrupt_preserves_observed_partial_record(tmp_path):
    class Interrupted(FixedDamageGame):
        def update(self, *args, **kwargs):
            raise KeyboardInterrupt("worker interrupt")

    observer = Collector()
    with AgentDeck(game=Interrupted(), session=config(tmp_path, 2), spectators=[observer]) as deck:
        with pytest.raises(KeyboardInterrupt, match="worker interrupt"):
            deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
        ends = [event for event in observer.events if event.type == "match_end"]
        assert ends
        assert all(
            event.data["result"].metadata["error_type"] == "KeyboardInterrupt" for event in ends
        )
        assert deck.total_matches == len(ends)


def test_parallel_collector_interrupt_drains_completed_facts_once(tmp_path, monkeypatch):
    import concurrent.futures

    def interrupted_collection(futures):
        yield next(iter(futures))
        raise KeyboardInterrupt("collector interrupt")

    monkeypatch.setattr(concurrent.futures, "as_completed", interrupted_collection)
    observer = Collector()
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        session=config(tmp_path, 2),
        spectators=[observer],
    ) as deck:
        with pytest.raises(KeyboardInterrupt, match="collector interrupt"):
            deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
        ended = [e.context["match_id"] for e in observer.events if e.type == "match_end"]
        assert ended and len(ended) == len(set(ended))
        assert deck.total_matches == len(ended)


def test_sequential_controller_binding_occurs_once_per_batch(tmp_path):
    class CountingController(ActionOnlyController):
        def __init__(self):
            super().__init__()
            self.bindings = []

        def bind_game(self, game):
            self.bindings.append(game)
            super().bind_game(game)

    controller = CountingController()
    game = FixedDamageGame(max_health=20, attack_damage=20)
    with AgentDeck(game=game, session=config(tmp_path), spectators=[]) as deck:
        players = [MockPlayer("A", controller=controller), MockPlayer("B")]
        deck.play(players, matches=3)
        assert controller.bindings == [game]
        deck.play(players, matches=2)
        assert controller.bindings == [game, game]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_truncated_game_skips_domain_conclusion_overlay(tmp_path, concurrency):
    class StillPlaying(FixedDamageGame):
        def requires_conclusion(self, state):
            raise AssertionError("nonterminal Game must not request domain conclusion")

    cfg = config(tmp_path, concurrency, max_turns=1)
    cfg.conclusion = ConclusionPolicy(enabled=True)
    with AgentDeck(game=StillPlaying(), session=cfg, spectators=[]) as deck:
        results = deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
    assert all(result.metadata["truncated_by_max_turns"] for result in results.matches)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_handshake_hook_exception_preserves_original_type_and_message(tmp_path, concurrency):
    class BrokenHandshake(FixedDamageGame):
        def on_handshake_complete(self, *args):
            raise LookupError("handshake domain detail")

    observer = Collector()
    with AgentDeck(
        game=BrokenHandshake(), session=config(tmp_path, concurrency), spectators=[observer]
    ) as deck:
        with pytest.raises(LookupError, match="^handshake domain detail$"):
            deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
    complete = [event for event in observer.events if event.type == "player_handshake_complete"]
    assert complete and all(event.data["response_text"] == "OK" for event in complete)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_parse_failure_capture_matches_live_and_returns_actual_retry_outcome(tmp_path, concurrency):
    class Retry(FixedDamageGame):
        def on_action_parse_failure(self, *args):
            return ParseFailurePolicy.RETRY_ONCE

    observer = Collector()
    from agentdeck.core.types import MatchAbortedError

    with AgentDeck(
        game=Retry(), session=config(tmp_path, concurrency), spectators=[observer]
    ) as deck:
        with pytest.raises(MatchAbortedError):
            deck.play(
                [MockPlayer("A", actions=["INVALID"]), MockPlayer("B", actions=["INVALID"])],
                matches=2,
            )
    live = [e for e in observer.events if e.type == "player_action_parse_failed"]
    assert live
    for end in (e for e in observer.events if e.type == "match_end"):
        result = end.data["result"]
        failures = [e for e in result.events if e.type == "player_action_parse_failed"]
        assert [e.data["policy_outcome"] for e in failures] == ["retry", "abort"]
        assert all(e.data["response_text"] == "ACTION: INVALID" for e in failures)


def test_missing_game_interface_fails_before_player_interaction(tmp_path):
    with AgentDeck(session=config(tmp_path), spectators=[]) as deck:
        with pytest.raises(NotImplementedError, match="Game execution interface is missing"):
            deck.play([MockPlayer("A"), MockPlayer("B")], game=object())


def test_empty_initial_state_is_reused_and_previous_game_bindings_restored():
    from agentdeck.core.event_bus import EventBus
    from agentdeck.core.event_factory import EventFactory
    from agentdeck.core.game_event_emitter import GameEventEmitter

    class Empty(FixedDamageGame):
        def setup(self, *args, **kwargs):
            raise AssertionError("valid empty initial state must not trigger setup")

        def status(self, state):
            return GameStatus(is_over=True)

    console = SimpleNamespace(event_bus=EventBus(session_id="session"), logger=None)
    game = Empty()
    previous_factory = EventFactory("previous")
    previous_emitter = GameEventEmitter(console.event_bus, "previous")
    game.bind_event_factory(previous_factory)
    game.bind_event_emitter(previous_emitter)
    runtime = MatchRuntime(
        console=console,
        game=game,
        match_id="m",
        session_id="session",
        batch_id="b",
        seed=4,
        max_turns=1,
        recorder=None,
        logger=None,
        rng=RandomGenerator(4),
        events_list=[],
        initial_state={},
    )
    result = game.run(runtime, [MockPlayer("A"), MockPlayer("B")])
    assert result.final_state["_turn_count"] == 1
    assert game.event_factory is previous_factory
    assert game.event_emitter is previous_emitter


def test_worker_controller_binds_to_actual_isolated_game(tmp_path):
    class IdentityController(ActionOnlyController):
        def bind_game(self, game):
            self.bound_game = game
            super().bind_game(game)

        def parse(self, response, **kwargs):
            parsed = super().parse(response, **kwargs)
            parsed.metadata["bound_game_id"] = id(self.bound_game)
            return parsed

    class IdentityGame(FixedDamageGame):
        def update(self, state, player, action, *, rng):
            assert action.metadata["bound_game_id"] == id(self)
            return super().update(state, player, action, rng=rng)

    with AgentDeck(
        game=IdentityGame(max_health=20, attack_damage=20),
        session=config(tmp_path, 2),
        spectators=[],
    ) as deck:
        deck.play(
            [
                MockPlayer("A", controller=IdentityController()),
                MockPlayer("B", controller=IdentityController()),
            ],
            matches=2,
        )


def test_game_description_excludes_non_json_runtime_cache_before_copying():
    import threading

    game = FixedDamageGame()
    game.runtime_cache = threading.Lock()
    description = game.describe()
    assert "runtime_cache" not in description["config"]
    assert description["config"]["max_health"] == 100


@pytest.mark.parametrize("concurrency", [1, 2])
def test_conclusion_failure_preserves_observed_terminal_game_facts(tmp_path, concurrency):
    class BrokenConclusion(MockPlayer):
        def conclude(self, result, *, match_context):
            result.final_state["uncommitted_conclusion"] = True
            raise LookupError("reflection failed after Game ended")

    cfg = config(tmp_path, concurrency)
    cfg.conclusion = ConclusionPolicy(enabled=True)
    observer = Collector()
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20), session=cfg, spectators=[observer]
    ) as deck:
        with pytest.raises(LookupError, match="reflection failed after Game ended"):
            deck.play([BrokenConclusion("A"), BrokenConclusion("B")], matches=2)
    ends = [event for event in observer.events if event.type == "match_end"]
    assert ends
    for event in ends:
        result = event.data["result"]
        assert result.winner in {"A", "B"}
        assert min(result.final_state["health"].values()) == 0
        assert "uncommitted_conclusion" not in result.final_state
        assert result.metadata["outcome"] == "execution_error"
        assert result.metadata["terminal_game_state_observed"] is True


@pytest.mark.parametrize("component", ["renderer", "prompt_builder"])
def test_base_conclusion_propagates_template_errors_without_fabricating_prompt(
    monkeypatch, component
):
    class Local(Player):
        def get_response(self, prompt):
            raise AssertionError("Default conclusion must not request a response")

    player = Local("A", controller=ActionOnlyController())
    original = LookupError("conclusion component failed")

    def fail(*args, **kwargs):
        raise original

    target = getattr(player, component)
    monkeypatch.setattr(target, "render" if component == "renderer" else "compose", fail)
    result = MatchResult(winner="A", final_state={"score": 1}, seed=1, events=[], metadata={})
    with pytest.raises(LookupError) as caught:
        player.conclude(result, match_context=SimpleNamespace(conclusion_prompt=None))
    assert caught.value is original
    assert player._get_last_exchange("conclusion") is None


def test_decision_retains_independent_sanitized_controller_metadata():
    class AnnotatedController(ActionOnlyController):
        def parse(self, response):
            self.latest = super().parse(response)
            self.latest.metadata["annotation"] = {"items": ["sentinel-credential"]}
            return self.latest

    controller = AnnotatedController()
    player = MockPlayer("A", controller=controller)
    player._credential_values = ("sentinel-credential",)
    controller.bind_game(FixedDamageGame())
    context = TurnContext("m", 1, 0, "A", 0, 0)
    result = player.decide({"score": 1}, turn_context=context)
    metadata = result.metadata["controller_metadata"]
    assert metadata["declared_action"] == result.metadata["declared_action"] == "ATTACK"
    assert "raw_prompt" not in metadata
    assert "sentinel-credential" not in str(metadata)
    metadata["annotation"]["items"].append("changed")
    assert "changed" not in controller.latest.metadata["annotation"]["items"]


def test_failed_execution_observer_binding_detaches_already_bound_observers(tmp_path):
    class LockedObserver:
        __slots__ = ()

        def on_event(self, event):
            pass

    observer = Collector()
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        session=config(tmp_path),
        spectators=[],
    ) as deck:
        with pytest.raises(AttributeError):
            deck.play([MockPlayer("A"), MockPlayer("B")], spectators=[observer, LockedObserver()])
        assert all(item is not observer for item in deck.console.event_bus._spectators)
        assert deck.console._temp_spectators == []
        deck.play([MockPlayer("A"), MockPlayer("B")])
        assert observer.events == []


def test_immutable_observer_with_prebound_logger_is_supported(tmp_path):
    class Observer:
        __slots__ = ()
        logger = object()
        events = []

        def on_event(self, event):
            self.events.append(event.type)

    observer = Observer()
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        session=config(tmp_path),
        spectators=[observer],
    ) as deck:
        deck.play([MockPlayer("A"), MockPlayer("B")])
    assert "match_end" in observer.events


@pytest.mark.parametrize(
    "working_directory", [r"D:\work", r"\\wsl.localhost\Ubuntu-22.04\home\project"]
)
def test_display_path_preserves_absolute_windows_path_across_drives(monkeypatch, working_directory):
    import ntpath
    from agentdeck.core.agentdeck import _display_path
    import agentdeck.core.agentdeck as facade

    path = r"C:\runs\session\records"
    with monkeypatch.context() as patch:
        patch.setattr(facade.os, "getcwd", lambda: working_directory)
        patch.setattr(facade.os.path, "relpath", ntpath.relpath)
        patch.setattr(facade.os.path, "abspath", ntpath.abspath)
        displayed = _display_path(path)
    assert displayed == path


@pytest.mark.parametrize("binding", ["conversation_manager", "logger", "provider_call_journal"])
def test_player_clone_excludes_execution_bindings_before_copying(binding):
    class RuntimeBinding:
        def __deepcopy__(self, memo):
            raise AssertionError("Execution services must not be traversed by Player.clone")

    player = MockPlayer("A", actions=["ATTACK", "POTION"])
    service = RuntimeBinding()
    setattr(player, binding, service)
    player.config["authored"] = {"items": ["original"]}
    player.action_index = 1
    clone = player.clone()
    assert getattr(player, binding) is service
    assert clone.conversation_manager is None
    assert clone.logger is None
    assert clone.provider_call_journal is None
    assert clone.action_index == player.action_index == 1
    assert clone.controller is not player.controller
    assert clone.renderer is not player.renderer
    assert clone.prompt_builder is not player.prompt_builder
    assert clone.config == player.config
    clone.config["authored"]["items"].append("clone only")
    assert player.config["authored"]["items"] == ["original"]
