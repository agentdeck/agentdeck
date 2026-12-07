"""A Game opts into player-declared identities without changing ordinary action formats."""

import json
from types import SimpleNamespace

import pytest

from agentdeck import ActionOnlyController, FixedDamageGame, ReasoningController
from agentdeck.core.types import ActionParseError


class TargetedGame(FixedDamageGame):
    @property
    def targeted_actions(self):
        return ["ATTACK"]


@pytest.fixture(params=[ActionOnlyController, ReasoningController])
def controller(request):
    result = request.param()
    result.bind_game(TargetedGame())
    return result


def reply(controller, fields):
    if isinstance(controller, ReasoningController):
        return "REASONING: Compare the last ACTION: first.\nNow decide.\n" + fields
    return fields


@pytest.mark.parametrize(
    ("identity", "quoted"),
    [
        ("GPT-5.4-nano RC", False),
        ("ハイク – Equipe  Δ:2", False),
        ('  "Line 1"\nTARGET: line 2\t ', True),
        ('"starts with quotes"', True),
    ],
)
def test_exact_target_survives_parsing_and_conversion(controller, identity, quoted):
    value = json.dumps(identity) if quoted else identity
    raw = reply(controller, f"action: atTack\r\nTaRgEt: {value}")
    result = controller.parse(raw)
    action = result.to_action_result()
    assert result.raw_response == action.raw_response == raw
    assert action.action == "ATTACK"
    assert action.metadata["target"] == identity
    assert action.metadata["contract_satisfied"] is True
    assert action.metadata["declared_action"] == "ATTACK"
    if isinstance(controller, ReasoningController):
        assert action.reasoning == "Compare the last ACTION: first.\nNow decide."
    else:
        assert action.reasoning is None


@pytest.mark.parametrize(
    "fields",
    [
        "ACTION: ATTACK",
        "ACTION: ATTACK\nTARGET: ",
        'ACTION: ATTACK\nTARGET: "  "',
        'ACTION: ATTACK\nTARGET: "Not closed',
        'ACTION: ATTACK\nTARGET: "A" plus B',
        "ACTION: ATTACK\nTARGET: A\nTARGET: B",
        "ACTION: ATTACK\nTARGET: A\nTARGET: A",
        "ACTION: ATTACK\nACTION: POTION\nTARGET: A",
        "ACTION: ATTACK or POTION\nTARGET: A",
        "ACTION: ATTACK/POTION\nTARGET: A",
        "ACTION: \nATTACK\nTARGET: A",
        "ACTION: POTION\nTARGET: A",
        "Attack player A next.\nTARGET: A",
    ],
)
def test_ambiguous_or_inapplicable_declarations_do_not_resolve(controller, fields):
    raw = reply(controller, fields)
    result = controller.parse(raw)
    assert result.raw_response == raw.strip()
    assert not result.success and result.action is None
    assert result.metadata["contract_satisfied"] is False
    assert result.metadata["resolution_method"] == "unresolved"
    with pytest.raises(ActionParseError):
        result.to_action_result()


@pytest.mark.parametrize(
    "fields",
    [
        "ACTION: ATTACK\nTARGET: B\nExtra narration",
        "TARGET: B\nACTION: ATTACK",
        "ACTION: ATTACK\nSome commentary\nTARGET: B",
    ],
)
def test_single_explicit_choice_remains_distinct_from_format_compliance(controller, fields):
    result = controller.parse(reply(controller, fields))
    assert result.success and result.action == "ATTACK"
    assert result.metadata["target"] == "B"
    assert result.metadata["contract_satisfied"] is False


def test_binding_advertises_and_removes_conditional_target_without_changing_legacy_parse(
    controller,
):
    assert "For ATTACK" in controller.get_format_instructions()
    assert "TARGET:" in controller.get_format_instructions()
    ordinary = reply(controller, "ACTION: POTION")
    result = controller.parse(ordinary)
    assert result.success and "target" not in result.metadata
    assert result.metadata["contract_satisfied"] is True

    legacy_game = FixedDamageGame()
    old_controller = type(controller)()
    old_controller.bind_game(legacy_game)
    controller.bind_game(legacy_game)
    assert controller.get_format_instructions() == old_controller.get_format_instructions()
    assert "TARGET:" not in controller.get_format_instructions()
    raw = reply(controller, "ACTION: ATTACK\nTARGET: B")
    assert controller.parse(raw) == old_controller.parse(raw)
    assert "target" not in controller.parse(raw).metadata


def test_game_advertises_only_opted_in_targeted_actions():
    assert "targeted_actions" not in FixedDamageGame().describe()
    assert TargetedGame().describe()["targeted_actions"] == ["ATTACK"]


def test_binding_rejects_targeted_verb_outside_allowed_actions(controller):
    with pytest.raises(ValueError, match="subset"):
        controller.bind_game(SimpleNamespace(allowed_actions=["WAIT"], targeted_actions=["GIVE"]))


@pytest.mark.parametrize("rationale", ["REASONING: ", "REASONING: first\nREASONING: second"])
def test_action_can_resolve_even_when_rationale_field_is_incomplete(rationale):
    controller = ReasoningController()
    controller.bind_game(TargetedGame())
    result = controller.parse(rationale + "\nACTION: ATTACK\nTARGET: B")
    assert result.success
    assert result.metadata["target"] == "B"
    assert result.metadata["contract_satisfied"] is False
