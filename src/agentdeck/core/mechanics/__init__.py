"""
Game mechanics module for AgentDeck.

Contains sequential and logical simultaneous mechanics and their reusable helpers.

Modules:
    turn_based: TurnBasedGame base class + TurnLoop helper + TurnResult dataclass

See:
    - SPEC-GAME-MECHANIC-TURN-BASED.md: Turn-based mechanic contract
    - SPEC-MATCH-RUNTIME.md: Infrastructure context contract
"""

from .turn_based import TurnBasedGame, TurnLoop, TurnResult
from .simultaneous import SimultaneousGame, SimultaneousLoop

__all__ = [
    "TurnBasedGame",
    "TurnLoop",
    "TurnResult",
    "SimultaneousGame",
    "SimultaneousLoop",
]

from .choice_game import ChoiceGame

__all__.append("ChoiceGame")
