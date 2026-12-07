"""Structured match reporting spectator for AgentDeck."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from ..core.base.spectator import Spectator
from ..core.types import Event, EventContext, MatchResult
from ..utils.outcome import has_team_result_scope, outcome_label


class MatchReporter(Spectator):
    """
    Provides structured match reporting across the full match lifecycle.

    Per SPEC-SPECTATOR v1.3.0:
    - HC1-HC4: Duck-typed handlers, read-only, quick completion
    - SS1-SS4: Resets state per batch/match, tolerates missing context
    - EI1-EI3: Error-safe, no execution mutations
    - LI1-LI5: Uses injected logger for INFO-level output to core streams

    Output includes:
    - Match start with game/players
    - Handshake phase: player acknowledgments
    - Turn-by-turn reporting: player, reasoning, action, token usage, state changes, duration
    - Conclusion phase: player reflections
    - Match completion with winner, turns, total duration

    Example output:
        Match match_abc123 starting
        Game: FixedDamageGame
        Players: ['GPT-A', 'GPT-B']
        ✓ GPT-A handshake: OK
        ✓ GPT-B handshake: READY

        Turn 1: GPT-A
        Reasoning: Opponent is at full health, attacking is the best strategy to reduce their HP
        Action: ATTACK
        Usage: tokens=155 (prompt=153, completion=2)
        State After:
        Δ last_action.GPT-A:None->ATTACK, health.GPT-B:100->80
        Turn Duration: 1.04s

        💭 GPT-A reflection: Good match, aggressive strategy paid off
        💭 GPT-B reflection: Should have defended more early on

        Match match_abc123 complete
        Winner: GPT-A
        Turns: 21
        Duration: 18.00s
    """

    def __init__(self, *, logger: Any = None, show_state_changes: bool = True) -> None:
        """
        Initialize match reporter.

        Args:
            logger: Optional logger (auto-injected by Console/ReplayEngine per LI1)
            show_state_changes: Show state delta after each turn
        """
        super().__init__(logger=logger)
        self.show_state_changes = show_state_changes

        # Match state (reset per match)
        self.match_id: Optional[str] = None
        self.match_start_time: float = 0.0
        self.turn_start_time: float = 0.0
        self.game_name: Optional[str] = None
        self.player_names: List[str] = []
        self.first_player_selected: bool = False

        # Handshake prompt cache (keyed by player name)
        self._handshake_prompts: Dict[str, str] = {}

    def on_match_start(
        self,
        game: Any,
        players: List[Any],
        match_id: Optional[str] = None,
        context: Optional[EventContext] = None,
        **kwargs: Any,  # Accept player ordering fields (seed, player_order, etc.)
    ) -> None:
        """Display match start banner. Per SS3: explicit state reset."""
        self.match_id = match_id
        self.match_start_time = time.time()
        self.game_name = game.__class__.__name__ if game else "Unknown"
        self.player_names = [p.name for p in players] if players else []
        self.first_player_selected = False

        # Clear handshake prompt cache (SS3: reset state between matches)
        self._handshake_prompts.clear()

        # Log match start
        if self.logger:
            self.logger.info(f"Match {match_id} starting")
            self.logger.info(f"Game: {self.game_name}")
            self.logger.info(f"Players: {self.player_names}")

    def on_dialogue_turn(self, event: Event) -> None:
        """
        Cache handshake prompts for later display.

        When a dialogue turn with phase="handshake" arrives, store the prompt
        text so we can display it alongside the handshake completion/abort.
        """
        data = event.data
        phase = data.get("phase")

        if phase == "handshake":
            player = data.get("player")
            # Recorder/replay use prompt_text; live dialogue_turn events use prompt
            prompt_text = data.get("prompt_text") or data.get("prompt") or ""

            if player and prompt_text:
                self._handshake_prompts[player] = prompt_text

    def on_player_handshake_complete(self, event: Event) -> None:
        """Display player handshake completion with full prompt context."""
        if not self.logger:
            return

        data = event.data
        player = data.get("player", "Unknown")
        response = (
            data.get("normalized_response") or data.get("response_text") or data.get("response", "")
        )

        # Log the handshake acceptance
        prompt = data.get("prompt_text") or self._handshake_prompts.get(player)
        if prompt:
            cleaned = prompt.replace("\\n", "\n")
            self.logger.info(f"{player} handshake instructions:")
            self.logger.info(cleaned)

            # Clear the cached prompt if we stored it locally
            self._handshake_prompts.pop(player, None)

        self.logger.info(f"✓ {player} handshake: {response}")

    def on_player_handshake_abort(self, event: Event) -> None:
        """Display player handshake rejection with full prompt context."""
        if not self.logger:
            return

        data = event.data
        player = data.get("player", "Unknown")
        reason = data.get("reason", "No reason provided")

        # Log the handshake rejection
        prompt = event.data.get("prompt_text") or self._handshake_prompts.get(player)
        if prompt:
            cleaned = prompt.replace("\\n", "\n")
            self.logger.info(f"{player} handshake instructions:")
            self.logger.info(cleaned)

            # Clear the cached prompt if we stored it locally
            self._handshake_prompts.pop(player, None)

        self.logger.info(f"✗ {player} rejected handshake: {reason}")

    def on_gameplay(self, event: Event) -> None:
        """
        Report turn-by-turn gameplay.

        Per HC3: Read-only access to event data.
        Per SPEC-OBSERVABILITY §3.2: GAMEPLAY event has mechanic, phase_index,
        state_before, state_after, player, action, metadata, etc.
        """
        if not self.logger:
            return

        data = event.data
        ctx = event.context

        # Extract turn info
        mechanic = data.get("mechanic")
        collected = data.get("step_kind") == "decision"
        if mechanic != "turn_based" and not collected:
            return  # Preserve unsupported historical mechanic behavior.

        # Get current player from GAMEPLAY event
        player = data.get("player")
        if not player:
            return

        # Check if this is phase 0 (first turn) - log first player selection
        phase_index = ctx.get("phase_index", data.get("phase_index", 0))
        if not collected and phase_index == 0 and not self.first_player_selected:
            player_index = self.player_names.index(player) if player in self.player_names else -1
            if player_index >= 0:
                self.logger.info(f"🎲 First player selected: {player} (index {player_index})")
                self.first_player_selected = True

        # Start timing this turn
        self.turn_start_time = time.time()

        # Extract action info from canonical GameplayEventData.
        action_obj = data.get("action")
        if not isinstance(action_obj, dict):
            return  # No action to report

        action_text = action_obj.get("value", "UNKNOWN")
        reasoning = action_obj.get("reasoning")
        if not isinstance(action_text, str):
            action_text = str(action_text)

        # Extract turn context if available
        turn_context = data.get("turn_context", {})
        turn_number = turn_context.get("turn_number", int(phase_index) + 1)  # 1-based for display

        # Log turn header
        self.logger.info(
            f"Phase {turn_number}: {player} decision collected"
            if collected
            else f"Turn {turn_number}: {player}"
        )

        # Show reasoning if available (from ReasoningController)
        if reasoning:
            self.logger.info(f"Reasoning: {reasoning}")

        if collected and data.get("decision_status") == "skipped":
            self.logger.info("Decision skipped by policy; no parsed Game action")
        else:
            self.logger.info(f"{'Collected action' if collected else 'Action'}: {action_text}")

        # Show token usage if available in canonical interaction metadata.
        interaction = data.get("interaction") or {}
        usage_info = interaction.get("usage_info") if isinstance(interaction, dict) else None
        if usage_info:
            prompt_tokens = usage_info.get("prompt_tokens")
            completion_tokens = usage_info.get("completion_tokens")
            total_tokens = usage_info.get("tokens", usage_info.get("total_tokens"))
            prompt_tokens = "unknown" if prompt_tokens is None else prompt_tokens
            completion_tokens = "unknown" if completion_tokens is None else completion_tokens
            total_tokens = "unknown" if total_tokens is None else total_tokens
            self.logger.info(
                f"API Usage (this {'decision' if collected else 'turn'}): "
                f"total_tokens={total_tokens} (prompt={prompt_tokens}, completion={completion_tokens})"
            )

        # Show state changes if enabled
        if self.show_state_changes and not collected:
            state_before = data.get("state_before", {})
            state_after = data.get("state_after", {})

            # Compute delta
            changes = self._compute_state_delta(state_before, state_after)
            if changes:
                self.logger.info("State After:")
                self.logger.info(f"Δ {changes}")

        # Show turn duration
        turn_duration = turn_context.get("duration", event.duration)
        if turn_duration is not None:
            label = "Decision" if collected else "Turn"
            self.logger.info(f"{label} Duration: {turn_duration:.2f}s")

    def on_phase_resolved(self, event: Event) -> None:
        """Report the shared transition exactly once, without a single actor."""
        if not self.logger:
            return
        data = event.data
        self.logger.info(f"Phase {data['phase_index'] + 1} resolved jointly")
        self.logger.info(f"Participants: {', '.join(data['participants'])}")
        if self.show_state_changes:
            changes = self._compute_state_delta(data["state_before"], data["state_after"])
            self.logger.info(f"Joint state change: {changes}")

    def on_player_conclusion(self, event: Event) -> None:
        """Display player conclusion/reflection."""
        if not self.logger:
            return

        data = event.data
        player = data.get("player", "Unknown")
        reflection = data.get("reflection_text")

        if reflection:
            self.logger.info(f"💭 {player} reflection: {reflection}")

    def on_match_end(self, result: MatchResult, context: Optional[EventContext] = None) -> None:
        """Display match completion summary. Per HC3: read-only access to result."""
        if not self.logger:
            return

        # Prefer the canonical recorded duration when present. Fall back to
        # observed wall-clock time for legacy or partial results.
        duration = result.metadata.get("duration_seconds", result.metadata.get("duration"))
        if duration is None:
            duration = time.time() - self.match_start_time if self.match_start_time > 0 else 0

        # Extract match metadata
        outcome = result.metadata.get("outcome")
        winner = outcome_label(result.winner, result.metadata)
        turns = result.metadata.get("turns", "?")

        # Log match end
        self.logger.info(f"Match {self.match_id} {outcome or 'complete'}")
        label = "Team outcomes" if has_team_result_scope(result) else "Winner"
        self.logger.info(f"{label}: {winner}")
        if "resolved_phase_count" in result.metadata:
            self.logger.info(f"Decision slots: {result.metadata.get('decision_count', '?')}")
            self.logger.info(f"Observed phases: {turns}")
            self.logger.info(f"Resolved phases: {result.metadata['resolved_phase_count']}")
        else:
            self.logger.info(f"Turns: {turns}")
        self.logger.info(f"Duration: {float(duration):.2f}s")

    def _compute_state_delta(self, before: Dict[str, Any], after: Dict[str, Any]) -> str:
        """
        Compute human-readable state delta.

        Returns a string like: "health.Alice:100->80, potions.Bob:3->2"
        """
        changes = []

        # Find changed keys
        all_keys = set(before.keys()) | set(after.keys())

        for key in sorted(all_keys):
            before_val = before.get(key)
            after_val = after.get(key)

            if before_val != after_val:
                # Handle nested dicts (common in game states)
                if isinstance(before_val, dict) and isinstance(after_val, dict):
                    for subkey in sorted(set(before_val.keys()) | set(after_val.keys())):
                        before_sub = before_val.get(subkey)
                        after_sub = after_val.get(subkey)
                        if before_sub != after_sub:
                            changes.append(f"{key}.{subkey}:{before_sub}->{after_sub}")
                else:
                    changes.append(f"{key}:{before_val}->{after_val}")

        return ", ".join(changes) if changes else "(no changes)"
