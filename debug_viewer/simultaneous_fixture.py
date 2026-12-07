"""Synthetic canonical simultaneous Records for offline Debug acceptance.

These fixtures exercise the inspection boundary; they are not execution results.
The runnable public example separately exercises an actual Game.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

from agentdeck.debug_viewer import export_debug


def record_fixture(*, unresolved=False):
    players = ["Alice", "Bob", "Carol"]
    events = []
    initial = {"round": 0, "choices": {}}
    state = initial
    for phase in range(1 if unresolved else 2):
        ids = []
        for slot, player in enumerate(players[:1] if unresolved else players):
            decision_id = f"synthetic/{phase}/{slot}"
            ids.append(decision_id)
            text = f"ACTION: {'A' if slot % 2 == 0 else 'B'}"
            events.append(
                {
                    "type": "gameplay",
                    "timestamp": 1000 + len(events),
                    "context": {"phase_index": phase},
                    "data": {
                        "mechanic": "simultaneous",
                        "step_kind": "decision",
                        "decision_id": decision_id,
                        "decision_status": "accepted",
                        "phase_index": phase,
                        "player": player,
                        "state_before": copy.deepcopy(state),
                        "state_after": copy.deepcopy(state),
                        "turn_context": {
                            "turn_number": phase + 1,
                            "phase_index": phase,
                            "player": player,
                            "duration": 0.01,
                            "decision_id": decision_id,
                        },
                        "action": {
                            "value": "A" if slot % 2 == 0 else "B",
                            "reasoning": None,
                            "metadata": {},
                        },
                        "interaction": {
                            "prompt_text": f"Choose A or B, {player}; phase {phase}.",
                            "prompt_blocks": [
                                {"key": "game_view", "content": f"View for {player}, phase {phase}"}
                            ],
                            "response_text": text,
                            "usage_info": None,
                            "renderer_output": None,
                            "controller_format": "ACTION: <action>",
                            "controller_metadata": {},
                            "provider_call": None,
                            "retries": None,
                            "retry_durations": None,
                            "attempt_durations": None,
                        },
                    },
                }
            )
        if unresolved:
            events.append(
                {
                    "type": "player_action_parse_failed",
                    "timestamp": 1000 + len(events),
                    "context": {},  # Phase attribution can live in canonical data only.
                    "data": {
                        "player": "Bob",
                        "phase_index": phase,
                        "decision_id": "synthetic/0/1",
                        "response_text": "unclear",
                        "policy_outcome": "abort",
                        "parse_result": {"success": False, "raw_response": "unclear"},
                    },
                }
            )
            break
        after = {
            "round": phase + 1,
            "choices": {p: "A" if i % 2 == 0 else "B" for i, p in enumerate(players)},
        }
        events.append(
            {
                "type": "phase_resolved",
                "timestamp": 1000 + len(events),
                "context": {"phase_index": phase},
                "data": {
                    "mechanic": "simultaneous",
                    "phase_index": phase,
                    "participants": players,
                    "decision_ids": ids,
                    "skipped_players": [],
                    "state_before": copy.deepcopy(state),
                    "state_after": copy.deepcopy(after),
                    "rng_label": f"simultaneous/phase/{phase}/resolve",
                },
            }
        )
        state = after
    return {
        "schema_type": "match",
        "schema_version": "2.0",
        "match_id": "synthetic-simultaneous-" + ("unresolved" if unresolved else "resolved"),
        "game": "SyntheticSimultaneousInspection",
        "players": players,
        "seed": 7,
        "started_at": 1000,
        "ended_at": 1010,
        "duration_seconds": 10,
        "winner": None,
        "final_state": state,
        "events": events,
        "metadata": {
            "synthetic_fixture": True,
            "match": {
                "outcome": "aborted" if unresolved else "completed",
                "decision_count": 1 if unresolved else 6,
                "turns": 1 if unresolved else 2,
                "resolved_phase_count": 0 if unresolved else 2,
            },
            "player_configs": {
                p: {"type": "MockPlayer", "module": "agentdeck.players.mock"} for p in players
            },
        },
    }


def build(output: Path):
    output.mkdir(parents=True, exist_ok=True)
    receipt = {}
    for name, unresolved in (("resolved", False), ("unresolved", True)):
        source = output / f"{name}.json"
        source.write_text(
            json.dumps(record_fixture(unresolved=unresolved), ensure_ascii=False), encoding="utf-8"
        )
        receipt[name] = export_debug([source], output / f"{name}.html")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(build(parser.parse_args().output), indent=2))
