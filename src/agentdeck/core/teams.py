"""Immutable Game-owned team descriptions (SPEC-TEAMS)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class Team:
    """A fixed affiliation between named Players, without an execution lifecycle.

    ``id`` identifies the team within a Match. ``name`` is an optional display
    label; changing it does not change identity. Member names refer to the
    independent Players supplied to the Console.
    """

    id: str
    members: Tuple[str, ...]
    name: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("Team id must be a nonempty string")
        if self.name is not None and (not isinstance(self.name, str) or not self.name.strip()):
            raise ValueError("Team name must be a nonempty string when supplied")
        if not isinstance(self.members, (tuple, list)):
            raise ValueError("Team members must be a sequence of Player names")
        members = tuple(self.members)
        if not members or any(
            not isinstance(member, str) or not member.strip() for member in members
        ):
            raise ValueError("Team members must contain nonempty Player names")
        if len(members) != len(set(members)):
            raise ValueError("Team member names must be unique")
        object.__setattr__(self, "members", members)

    def as_dict(self) -> Dict[str, Any]:
        """Return a fresh JSON description, with ID as the default display label."""
        return {"id": self.id, "name": self.name or self.id, "members": list(self.members)}
