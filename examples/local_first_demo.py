"""Create a new Python Game and an offline Study in a visible user workspace.

Run with the portable launcher: agentdeck python local_first_demo.py --workspace PATH
The generated code is ordinary editable Python. No API keys or network are used.
"""

import argparse
import json
from pathlib import Path

import yaml

from agentdeck import (
    ReplayEngine,
    analyze_study,
    execute_prepared_study,
    load_evidence,
    load_finding,
    prepare_study,
    select_study,
    write_finding_report,
)

GAME_SOURCE = '''"""New local negotiation Game; only deterministic mock Players in this demo."""
from agentdeck import GameStatus, TurnBasedGame


class LocalNegotiationGame(TurnBasedGame):
    @property
    def default_handshake_template(self):
        return "{game_instructions}\\n{controller_format}\\n{handshake_controller_format}"

    @property
    def instructions(self):
        return ("Negotiate a division of ten tokens. First offer 4 or 6 tokens to "
                "your counterpart. They accept or reject. Rejection ends without a deal.")

    @property
    def allowed_actions(self):
        return ["OFFER_4", "OFFER_6", "ACCEPT", "REJECT"]

    def setup(self, players, seed):
        if len(players) != 2:
            raise ValueError("LocalNegotiationGame requires exactly two Players")
        return {"players": list(players), "offer": None, "done": False,
                "accepted": False, "allocation": {}, "seed": seed}

    def get_view(self, game_state, player):
        return {"player": player, "offer": game_state["offer"],
                "legal_actions": (["OFFER_4", "OFFER_6"] if game_state["offer"] is None
                                  else ["ACCEPT", "REJECT"])}

    def update(self, game_state, player, action, *, rng):
        state = dict(game_state)
        if state["offer"] is None:
            if action.action not in ("OFFER_4", "OFFER_6"):
                raise ValueError("First action must be OFFER_4 or OFFER_6")
            state.update(offer=int(action.action[-1]), proposer=player)
        else:
            if player == state["proposer"] or action.action not in ("ACCEPT", "REJECT"):
                raise ValueError("The counterpart must ACCEPT or REJECT")
            state.update(done=True, accepted=action.action == "ACCEPT")
            if state["accepted"]:
                state["allocation"] = {state["proposer"]: 10-state["offer"], player: state["offer"]}
        return state

    def status(self, game_state):
        return GameStatus(is_over=game_state["done"], winner=None)

    def validate_state(self, game_state):
        if game_state["offer"] not in (None, 4, 6):
            raise ValueError("Offer outside the legal token allocation")
        if game_state["accepted"] and sum(game_state["allocation"].values()) != 10:
            raise ValueError("Accepted allocation must conserve ten tokens")
'''

ASSEMBLY_SOURCE = """from agentdeck import (AgentDeckConfig, Assembly, AssemblyRun, ConclusionPolicy,
                       MockPlayer, PlayerFactory)
from negotiation_game import LocalNegotiationGame


def create_assembly():
    return Assembly(runs=(AssemblyRun(
        name="negotiation", game=LocalNegotiationGame(), seed=42, matches=MATCH_COUNT,
        players=(PlayerFactory(MockPlayer, {"name": "Proposer", "actions": ["OFFER_4"]}),
                 PlayerFactory(MockPlayer, {"name": "Responder", "actions": ["ACCEPT"]})),
        session=AgentDeckConfig(concurrency=1, max_turns=4, pairing_policy="none",
            first_player_policy="fixed", fixed_first_player_index=0,
            conclusion=ConclusionPolicy(enabled=False), monitors=[],
            provider_call_custody="durable"),
    ),))
"""

MEASURE_SOURCE = """def agreement_rate(measure_input):
    records = measure_input.records
    agreed = sum(bool(record.payload["final_state"]["accepted"]) for record in records)
    return [{"metric": "agreement-rate", "dimensions": {}, "status": "available",
             "value": agreed / len(records), "unit": "proportion",
             "support": {"count": len(records), "unit": "records"},
             "sources": [{"record_sha256": record.record_sha256,
                          "pointer": "/final_state/accepted"} for record in records]}]
"""


def create_study(workspace: Path, matches: int = 3) -> Path:
    """Write new code and intent without importing or executing the generated code."""
    if matches < 1:
        raise ValueError("matches must be positive")
    workspace.mkdir(parents=True, exist_ok=False)
    study = workspace / "study"
    study.mkdir()
    (study / "negotiation_game.py").write_text(GAME_SOURCE, encoding="utf-8")
    (study / "assembly.py").write_text(
        ASSEMBLY_SOURCE.replace("MATCH_COUNT", str(matches)), encoding="utf-8"
    )
    (study / "measures.py").write_text(MEASURE_SOURCE, encoding="utf-8")
    (study / "study.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "study": {
                    "id": "local-negotiation",
                    "title": "Offline local negotiation demonstration",
                    "question": "Did the declared deterministic policies reach agreement?",
                    "intent": "exploratory",
                },
                "execution_groups": [
                    {
                        "id": "mock",
                        "phase": "demo",
                        "entrypoint": "assembly.py",
                        "artifacts": ["negotiation_game.py"],
                    }
                ],
                "phases": [{"id": "demo", "kind": "pilot"}],
                "conditions": [{"id": "fixed", "description": "Offer four, then accept."}],
                "cells": [
                    {
                        "id": "mock",
                        "execution_group": "mock",
                        "assembly_run": "negotiation",
                        "assignments": [{"condition": "fixed", "target": {"scope": "run"}}],
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (study / "measures.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "measures": [
                    {
                        "id": "agreement-rate",
                        "implementation": {
                            "entrypoint": "measures.py:agreement_rate",
                            "artifacts": [],
                        },
                        "parameters": {},
                        "material_distributions": [],
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return study


def run_demo(workspace: Path, matches: int = 3) -> dict:
    """Execute mocks, replay a recorded decision and author a narrowly scoped Finding."""
    study = create_study(workspace, matches)
    prepared = prepare_study(study)
    execution = execute_prepared_study(
        study, prepared, select_study(prepared, all_groups=True), output_root=workspace / "runs"
    )
    analysis = analyze_study(
        study,
        cell_ids=["mock"],
        measure_ids=["agreement-rate"],
        study_executions=[execution],
        output_root=workspace / "analysis",
    )
    evidence_path = analysis.analysis_root / "evidence" / "agreement-rate.json"
    evidence = load_evidence(evidence_path)
    evidence_data = evidence.as_dict()
    result = evidence_data["results"][0]
    claim = (
        f"The deterministic mock policies reached agreement in {matches} of {matches} "
        "recorded Matches. This is an execution demonstration, not an LLM behavior result."
    )
    (study / "findings.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "findings": [
                    {
                        "id": "mock-agreement",
                        "claim": claim,
                        "author": {
                            "name": "AgentDeck offline demonstration",
                            "kind": "ai_assisted",
                        },
                        "citations": [
                            {
                                "relation": "supports",
                                "evidence": f"sha256:{evidence_data['evidence_sha256']}",
                                "result": f"sha256:{result['result_sha256']}",
                            }
                        ],
                        "limitations": [
                            "Mock policies were programmed to agree.",
                            "No paid provider or model was called.",
                            "No statistical generalization is supported.",
                        ],
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    write_finding_report(
        load_finding(study, "mock-agreement"), evidence=[evidence], output=workspace / "report"
    )
    record_paths = sorted((workspace / "runs").rglob("match_*.json"))
    record = json.loads(record_paths[0].read_text(encoding="utf-8"))
    observed = []

    class ReplayCapture:
        def on_gameplay(self, event):
            observed.append(event.data)

    ReplayEngine(record).replay(spectators=[ReplayCapture()], speed=0.0)
    summary = {
        "plan_sha256": prepared.plan_sha256,
        "complete": execution.complete,
        "record_count": len(record_paths),
        "records": [str(path) for path in record_paths],
        "evidence": str(evidence_path),
        "evidence_sha256": evidence_data["evidence_sha256"],
        "agreement_rate": result["value"],
        "replayed_decisions": len(observed),
        "finding_report": str(workspace / "report"),
        "claim": claim,
        "provider_calls": 0,
        "inference_cost_usd": 0,
    }
    (workspace / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--matches", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(run_demo(args.workspace.resolve(), args.matches), indent=2))


if __name__ == "__main__":
    main()
