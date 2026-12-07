"""Stop after persisting already executed facts, without another provider call."""

import json
import signal

import pytest

from agentdeck import AgentDeck, AgentDeckConfig, ConclusionPolicy, GameStatus, MockPlayer
from agentdeck.core.event_bus import EventBus
from agentdeck.core.mechanics.turn_based import TurnBasedGame
from agentdeck.core.recorder import Recorder
from agentdeck.core.types import ParseFailurePolicy


class OneDecision(TurnBasedGame):
    instructions = "Choose WAIT once."
    allowed_actions = ["WAIT"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def setup(self, players, seed):
        return {"done": False}

    def get_view(self, state, player):
        return dict(state)

    def update(self, state, player, action, *, rng):
        return {"done": True}

    def status(self, state):
        return GameStatus(is_over=state["done"])

    def on_action_parse_failure(self, player, error, turn_context):
        return ParseFailurePolicy.ABORT_MATCH


@pytest.mark.parametrize("concurrency,expected_records", [(1, 1), (2, 2)])
@pytest.mark.parametrize("mode", ["exception", "sigint", "write_sigint"])
def test_stop_drains_completed_artifacts_once(
    tmp_path, monkeypatch, concurrency, expected_records, mode
):
    calls = []

    class CountingPlayer(MockPlayer):
        def get_response(self, prompt):
            calls.append(self._active_phase)
            return super().get_response(prompt)

    class Stop:
        stopped = False

        def on_match_start(self, event):
            if mode == "write_sigint":
                return
            if not self.stopped:
                self.stopped = True
                if mode == "sigint":
                    signal.raise_signal(signal.SIGINT)
                    pytest.fail("An interrupted ordinary observer must stop immediately")
                else:
                    raise KeyboardInterrupt("stop during buffered delivery")

    class OrdinaryFailure:
        def on_gameplay(self, event):
            raise ValueError("isolated observer failure")

    class OrderedDecision(OneDecision):
        def get_player_order(self, players, *, rng, match_context):
            return None

    previous = signal.getsignal(signal.SIGINT)
    if mode == "write_sigint":
        original = Recorder._atomic_write
        signalled = False

        def interrupted_write(self, path, payload, **kwargs):
            nonlocal signalled
            if payload.get("match_id") and not signalled:
                signalled = True
                signal.raise_signal(signal.SIGINT)
            return original(self, path, payload, **kwargs)

        monkeypatch.setattr(Recorder, "_atomic_write", interrupted_write)
    with AgentDeck(
        game=OrderedDecision() if concurrency == 1 else OneDecision(),
        spectators=[Stop(), OrdinaryFailure()],
        session=AgentDeckConfig(
            run_dir=tmp_path,
            concurrency=2,
            seed=19,
            log_level=None,
            log_file_levels=[],
            monitors=[],
            conclusion=ConclusionPolicy(enabled=False),
        ),
    ) as deck:
        with pytest.raises(KeyboardInterrupt):
            deck.play([CountingPlayer("P", actions=["WAIT"])], matches=2)
        assert deck.total_matches == expected_records
    assert signal.getsignal(signal.SIGINT) is previous
    assert len(calls) == expected_records * 2
    records = [json.loads(path.read_text()) for path in tmp_path.rglob("match_*.json")]
    assert len(records) == expected_records
    for record in records:
        assert record["final_state"]["done"] is True
        assert record["ended_at"] is not None
        assert sum(event["type"] == "gameplay" for event in record["events"]) == 1
        assert sum(event["type"] == "player_handshake_complete" for event in record["events"]) == 1
    inspected = Recorder.inspect_batch(next(tmp_path.rglob("batch_*.json")))
    assert inspected["status"] == "closed"
    assert len(inspected["references"]) == expected_records
    assert all(ref["state"] == "fixed_available" for ref in inspected["references"])


def test_nested_deferral_restores_custom_handler_on_failure():
    bus = EventBus()
    previous = signal.getsignal(signal.SIGINT)
    observed = []

    def custom_handler(signum, frame):
        observed.append(signum)

    signal.signal(signal.SIGINT, custom_handler)
    try:
        with bus.defer_interrupts():
            with bus.defer_interrupts():
                signal.raise_signal(signal.SIGINT)
                assert observed == []
            assert observed == []
        assert observed == [signal.SIGINT]
        assert signal.getsignal(signal.SIGINT) is custom_handler
        with pytest.raises(ValueError, match="original"):
            with bus.defer_interrupts():
                raise ValueError("original")
        assert signal.getsignal(signal.SIGINT) is custom_handler
        assert bus._interrupt_deferral_depth == 0
    finally:
        signal.signal(signal.SIGINT, previous)


def test_second_sigint_forces_stop_and_restores_handler():
    bus = EventBus()
    previous = signal.getsignal(signal.SIGINT)
    with pytest.raises(KeyboardInterrupt):
        with bus.defer_interrupts():
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)
            pytest.fail("Second SIGINT must stop immediately")
    assert signal.getsignal(signal.SIGINT) is previous
    assert bus._interrupt_deferral_depth == 0
