"""Offline Debug generality cases; generated mocks and labeled synthetic Records.

Use --reuse-inputs with an assessment inputs.json to preserve already executed
mock Records. Without it, create four small runs through the public engine API.
No historical experiment or provider response is embedded in this module.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import socket
from pathlib import Path

from agentdeck import AgentDeck, AgentDeckConfig, MockPlayer, Recorder
from agentdeck.controllers import ActionOnlyController
from agentdeck.core.mechanics.turn_based import TurnBasedGame
from agentdeck.core.prompt_builder import PromptBuilder
from agentdeck.core.types import GameStatus, ParseFailurePolicy
from agentdeck.debug_viewer import export_debug
from agentdeck.players.human import HumanPlayer


class GeneralityFixture(TurnBasedGame):
    name = "DebugGeneralityFixture"
    instructions = "Each Player chooses WAIT once. Everyone contributes; no winner."
    allowed_actions = ["WAIT"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def on_action_parse_failure(self, player_name, error, turn_context):
        return ParseFailurePolicy.ABORT_MATCH

    def setup(self, players, seed):
        return {"contributions": {p: 0 for p in players}, "complete": False}

    def update(self, state, player, action, *, rng):
        state["contributions"][player] += 1
        state["complete"] = all(state["contributions"].values())
        return state

    def status(self, state):
        return GameStatus(is_over=state["complete"], winner=None)

    def get_view(self, state, player):
        return {"own_count": state["contributions"][player], "action": "WAIT"}


def generate_runs(output: Path) -> dict[str, Path]:
    custom = MockPlayer(name="Solo", actions=["WAIT"])
    custom.prompt_builder = PromptBuilder.from_function(
        lambda context: "Visible information:\n"
        + context.render_result.text
        + "\nRespond ACTION: WAIT."
    )
    answers = iter(["OK", "ACTION: WAIT", "My contribution is complete."])
    cases = {
        "eight_mock": [MockPlayer(name=f"P{i}", actions=["WAIT"]) for i in range(1, 9)],
        "long_names": [
            MockPlayer(name=n, actions=["WAIT"])
            for n in [
                "NegotiatorForTheEuropeanDistributionAndSettlementDepartment",
                "NegotiatorForTheInternationalSupplyAndProcurementDepartment",
            ]
        ],
        "human_mock": [
            HumanPlayer(
                name="Pessoa",
                controller=ActionOnlyController(),
                response_reader=lambda _: next(answers, "ACTION: WAIT"),
            ),
            MockPlayer(name="Bot", actions=["WAIT"]),
        ],
        "custom_prompt": [custom],
    }
    paths = {}
    for case, players in cases.items():
        with AgentDeck(
            game=GeneralityFixture(),
            recorder=Recorder(),
            session=AgentDeckConfig(seed=29, run_dir=str(output / "runs" / case)),
        ) as deck:
            deck.play(players=players, matches=1)
            records = list(Path(deck.session.record_directory).glob("match_*.json"))
        assert len(records) == 1
        paths[case] = records[0]
    return paths


def build(output: Path, reuse: Path | None = None) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    if reuse:
        entries = json.loads(reuse.read_text())["new_executions"]
        paths = {entry["case"]: Path(entry["record"]) for entry in entries}
    else:
        paths = generate_runs(output)
    receipt = {"cases": {}, "external_provider_calls": 0}
    for case in ("eight_mock", "long_names", "human_mock", "custom_prompt"):
        source = paths[case]
        before = source.read_bytes()
        exported = export_debug([source], output / f"{case}.html")
        assert source.read_bytes() == before
        receipt["cases"][case] = {
            "source": str(source.resolve()),
            "sha256": hashlib.sha256(before).hexdigest(),
            "kind": "offline execution; human input simulated",
            "export": exported,
        }
    # Test the optional actor/turn contract without pretending this was executed.
    record = json.loads(paths["human_mock"].read_text())
    event = copy.deepcopy(next(e for e in record["events"] if e["type"] == "gameplay"))
    record["match_id"] = "synthetic-generality-simultaneous"
    record["game"] = "SyntheticSimultaneousInspection"
    record["events"] = [event]
    record["winner"] = None
    record["metadata"] = {
        "synthetic_fixture": True,
        "player_configs": {
            p: {"type": "MockPlayer", "module": "agentdeck.players.mock"} for p in record["players"]
        },
    }
    data = event["data"]
    data.pop("player", None)
    data.update(
        match_id=record["match_id"],
        mechanic="simultaneous",
        phase_index=0,
        turn_context={},
        state_before={"phase": "collecting"},
        state_after={"phase": "settled", "allocations": {p: 1 for p in record["players"]}},
        action={"value": {"joint": "SETTLE"}, "reasoning": None, "metadata": {}},
    )
    data["interaction"] = {
        key: None
        for key in (
            "prompt_text",
            "response_text",
            "usage_info",
            "renderer_output",
            "controller_format",
            "controller_metadata",
            "provider_call",
            "retries",
            "retry_durations",
            "attempt_durations",
        )
    }
    data["interaction"]["prompt_blocks"] = []
    record["final_state"] = copy.deepcopy(data["state_after"])
    record.pop("api_usage_summary", None)
    source = output / "synthetic-simultaneous.json"
    source.write_text(json.dumps(record, ensure_ascii=False))
    receipt["cases"]["simultaneous"] = {
        "source": str(source.resolve()),
        "kind": "synthetic canonical Record; not an executed Game",
        "export": export_debug([source], output / "simultaneous.html"),
    }
    (output / "generality-inputs.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--reuse-inputs", type=Path)
    args = parser.parse_args()

    def no_network(*args, **kwargs):
        raise AssertionError("Debug fixtures must not use network")

    socket.create_connection = no_network
    socket.socket.connect = no_network
    print(json.dumps(build(args.output, args.reuse_inputs)))
