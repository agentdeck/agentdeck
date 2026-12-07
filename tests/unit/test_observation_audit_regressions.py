"""Adversarial checks for observation truth and isolation (audit 2026-10-26)."""

import copy
import json
from types import SimpleNamespace
from pathlib import Path

import pytest

from agentdeck.core.event_bus import EventBus
from agentdeck.core.event_factory import EventFactory
from agentdeck.core.recorder import Recorder
from agentdeck.core.replay import ReplayEngine
from agentdeck.core.replay_utils import ReplayScheduler
from agentdeck.core.types import ActionResult, Event, MatchResult, TurnContext
from agentdeck.players import MockPlayer
from agentdeck.core.base.spectator import Spectator
from agentdeck.spectators.match_surface import InMemorySink, JsonArtifactSink, MatchSurfaceProjector


class Capture:
    def __init__(self):
        self.events = []

    def on_event(self, event):
        self.events.append(event)


@pytest.mark.parametrize("spectator_class", ["MatchReporter", "ProgressDisplay"])
@pytest.mark.parametrize("outcome", ["aborted", "unavailable", "execution_error"])
def test_failed_match_is_not_reported_as_draw(spectator_class, outcome):
    from agentdeck.spectators import MatchReporter, ProgressDisplay

    messages = []
    logger = SimpleNamespace(info=messages.append)
    spectator = {"MatchReporter": MatchReporter, "ProgressDisplay": ProgressDisplay}[
        spectator_class
    ](logger=logger)
    spectator.on_match_end(
        MatchResult(
            winner=None,
            final_state={},
            events=[],
            seed=1,
            metadata={"outcome": outcome, "duration": 0.0, "turns": 0},
        )
    )
    assert "Draw" not in "\n".join(messages)
    assert outcome in "\n".join(messages)


def test_configured_turn_limit_draw_remains_a_completed_draw():
    from agentdeck.spectators import MatchReporter, ProgressDisplay, StatsTracker

    messages = []
    result = MatchResult(
        winner=None,
        final_state={},
        events=[],
        seed=1,
        metadata={"outcome": "draw", "truncated_by_max_turns": True},
    )
    tracker = StatsTracker()
    tracker.on_match_end(result)
    assert tracker.get_stats()["draws"] == 1
    assert tracker.get_stats()["incomplete_matches"] == 0
    for cls in (MatchReporter, ProgressDisplay):
        messages.clear()
        cls(logger=SimpleNamespace(info=messages.append)).on_match_end(result)
        assert "Draw" in "\n".join(messages)


def test_observed_terminal_winner_survives_later_execution_error_in_statistics():
    from agentdeck.spectators import StatsTracker

    tracker = StatsTracker()
    tracker.on_match_start(None, [MockPlayer("A"), MockPlayer("B")])
    tracker.on_match_end(MatchResult("A", {}, [], seed=1, metadata={"outcome": "execution_error"}))
    assert tracker.get_stats()["players"]["A"]["wins"] == 1
    assert tracker.get_stats()["incomplete_matches"] == 1


def test_batch_first_player_exposure_includes_draws(tmp_path):
    recorder = Recorder(output_dir=tmp_path)
    result = MatchResult(
        None,
        {},
        [],
        seed=1,
        metadata={
            "players": ["A", "B"],
            "first_player": {"name": "A"},
            "turns": 1,
        },
    )
    summary = recorder._calculate_batch_statistics([result])
    assert summary["players"]["A"]["as_first_player"] == {"played": 1, "wins": 0}


def test_legacy_spectator_cannot_mutate_next_observer_or_original():
    class Mutating:
        def on_custom(self, **kwargs):
            kwargs["nested"]["items"].append("leaked")

    bus = EventBus()
    capture = Capture()
    bus.subscribe(Mutating())
    bus.subscribe(capture)
    payload = {"nested": {"items": [1]}}
    bus.emit("custom", **payload)
    assert payload == {"nested": {"items": [1]}}
    assert capture.events[0].data == payload


def test_live_object_list_container_is_isolated_without_cloning_players():
    player = MockPlayer("A")

    class Mutating:
        def on_custom(self, event):
            assert event.data["players"][0] is player
            event.data["players"].clear()

    bus = EventBus()
    capture = Capture()
    bus.subscribe(Mutating())
    bus.subscribe(capture)
    players = [player]
    bus.emit("custom", players=players)
    assert players == [player]
    assert capture.events[0].data["players"] == [player]


def test_spectator_scopes_are_additive_and_identity_based():
    class EqualCapture(Capture):
        def __eq__(self, other):
            return True

    bus = EventBus()
    first, second = EqualCapture(), EqualCapture()
    bus.subscribe(first)
    bus.subscribe(second)
    bus.subscribe(first)
    bus.emit("custom")
    assert len(first.events) == 2
    assert len(second.events) == 1
    bus.unsubscribe(second)
    bus.emit("custom")
    assert len(first.events) == 4
    assert len(second.events) == 1


def test_spectator_failure_remains_isolated_when_injected_logger_also_fails():
    class Broken:
        def on_event(self, event):
            raise RuntimeError("spectator failed")

    class BrokenLogger:
        def error(self, *args, **kwargs):
            raise RuntimeError("logger failed")

    bus = EventBus(logger=BrokenLogger())
    capture = Capture()
    bus.subscribe(Broken())
    bus.subscribe(capture)
    bus.emit("custom", value=42)
    assert capture.events[0].data == {"value": 42}


def test_failing_fallback_log_handler_does_not_stop_event_delivery():
    import logging

    class BrokenHandler(logging.Handler):
        def emit(self, record):
            raise RuntimeError("broken diagnostic sink")

    class Broken:
        def on_event(self, event):
            raise RuntimeError("spectator failed")

    handler = BrokenHandler()
    logger = logging.getLogger("agentdeck.event_bus")
    logger.addHandler(handler)
    try:
        bus = EventBus(logger=logger)
        capture = Capture()
        bus.subscribe(Broken())
        bus.subscribe(capture)
        bus.emit("custom", value=42)
        assert capture.events[0].data == {"value": 42}
    finally:
        logger.removeHandler(handler)


def recording(events):
    def entry(kind, data, index, context=None):
        return {
            "type": kind,
            "data": data,
            "timestamp": 10.0 + index,
            "duration": 0.321,
            "context": context or {"timestamp": 10.0 + index},
        }

    return {
        "schema_version": "2.0",
        "metadata": {"match_id": "m", "session_id": "s"},
        "seed": 1,
        "winner": None,
        "final_state": {},
        "events": [
            entry("match_start", {}, 0),
            *[entry(kind, data, i + 1, ctx) for i, (kind, data, ctx) in enumerate(events)],
            entry("match_end", {}, len(events) + 1),
        ],
    }


@pytest.mark.parametrize("schema", [2.0, " 2.0 "])
def test_replay_requires_exact_schema_string(schema):
    record = recording([])
    record["schema_version"] = schema
    with pytest.raises(ValueError, match="schema_version"):
        ReplayEngine(record)


def test_replay_cleans_earlier_subscriptions_if_later_logger_binding_fails():
    class BrokenLoggerBinding:
        @property
        def logger(self):
            return None

        @logger.setter
        def logger(self, value):
            raise TypeError("cannot bind logger")

    engine = ReplayEngine(recording([]))
    with pytest.raises(TypeError, match="cannot bind logger"):
        engine.replay([Capture(), BrokenLoggerBinding()], speed=0)
    assert engine.event_bus._spectators == []


def test_replay_synthesized_boundaries_preserve_recorded_clocks_and_seed():
    record = recording([])
    record["events"] = []
    record["metadata"].update(
        {
            "game": "Game",
            "players": ["A", "B"],
            "context": {
                "start": {"timestamp": 10.5, "monotonic_time": 1.5},
                "end": {"timestamp": 13.5, "monotonic_time": 4.5},
            },
        }
    )
    capture = Capture()
    ReplayEngine(record).replay([capture], speed=0)
    start, end = capture.events
    assert start.timestamp == start.context["timestamp"] == 10.5
    assert start.context["monotonic_time"] == 1.5
    assert start.data["seed"] == 1
    assert end.timestamp == end.context["timestamp"] == 13.5
    assert end.context["monotonic_time"] == 4.5


def test_recorder_preserves_gameplay_envelope_duration_independently_of_turn(tmp_path):
    recorder = Recorder(output_dir=tmp_path)
    recorder.on_match_start(
        SimpleNamespace(),
        [MockPlayer("A")],
        match_id="m",
        context={"batch_id": "b", "timestamp": 10.0},
    )
    event = Event(
        type="gameplay",
        data={"turn_context": {"duration": 9.0}},
        context={"timestamp": 11.0},
        timestamp=11.0,
        duration=0.321,
    )
    recorder.on_gameplay(event)
    data = json.loads((tmp_path / "m.json").read_text())
    assert data["events"][0]["duration"] == 0.321
    assert data["events"][0]["data"]["turn_context"]["duration"] == 9.0
    assert data["metadata"]["context"]["start"]["timestamp"] == 10.0


@pytest.mark.parametrize(
    "kind,data",
    [
        ("custom", {"context": {"domain": "meaning"}, "value": 1}),
        ("event", {"value": 2}),
        ("player_handshake_start", {"player": "A", "prompt_text": "", "prompt_blocks": []}),
    ],
)
def test_replay_preserves_recorded_payload_type_and_duration(kind, data):
    source = recording(
        [
            (kind, data, None),
            ("player_handshake_complete", {"player": "A", "prompt_text": "later"}, None),
        ]
    )
    capture = Capture()
    ReplayEngine(source).replay([capture], speed=0)
    actual = next(event for event in capture.events if event.type == kind)
    assert actual.data == data
    assert actual.duration == 0.321
    assert actual.timestamp == 11.0


def test_replay_context_falls_back_to_metadata_not_previous_event():
    source = recording(
        [
            ("custom", {"step": 1}, {"session_id": "override", "timestamp": 11.0}),
            ("custom", {"step": 2}, {"timestamp": 12.0}),
        ]
    )
    capture = Capture()
    ReplayEngine(source).replay([capture], speed=0)
    actual = [e for e in capture.events if e.type == "custom"]
    assert [e.context["session_id"] for e in actual] == ["override", "s"]


def test_replay_scheduler_default_respects_real_recorded_interval():
    previous = Event("custom", {}, {}, timestamp=10)
    current = Event("custom", {}, {}, timestamp=20)
    assert ReplayScheduler(speed=2).compute_delay(previous, current) == 5


def test_factory_preserves_explicit_empty_transcript():
    context = TurnContext("m", 1, 0, "A", 1.0, 0.2)
    action = ActionResult(
        "ATTACK",
        raw_response="older",
        metadata={
            "prompt_text": "",
            "raw_prompt": "older",
            "response_text": "",
            "raw_response": "older",
        },
    )
    event = EventFactory("m").turn(
        player="A", action=action, state_before={}, state_after={}, turn_context=context
    )
    assert event.data["interaction"]["prompt_text"] == ""
    assert event.data["interaction"]["response_text"] == ""


def test_collector_failures_do_not_block_durable_records_or_other_collectors(tmp_path):
    class Broken:
        def on_match_start(self, *args):
            raise RuntimeError("start")

        def on_gameplay(self, *args):
            raise RuntimeError("turn")

        def on_match_end(self):
            raise RuntimeError("end")

    class Working:
        def __init__(self):
            self.phases = []

        def on_match_start(self, *args):
            self.phases.append("start")

        def on_gameplay(self, event):
            self.phases.append("turn")
            event.data["marker"] = "mutated"

        def on_match_end(self):
            self.phases.append("end")
            return {"ok": True}

    good = Working()
    recorder = Recorder(output_dir=str(tmp_path), collectors=[Broken(), good])
    context = {"session_id": "s", "batch_id": "b", "match_id": "m", "timestamp": 10.0}
    recorder.on_match_start(SimpleNamespace(), [MockPlayer("A")], match_id="m", context=context)
    recorder.on_gameplay(Event("gameplay", {"marker": "original"}, context, timestamp=11.0))
    recorder.on_match_end(MatchResult(None, {}, [], seed=1, metadata={}), context=context)
    data = json.loads((tmp_path / "m.json").read_text())
    assert good.phases == ["start", "turn", "end"]
    assert data["events"][0]["data"]["marker"] == "original"
    assert data["collector_data"]["Working"] == {"ok": True}


def test_recorder_serialization_takes_snapshot():
    recorder = Recorder()
    event = Event("custom", {"nested": [1]}, {"match_id": "m"})
    serialized = recorder._serialize_event(event)
    event.data["nested"].append(2)
    assert serialized["data"] == {"nested": [1]}


def test_reported_zero_usage_counts_as_reported_call():
    usage = Recorder._normalize_usage_payload(
        {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost": 0.0, "model": "m"}
    )
    assert usage is not None
    assert usage["tokens"] == 0


def test_absent_usage_cost_is_not_normalized_to_zero():
    usage = Recorder._normalize_usage_payload(
        {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5, "model": "m"}
    )
    assert usage is not None
    assert usage["cost"] is None


def test_base_spectator_catch_all_handles_unimplemented_inherited_stubs():
    class AllEvents(Spectator):
        def __init__(self):
            super().__init__()
            self.events = []

        def on_event(self, event):
            self.events.append(event)

    spectator = AllEvents()
    bus = EventBus()
    bus.subscribe(spectator)
    bus.emit("gameplay", example=42)
    assert len(spectator.events) == 1


def gameplay():
    return EventFactory("m").turn(
        player="A",
        action=ActionResult("ATTACK"),
        state_before={"hp": 10},
        state_after={"hp": 0},
        turn_context=TurnContext("m", 1, 0, "A", 1.0, 0.2),
    )


def test_projector_accepts_canonical_simultaneous_event_without_single_actor():
    event = gameplay()
    event.data["mechanic"] = "simultaneous"
    del event.data["player"]
    projector = MatchSurfaceProjector(sink=InMemorySink())
    projector.on_gameplay(event)
    assert len(projector.frames) == 1
    assert projector.frames[0]["player"] is None


def test_projector_delta_distinguishes_absence_null_and_dotted_keys():
    delta = MatchSurfaceProjector._state_delta(
        {"a.b": 1, "a": {"b": 2}, "removed": None},
        {"a.b": 3, "a": {"b": 4}, "added": None},
    )
    assert len(delta) == 4
    assert delta["a\\.b"] == {"before": 1, "after": 3}
    assert delta["a.b"] == {"before": 2, "after": 4}
    assert delta["removed"]["after_present"] is False
    assert delta["added"]["before_present"] is False


@pytest.mark.parametrize("concurrency", [1, 2])
def test_entire_surface_is_equal_for_live_memory_replay_and_file_replay(tmp_path, concurrency):
    from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame

    live_sink = InMemorySink()
    config = AgentDeckConfig(
        seed=41,
        run_dir=str(tmp_path),
        max_turns=4,
        concurrency=concurrency,
        log_level=None,
        log_file_levels=[],
        monitors=[],
    )
    with AgentDeck(session=config, spectators=[MatchSurfaceProjector(sink=live_sink)]) as deck:
        result = deck.play(
            game=FixedDamageGame(max_health=20, attack_damage=20),
            players=[MockPlayer("A", actions=["ATTACK"]), MockPlayer("B", actions=["ATTACK"])],
            matches=1,
        ).single
        live = copy.deepcopy(live_sink.document)
        memory_sink = InMemorySink()
        deck.replay(match=result, spectators=[MatchSurfaceProjector(sink=memory_sink)], speed=0)
        file_sink = InMemorySink()
        path = next(Path(deck.session.record_directory).glob("match_*.json"))
        deck.replay(path=path, spectators=[MatchSurfaceProjector(sink=file_sink)], speed=0)
    assert live == memory_sink.document == file_sink.document


def test_projector_reuse_for_same_match_starts_fresh():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    for _ in range(2):
        projector.on_match_start(None, [], "m")
        projector.on_gameplay(gameplay())
        projector.on_match_end(MatchResult(None, {}, [], seed=1, metadata={}))
        assert len(sink.document["frames"]) == 1


def test_projector_preserves_empty_lifecycle_values():
    projector = MatchSurfaceProjector(sink=InMemorySink())
    data = {
        "player": "A",
        "prompt_text": "",
        "prompt_blocks": [],
        "response_text": "",
        "normalized_response": "replacement",
        "controller_metadata": {},
    }
    projector.on_player_handshake_complete(Event("player_handshake_complete", data, {}))
    captured = projector.handshakes[0]
    for field in ("prompt_text", "prompt_blocks", "response_text", "controller_metadata"):
        assert captured[field] == data[field]


def test_projector_does_not_reconstruct_absent_lifecycle_retry_provenance():
    projector = MatchSurfaceProjector(sink=InMemorySink())
    projector.on_player_conclusion(
        Event(
            "player_conclusion",
            {
                "player": "A",
                "provider_call": {"call_id": "observed"},
            },
            {},
        )
    )
    assert "retry_durations" not in projector.conclusions[0]
    assert "attempt_durations" not in projector.conclusions[0]


def test_projector_rejects_unknown_marker_source_without_losing_frame():
    class BadMarker:
        def markers_for_frame(self, frame):
            return [{"id": "x", "source": "unspecified"}]

    projector = MatchSurfaceProjector(sink=InMemorySink(), marker_providers=[BadMarker()])
    projector.on_gameplay(gameplay())
    assert len(projector.frames) == 1
    assert projector.markers == []
    assert projector.diagnostics[0]["kind"] == "marker_provider_error"


def test_redaction_failure_prevents_any_later_export_of_that_match(tmp_path):
    sink = JsonArtifactSink(tmp_path)

    def redactor(payload):
        if "state_before" in payload:
            raise ValueError("frame redaction failed")
        return payload

    projector = MatchSurfaceProjector(sink=sink, redactor=redactor)
    bus = EventBus()
    bus.subscribe(projector)
    bus.emit("match_start", game=None, players=[], match_id="m")
    bus._emit_event(gameplay())  # EventBus isolates this error; writing must remain blocked.
    bus.emit("match_end", result=MatchResult(None, {}, [], seed=1, metadata={}))
    assert sink.last_path is None
    assert not (tmp_path / "m.json").exists()


@pytest.mark.parametrize("match_id", ["../escaped", "sub/name", r"..\escaped", "/absolute"])
def test_artifact_sink_confines_record_identifiers_to_output_directory(tmp_path, match_id):
    sink = JsonArtifactSink(tmp_path / "out")
    with pytest.raises(ValueError, match="match_id"):
        sink.finish({"match": {"match_id": match_id}})
    assert not (tmp_path / "escaped.json").exists()


def test_projector_keeps_unavailable_cost_unknown():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    event = gameplay()
    event.data["interaction"]["usage_info"] = {"total_tokens": 7, "model": "m"}
    projector.on_gameplay(event)
    assert sink.frames[0]["economics"]["cost"] is None
    assert projector.document["economics"]["total_cost"] is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("events", {}),
        ("final_state", []),
        ("seed", True),
        ("metadata", []),
        ("events", [{"type": "x", "data": []}]),
    ],
)
def test_load_match_rejects_malformed_current_record(tmp_path, field, value):
    payload = recording([])
    payload[field] = value
    path = tmp_path / "m.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        Recorder.load_match(path)


def test_atomic_record_write_failure_keeps_original_and_cleans_staging(tmp_path):
    recorder = Recorder(output_dir=str(tmp_path))
    target = tmp_path / "m.json"
    target.write_text('{"original": true}')
    with pytest.raises((TypeError, ValueError)):
        recorder._atomic_write(str(target), {"unsupported": object()})
    assert json.loads(target.read_text()) == {"original": True}
    assert list(tmp_path.iterdir()) == [target]


def test_logger_closes_owned_files_but_preserves_external_handler(tmp_path):
    from agentdeck.core.logging import AgentDeckLogger, InMemoryLogHandler, LoggingConfig
    from agentdeck.core.session import AgentDeckConfig, SessionContext
    from agentdeck.core.types import LogLevel
    import logging

    session = SessionContext.create(AgentDeckConfig(run_dir=str(tmp_path)))
    extra = InMemoryLogHandler()
    logger = AgentDeckLogger(
        session,
        LoggingConfig(console_level=None, file_levels=[LogLevel.INFO], extra_handlers=[extra]),
    )
    files = [h for h in logger.logger.handlers if isinstance(h, logging.FileHandler)]
    logger.info("persisted")
    logger.close()
    logger.close()
    assert all(handler.stream is None for handler in files)
    assert not extra._closed


def test_logger_redacts_known_secret_from_message_and_exception_chain(tmp_path, monkeypatch):
    from agentdeck.core.logging import create_memory_logger
    from agentdeck.core.session import AgentDeckConfig, SessionContext

    secret = "fake-audit-credential-not-a-real-key"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    logger, memory = create_memory_logger(
        SessionContext.create(AgentDeckConfig(run_dir=str(tmp_path)))
    )
    try:
        try:
            raise ValueError("inner " + secret)
        except ValueError as inner:
            raise RuntimeError("outer " + secret) from inner
    except RuntimeError as error:
        logger.error("diagnostic " + secret, error=error)
    assert secret not in "\n".join(record.getMessage() for record in memory.records)
    assert all(record.exc_info is None for record in memory.records)


def test_statistics_use_observed_durations_and_do_not_count_aborts_as_draws():
    from agentdeck.spectators.stats import StatsTracker

    tracker = StatsTracker()
    tracker.on_match_start(None, [MockPlayer("A")], "m", context={"timestamp": 0.0})
    tracker.on_gameplay(gameplay())
    tracker.on_match_end(
        MatchResult(None, {}, [], seed=1, metadata={"duration": 3.0, "outcome": "aborted"})
    )
    assert tracker.draws == 0
    assert tracker.match_durations == [3.0]
    assert tracker.turn_durations.values("A") == [0.2]


def test_surface_preserves_available_subtotal_across_unknown_frame_costs():
    projector = MatchSurfaceProjector(sink=InMemorySink())
    for index, cost in enumerate((0.2, None, 0.3)):
        event = gameplay()
        event.data["phase_index"] = index
        event.data["interaction"]["usage_info"] = {"cost": cost, "tokens": 1}
        projector.on_gameplay(event)
    assert projector.document["economics"]["total_cost"] is None
    assert projector.document["economics"]["known_total_cost"] == pytest.approx(0.5)


@pytest.mark.parametrize("total", [0, 7])
def test_reporter_displays_canonical_tokens_and_missing_quantities_honestly(total):
    from agentdeck.spectators.reporter import MatchReporter

    messages = []
    reporter = MatchReporter(logger=SimpleNamespace(info=messages.append), show_state_changes=False)
    event = gameplay()
    event.data["interaction"]["usage_info"] = {"tokens": total, "completion_tokens": None}
    reporter.on_gameplay(event)
    usage = next(message for message in messages if message.startswith("API Usage"))
    assert f"total_tokens={total}" in usage
    assert "prompt=unknown" in usage
    assert "completion=unknown" in usage
