"""Opt-in TARGET field shared by the built-in explicit-action Controllers."""

import json
import re
from typing import Callable

from ..core.types import ParseResult

ACTION_LINE = re.compile(r"^[ \t]*ACTION:[ \t]*([^\r\n]*)", re.IGNORECASE | re.MULTILINE)
TARGET_LINE = re.compile(r"^[ \t]*TARGET:[ \t]*([^\r\n]*)", re.IGNORECASE | re.MULTILINE)


def targeted_actions_for(game, allowed_actions: set[str]) -> set[str]:
    """Snapshot the Game's declaration, including older games with only allowed_actions."""
    targeted = {action.upper() for action in getattr(game, "targeted_actions", ())}
    if not targeted <= allowed_actions:
        raise ValueError("targeted_actions must be a subset of allowed_actions")
    return targeted


def target_instructions(
    allowed_actions: set[str], targeted_actions: set[str], *, reasoning: bool
) -> str:
    fields = "REASONING: <your stated rationale>\n" if reasoning else ""
    return (
        f"Allowed actions: {', '.join(sorted(allowed_actions))}\n\n"
        f"Respond only with these fields in order:\n{fields}ACTION: <action>\n"
        f"For {', '.join(sorted(targeted_actions))}, add this line immediately after ACTION:\n"
        "TARGET: <exact target identity>\n"
        "Copy the identity exactly, including capitalization. You can use a JSON string "
        "literal to preserve surrounding whitespace, line breaks, or a leading double quote. "
        "Omit TARGET for every other action."
    )


def parse_with_target(
    response: str, targeted_actions: set[str], parse_action: Callable[[str], ParseResult]
) -> ParseResult:
    """Resolve the two declarations, leaving target eligibility to the Game."""
    raw = response.strip()
    targets = list(TARGET_LINE.finditer(raw))
    # Parse the original Controller's action and rationale independently of the target.
    result = parse_action(TARGET_LINE.sub("", raw))
    result.raw_response = raw
    if not result.success:
        return result

    actions = list(ACTION_LINE.finditer(raw))
    error = None
    if len(actions) != 1 or actions[0].group(1).strip().upper() != result.action:
        result.metadata["declared_action"] = None
        error = "Expected exactly one ACTION: declaration with a single allowed action"
    elif result.action not in targeted_actions:
        if targets:
            error = f"Unexpected TARGET: for {result.action}"
    elif len(targets) != 1:
        error = f"Expected exactly one TARGET: declaration for {result.action}"
    else:
        value = targets[0].group(1).strip()
        try:
            target = json.loads(value) if value.startswith('"') else value
        except ValueError:
            error = "TARGET: contains an invalid JSON string literal"
        else:
            if not target.strip():
                error = "TARGET: requires a nonempty identity"
            else:
                result.metadata["target"] = target
                # Extra text or different field order can resolve the decision while
                # failing the full response-format contract.
                result.metadata["contract_satisfied"] = (
                    result.metadata["contract_satisfied"]
                    and raw[actions[0].end() : targets[0].start()] in {"\n", "\r\n"}
                    and targets[0].end() == len(raw)
                )

    if error:
        result.success = False
        result.action = None
        result.error = error
        result.metadata.pop("validated", None)
        result.metadata.update(resolution_method="unresolved", contract_satisfied=False)
    return result
