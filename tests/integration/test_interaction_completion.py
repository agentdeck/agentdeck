"""Independent native phases, declared rationale and custom mechanics together."""

import json

import pytest

from agentdeck import ActionOnlyController, ReasoningController, Choice, ParseResult
from agentdeck import prepare_assembly, preflight_assembly
from test_composition_preflight import entry, SOURCE


@pytest.mark.parametrize("native", [ActionOnlyController, ReasoningController])
def test_only_the_overridden_phase_loses_coverage(native):
    class CustomTurn(native):
        def parse(self, response):
            return ParseResult(success=True, action=response, raw_response=response)

    class CustomAck(native):
        def validate_handshake(self, response, *, context=None):
            return super().validate_handshake(response, context=context)

    assert CustomTurn().resolve_response_contract("handshake") is not None
    assert CustomTurn().resolve_response_contract("turn", choices=(Choice("A"),)) is None
    assert CustomAck().resolve_response_contract("handshake") is None
    assert CustomAck().resolve_response_contract("turn", choices=(Choice("A"),)) is not None


@pytest.mark.parametrize("controller", ["ActionOnlyController", "ReasoningController"])
def test_native_response_treatment_preserves_game_and_late_history(entry, tmp_path, controller):
    source = SOURCE.replace("ActionOnlyController", controller)
    entry.write_text(source)
    report = preflight_assembly(
        entry,
        prepare_assembly(entry),
        output_root=tmp_path / "probe",
        scenarios=[{"name": "late", "turns": 3}],
    )
    assert report["status"] == "passed"
    assert entry.read_text() == source
    row = report["scenarios"][1]
    assert [c["status"] for c in row["phase_coverage"]] == ["passed", "passed"]
    assert [len(i["sdk_request"]["arguments"]["input"]) for i in row["interactions"]] == [
        1,
        3,
        5,
        7,
    ]
    turns = [i for i in row["interactions"] if i["interaction"]["phase"] == "turn"]
    if controller == "ReasoningController":
        assert all("REASONING:" in i["prompt"] and "REASONING:" in i["response"] for i in turns)
        records = [json.loads((tmp_path / "probe" / r["path"]).read_text()) for r in row["records"]]
        actions = [
            e["data"]["action"] for r in records for e in r["events"] if e["type"] == "gameplay"
        ]
        assert len(actions) == 3 and all(
            a["reasoning"] == "Synthetic declared rationale." for a in actions
        )
        assert all(
            any(
                e["accepted"] and not e["contract_satisfied"] and not e["stated_rationale"]
                for e in i["response_examples"]
            )
            for i in turns
        )


CUSTOM_RUN = """
    def run(self, runtime, players):
        import copy, time
        from agentdeck import TurnContext
        from agentdeck.core.mechanics.turn_based import TurnResult
        state=copy.deepcopy(runtime.initial_state)
        for turn in range(min(runtime.max_turns, 3)):
            player=players[0]
            context=TurnContext(match_id=runtime.match_id, turn_number=turn+1,
                turn_index=turn, player=player.name, started_at=time.time(), duration=0,
                rng_seed=9, rng_label='test')
            view=self.get_view(state, player.name)
            action=runtime._console.get_player_action(view, player, self, turn_context=context)
            after=self.update(state, player.name, action, rng=runtime.fork_rng('turn'))
            runtime.record_turn(player=player.name, state_before=state, state_after=after,
                action=action, turn_context=context)
            state=after
        return TurnResult(state, [], truncated_by_max_turns=state['turn']<3)
"""


def custom_source(controller="ReasoningController"):
    return (
        SOURCE.replace("ChoiceGame", "Game")
        .replace("ActionOnlyController", controller)
        .replace(
            "    instructions =",
            '    mechanic = "custom_test"\n    allowed_actions = ("SPEND", "WAIT")\n    default_handshake_template = "{game_instructions}\\nFuture turns: ACTION: SPEND with REASONING: ..."\n    instructions =',
        )
        .replace("def create_assembly():", CUSTOM_RUN + "\ndef create_assembly():")
        .replace(
            "AgentDeckConfig(max_turns=",
            'AgentDeckConfig(interaction_protocol="contract-v1", max_turns=',
        )
    )


def test_custom_mechanic_native_ack_rationale_and_history(entry, tmp_path):
    entry.write_text(custom_source())
    report = preflight_assembly(
        entry,
        prepare_assembly(entry),
        output_root=tmp_path / "probe",
        scenarios=[{"name": "late", "turns": 3}],
    )
    assert report["status"] == "passed", report
    row = report["scenarios"][1]
    assert row["mechanic"] == "not_certified"
    assert [c["status"] for c in row["phase_coverage"]] == ["passed", "passed"]
    calls = row["interactions"]
    assert [len(i["sdk_request"]["arguments"]["input"]) for i in calls] == [1, 3, 5, 7]
    assert "Reply with exactly 'OK'" in calls[0]["prompt"]
    assert "REASONING:" in calls[0]["prompt"]  # legitimate description of future syntax
    assert [c["action"] for c in calls[-1]["interaction"]["contract"]["choices"]] == ["WAIT"]


def test_native_ack_remains_checked_when_custom_turn_is_unsupported(entry, tmp_path):
    source = (
        custom_source("ActionOnlyController")
        .replace(
            "def create_assembly():",
            """
class Custom(ActionOnlyController):
    def parse(self, response):
        return super().parse(response)
def create_assembly():""",
        )
        .replace('"controller":ActionOnlyController()', '"controller":Custom()')
    )
    entry.write_text(source)
    report = preflight_assembly(
        entry,
        prepare_assembly(entry),
        output_root=tmp_path / "probe",
        scenarios=[{"name": "directed", "responses": {"A": ["ACTION: WAIT"]}}],
    )
    assert report["status"] == "partial", report
    for row in report["scenarios"]:
        assert row["phase_coverage"][0]["status"] == "passed"
        assert row["phase_coverage"][1]["status"] == "not_supported"
        assert len(row["interactions"]) == 1


from test_interaction_contracts import offline, ResourceGame, config
from agentdeck import AgentDeck, GPTPlayer, ClaudePlayer, GeminiPlayer


@pytest.mark.parametrize("adapter", [GPTPlayer, ClaudePlayer, GeminiPlayer])
@pytest.mark.parametrize("concurrency", [1, 2])
def test_session_optin_crosses_real_serial_and_worker_boundaries(
    tmp_path, offline, adapter, concurrency
):
    from dataclasses import replace

    class CustomGame(ResourceGame):
        interaction_protocol = None

    player = adapter(
        name="A",
        model="offline-test",
        api_key="synthetic-placeholder",
        controller=ReasoningController(),
        **({"project_id": "offline"} if adapter is GeminiPlayer else {}),
    )
    session = replace(config(tmp_path, concurrency), interaction_protocol="contract-v1")
    with AgentDeck(game=CustomGame(), session=session, spectators=[]) as deck:
        results = deck.play([player], matches=2)
    assert results.recording_health["status"] == "complete"
    assert len(offline) == 8
    assert all(
        raw["contract"]["response_treatment"] == "native_reasoning_v1"
        for _, phase, _, raw in offline
        if phase == "turn"
    )


def test_custom_mechanic_cannot_lose_the_native_ack_sdk_block(entry, tmp_path, monkeypatch):
    import copy

    original = GPTPlayer._make_api_call

    def strip(self, messages):
        messages = copy.deepcopy(messages)
        messages[-1]["content"] = "Respond ACTION: SPEND"
        return original(self, messages)

    monkeypatch.setattr(GPTPlayer, "_make_api_call", strip)
    entry.write_text(custom_source())
    report = preflight_assembly(entry, prepare_assembly(entry), output_root=tmp_path / "probe")
    assert report["status"] == "failed"
    assert report["scenarios"][0]["interactions"] == []


def test_recorded_identity_alone_cannot_certify_changed_interaction(entry, tmp_path, monkeypatch):
    from agentdeck import Recorder

    original = Recorder.load_match

    def corrupt(path):
        result = original(path)

        def walk(value):
            if isinstance(value, dict):
                if "interaction_id" in value:
                    value["view"] = {"changed": True}
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(result)
        return result

    monkeypatch.setattr(Recorder, "load_match", corrupt)
    report = preflight_assembly(entry, prepare_assembly(entry), output_root=tmp_path / "probe")
    assert report["status"] == "failed"
    assert "changed in preserved Record" in report["scenarios"][0]["error"]["message"]
