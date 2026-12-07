"""Finite-choice turn-based authoring without duplicate protocol declarations."""

from abc import abstractmethod

from .turn_based import TurnBasedGame
from ..interaction import PROTOCOL


class ChoiceGame(TurnBasedGame):
    interaction_protocol = PROTOCOL

    @property
    def allowed_actions(self):
        # Legacy vocabulary is intentionally not an authority for this path.
        return []

    @property
    def default_handshake_template(self):
        return "Your participant name is {player_name}.\n\n{game_instructions}\n\n{player_instructions}"

    @abstractmethod
    def get_choices(self, player_view, player):
        """Return Choice declarations for the already filtered view, without effects."""
