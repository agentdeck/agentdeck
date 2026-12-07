"""
EventBus implementation for AgentDeck v1.0.0 framework.

Implements the event distribution mechanism per:
- SPEC-OBSERVABILITY v1.0.0 §3-4
- SPEC-SPECTATOR v1.0.0 §5.1-5.3
- SPEC.md §5.4

Key features:
- Duck-typed handler routing (on_<event_name>(event) or on_<event_name>(**kwargs))
- Deep copy payload cloning (prevents spectator mutations from leaking)
- Error isolation (spectator exceptions logged, execution continues)
- Snapshot iteration (safe subscription changes during emit)
- EventContext envelope construction (session/batch/match/phase metadata)
"""

from __future__ import annotations

import copy
import inspect
import logging
import signal
import threading
import time
from contextlib import contextmanager
from dataclasses import fields, is_dataclass
from types import FrameType
from typing import Any, Callable, Dict, Iterator, List, Optional, Union

from .types import Event, EventContext, EventType

# Module-level logger per SPEC (IMPLEMENTATION_KICKOFF.md Design Decision #4)
logger = logging.getLogger("agentdeck.event_bus")


class EventBus:
    """
    Event distribution system for spectator observation.

    Per SPEC-OBSERVABILITY v1.0.0, EventBus routes events to spectators using
    duck-typed handler methods. Spectators implement on_<event_name> methods
    to receive events they care about.

    Critical invariants:
    - EI1: Spectator exceptions MUST be caught and logged (never propagate)
    - Payload cloning: Each spectator receives deep-copied event data
    - Snapshot iteration: Spectators can unsubscribe during event emission

    Handler signatures supported:
    1. Modern: on_<event_name>(event: Event)
    2. Legacy: on_<event_name>(**kwargs)
    3. Fallback: on_event(event: Event) for custom domain events

    Example usage:
        >>> bus = EventBus()
        >>> bus.subscribe(my_spectator)
        >>> bus.emit(EventType.MATCH_START, match_id="m1", players=["Alice", "Bob"])
        >>> bus.emit("bid_placed", player="Alice", bid=100)  # Custom event

    Attributes:
        _spectators: List of subscribed spectators (order preserved)
        _base_context: Base EventContext fields (session_id, batch_id, match_id)
    """

    def __init__(self, session_id: Optional[str] = None, logger: Optional[Any] = None):
        """
        Initialize EventBus with optional session context.

        Args:
            session_id: Optional session identifier for EventContext envelope
            logger: Optional logger for exception handling (defaults to module logger)

        Note: Console will set additional context fields (batch_id, match_id)
              via update_context() as execution progresses.
        """
        self._spectators: List[Any] = []
        self._base_context: Dict[str, Any] = {}
        self._logger = logger  # If provided, use for exception logging instead of module logger
        self._interrupt_deferral_depth = 0
        self._deferred_interrupt: Optional[KeyboardInterrupt] = None
        self._interruptible_observer = False
        self._force_interrupt = False

        if session_id is not None:
            self._base_context["session_id"] = session_id

    @contextmanager
    def defer_interrupts(self) -> Iterator[None]:
        """Drain already captured events before honoring a user interruption.

        Console uses this only while replaying buffered execution facts. It does
        not authorize another Game step or participant response. Nested scopes
        let one parallel Batch finish delivery before the original stop escapes.
        """
        outermost = self._interrupt_deferral_depth == 0
        previous_handler: Optional[Callable[[int, Optional[FrameType]], Any]] = None
        deferred_signals: List[tuple[int, Optional[FrameType]]] = []
        signals_seen = 0
        failed = False

        def remember_signal(signum: int, frame: Optional[FrameType]) -> None:
            nonlocal signals_seen
            signals_seen += 1
            if signals_seen > 1 and previous_handler is not None:
                self._force_interrupt = True
                previous_handler(signum, frame)
                return
            if self._interruptible_observer and previous_handler is signal.default_int_handler:
                # Stop an arbitrary observer immediately; EventBus retains the
                # interruption and delivers the fact to remaining subscribers.
                raise KeyboardInterrupt()
            if not deferred_signals:
                deferred_signals.append((signum, frame))

        if outermost:
            self._deferred_interrupt = None
            self._force_interrupt = False
            if threading.current_thread() is threading.main_thread():
                candidate = signal.getsignal(signal.SIGINT)
                # Preserve host SIG_IGN/SIG_DFL behavior. Python's normal Ctrl-C
                # handler is callable, as are host-installed custom handlers.
                if callable(candidate):
                    previous_handler = candidate
                    signal.signal(signal.SIGINT, remember_signal)
        self._interrupt_deferral_depth += 1
        try:
            yield
        except BaseException:
            failed = True
            raise
        finally:
            self._interrupt_deferral_depth -= 1
            if outermost:
                if previous_handler is not None:
                    signal.signal(signal.SIGINT, previous_handler)
                interrupted = self._deferred_interrupt
                self._deferred_interrupt = None
                self._force_interrupt = False
                if not failed:
                    if deferred_signals and previous_handler is not None:
                        pending_signal = deferred_signals[0]
                        previous_handler(pending_signal[0], pending_signal[1])
                    if interrupted is not None:
                        raise interrupted

    def subscribe(self, spectator: Any) -> None:
        """
        Register spectator for event delivery.

        Per SPEC-SPECTATOR §5.2 SS1-SS2, spectators implement on_<event_name>
        methods using duck typing. No base class required.

        Args:
            spectator: Any object with on_* methods

        Example:
            >>> class MySpectator:
            ...     def on_match_start(self, event):
            ...         print(f"Match started: {event.data['match_id']}")
            >>> bus.subscribe(MySpectator())
        """
        self._spectators.append(spectator)

    def unsubscribe(self, spectator: Any) -> None:
        """
        Remove spectator from delivery.

        Safe to call during event emission (deferred removal via snapshot).

        Args:
            spectator: Previously subscribed spectator
        """
        for index, registered in enumerate(self._spectators):
            if registered is spectator:
                del self._spectators[index]
                break

    def update_context(self, **context_fields: Any) -> None:
        """
        Update base EventContext fields.

        Called by Console to set session/batch/match IDs as execution progresses.

        Args:
            **context_fields: Context fields to update (session_id, batch_id, match_id, etc.)

        Example:
            >>> bus.update_context(batch_id="batch-123")
            >>> bus.update_context(match_id="match-456", phase_index=0)
        """
        self._base_context.update(context_fields)

    def clear_context(self, *fields: str) -> None:
        """
        Clear specific EventContext fields.

        Called by Console when exiting scopes (e.g., clear match_id after MATCH_END).

        Args:
            *fields: Field names to remove from base context

        Example:
            >>> bus.clear_context('match_id', 'phase_index')
        """
        for field in fields:
            self._base_context.pop(field, None)

    def emit(self, event_type: Union[EventType, str], **data: Any) -> Event:
        """
        Construct Event object and route to spectator handlers.

        Per SPEC.md §5.4, this method:
        1. Normalizes enum to string (EventType.MATCH_START → "match_start")
        2. Constructs EventContext envelope (adds timestamps to base context)
        3. Creates Event object with cloned data
        4. Routes to spectators using duck typing
        5. Isolates spectator errors (log and continue)

        Args:
            event_type: EventType enum or string (e.g., "bid_placed")
            **data: Event-specific payload (must be JSON-serializable)

        Routing logic:
            - Tries: on_<event_name>(event)  [preferred modern signature]
            - Falls back: on_<event_name>(**kwargs)  [legacy signature]
            - Falls back: on_event(event)  [catch-all for custom events]

        Error handling (EI1 invariant):
            - Catches ALL spectator exceptions
            - Logs exception with spectator name and event type
            - Continues with remaining spectators (never propagates)

        Returns:
            The base `Event` object emitted through the bus (with resolved context and timestamps).

        Example:
            >>> bus.emit(EventType.MATCH_START, match_id="m1", players=["A", "B"])
            >>> bus.emit("bid_placed", player="Alice", bid=100)
        """
        return self._emit_event(self._make_event(event_type, **data))

    def _make_event(self, event_type: Union[EventType, str], **data: Any) -> Event:
        """Prepare the canonical envelope before framework custody and delivery."""
        # Step 1: Normalize event type to string
        if isinstance(event_type, EventType):
            event_name = event_type.value
        elif isinstance(event_type, str):
            event_name = event_type
        else:
            raise TypeError(
                f"event_type must be EventType enum or str, " f"got {type(event_type).__name__}"
            )

        # Step 2: Construct EventContext envelope
        # Hybrid approach (Design Decision #2):
        # - Base context from Console (session_id, batch_id, match_id, phase_index)
        # - Timestamps added here by EventBus
        context: EventContext = {
            **self._base_context,  # type: ignore
        }
        # Preserve externally supplied timestamps (e.g., parallel worker replay)
        # and only synthesize when absent.
        context.setdefault("timestamp", time.time())
        context.setdefault("monotonic_time", time.monotonic())

        # Step 3: Create base Event object (will be cloned for each spectator)
        base_event = Event(
            type=event_name,
            data=data,
            context=context,
            timestamp=context["timestamp"],
            duration=0.1,  # Default duration (may be updated later)
        )

        return base_event

    def _emit_event(self, base_event: Event) -> Event:
        """Deliver an existing envelope without regenerating recorded facts."""
        event_name = base_event.type
        # Step 4: Route to spectators using snapshot iteration
        # Per Design Decision #5: Use snapshot to allow unsubscribe during emit
        spectators_snapshot = list(self._spectators)
        interrupted: Optional[KeyboardInterrupt] = None

        for spectator in spectators_snapshot:
            try:
                # Clone event for this spectator (prevents mutation leakage)
                cloned_event = self._clone_event(base_event)

                # Try routing in order: on_<event_name> → on_event
                was_interruptible = self._interruptible_observer
                self._interruptible_observer = not callable(
                    getattr(spectator, "_record_delivery_error", None)
                )
                try:
                    self._route_to_spectator(spectator, event_name, cloned_event)
                finally:
                    self._interruptible_observer = was_interruptible

            except KeyboardInterrupt as error:
                if self._force_interrupt:
                    raise
                # Finish distributing this already committed fact, including
                # to a Recorder later in subscription order, then honor stop.
                if interrupted is None:
                    interrupted = error
            except Exception as e:
                report = getattr(spectator, "_record_delivery_error", None)
                if callable(report):
                    try:
                        report(event_name, base_event.context, e)
                    except Exception:
                        logger.exception("Observer could not retain its delivery diagnostic")
                # EI1 invariant: Catch and log, never propagate
                # Use injected logger if available (for session context), else module logger
                error_logger = self._logger if self._logger else logger

                # Handle different logger APIs:
                # - AgentDeckLogger: uses error(msg, error=exception)
                # - Standard logging: uses error(msg, exc_info=True)
                message = f"Spectator error in {spectator.__class__.__name__}.on_{event_name}"
                try:
                    from .logging import AgentDeckLogger

                    if isinstance(error_logger, AgentDeckLogger):
                        error_logger.error(message, error=e)
                    else:
                        error_logger.error(message, exc_info=True)
                except Exception:
                    # A failed diagnostic sink must not defeat spectator isolation.
                    try:
                        logger.error(message, exc_info=(type(e), e, e.__traceback__))
                    except Exception:
                        pass

        if interrupted is not None:
            if self._interrupt_deferral_depth:
                self._deferred_interrupt = self._deferred_interrupt or interrupted
            else:
                raise interrupted
        return base_event

    def _route_to_spectator(self, spectator: Any, event_name: str, event: Event) -> None:
        """
        Route event to appropriate spectator handler.

        Tries handlers in order:
        1. on_<event_name>(event) - Modern signature
        2. on_<event_name>(**kwargs) - Legacy signature
        3. on_event(event) - Fallback for custom domain events

        Args:
            spectator: Spectator to route to
            event_name: Normalized event name (e.g., "match_start", "bid_placed")
            event: Cloned Event object
        """
        # Primary handler: on_<event_name>
        handler = getattr(spectator, f"on_{event_name}", None)
        from .base.spectator import Spectator

        # Inherited no-op helpers are not an implemented event-specific handler.
        if getattr(handler, "__func__", None) is getattr(Spectator, f"on_{event_name}", None):
            handler = None

        if handler:
            # Determine signature: Event object vs **kwargs
            if self._expects_event_signature(handler):
                # Modern signature: on_match_start(event: Event)
                handler(event)
            else:
                # Legacy signature: on_match_start(**kwargs)
                # Include context in kwargs for lifecycle/domain handler parity.
                kwargs = {**event.data, "context": event.context}
                handler(**kwargs)
            return

        # Fallback for all events (including lifecycle): on_event
        # Per SPEC-SPECTATOR §5.1 HC2, on_event is a catch-all for ANY event
        # when specific handler (on_<event_name>) is not implemented
        fallback = getattr(spectator, "on_event", None)
        if fallback:
            # Check signature for on_event
            if self._expects_event_signature(fallback):
                fallback(event)
            else:
                # Legacy: on_event(event, context=None)
                fallback(event, context=event.context)
            return

        # No handler found - silently skip (duck typing per SPEC-SPECTATOR HC1)

    def _expects_event_signature(self, handler: Any) -> bool:
        """
        Detect whether handler expects Event object vs **kwargs.

        Modern signature: on_match_start(event: Event)
        Legacy signature: on_match_start(**kwargs) or on_match_start(result, context=None, **data)

        Detection logic:
        - Modern: Exactly 1 positional parameter named 'event', no VAR_KEYWORD
        - Legacy: Multiple params OR VAR_KEYWORD (**kwargs) OR param not named 'event'

        Args:
            handler: Callable to inspect

        Returns:
            True if modern Event signature, False if legacy **kwargs
        """
        try:
            sig = inspect.signature(handler)
        except (TypeError, ValueError):
            # Can't inspect (e.g., builtin) - assume legacy
            return False

        params = list(sig.parameters.values())

        # Filter to positional parameters only (ignore self, cls)
        positional = [
            p
            for p in params
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            and p.default is inspect.Parameter.empty
        ]

        # Has VAR_KEYWORD (**kwargs)? → Legacy signature
        if any(p.kind == p.VAR_KEYWORD for p in params):
            return False

        # Exactly 1 required positional param AND named 'event'? → Modern signature
        if len(positional) == 1 and positional[0].name == "event":
            return True

        # Otherwise → Legacy signature
        return False

    def _clone_event(self, event: Event) -> Event:
        """
        Create deep copy of Event to isolate spectator mutations.

        Per SPEC.md §5.4 and Design Decision #1: Use copy.deepcopy for safety,
        but avoid deepcopying Player/Game/Spectator objects which may contain
        unpicklable elements (e.g., OpenAI client with thread locks).

        Args:
            event: Base Event object to clone

        Returns:
            New Event with deep-copied data dict and independent context dict

        Note: Both event.data AND event.context are cloned to prevent mutations
              from leaking between spectators (per SPEC.md §5.4 payload cloning).
        """
        # Import here to avoid circular dependency
        from .base.game import Game
        from .base.player import Player
        from .base.spectator import Spectator

        # Live participants remain read-only references, wherever they occur in
        # lifecycle payloads. Their containers and all ordinary facts are copied.
        memo: Dict[int, Any] = {}
        seen = set()

        def retain_live_references(value: Any) -> None:
            identity = id(value)
            if identity in seen:
                return
            seen.add(identity)
            if isinstance(value, (Player, Game, Spectator)):
                memo[identity] = value
            elif isinstance(value, dict):
                for item in value.values():
                    retain_live_references(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    retain_live_references(item)
            elif is_dataclass(value) and not isinstance(value, type):
                for item in fields(value):
                    retain_live_references(getattr(value, item.name))

        retain_live_references(event.data)
        cloned_data = copy.deepcopy(event.data, memo)

        return Event(
            type=event.type,
            data=cloned_data,
            context=copy.deepcopy(event.context),
            timestamp=event.timestamp,
            duration=event.duration,
        )
