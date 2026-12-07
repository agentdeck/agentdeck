"""Run a public-API simultaneous Game and export exact offline evidence.

No provider credentials or network calls are used. This is an example-only
Game: each Player sees its own target and previous rounds, then all choices
are revealed by one joint resolution.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from agentdeck import AgentDeck, AgentDeckConfig, GameStatus, MockPlayer, SimultaneousGame
from agentdeck.debug_viewer import export_debug


class SharedChoiceGame(SimultaneousGame):
    instructions = "Choose A or B privately. All choices are revealed together after collection."
    allowed_actions = ["A", "B"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def __init__(self, rounds: int = 2):
        super().__init__()
        if rounds < 1:
            raise ValueError("rounds must be positive")
        self.rounds = rounds

    def setup(self, players, seed):
        return {
            "round": 0,
            "previous_choices": {},
            "private_targets": {p: "A" if i % 2 == 0 else "B" for i, p in enumerate(players)},
        }

    def get_view(self, state, player):
        return {
            "round": state["round"],
            "your_target": state["private_targets"][player],
            "previous_choices": state["previous_choices"],
        }

    def resolve_actions(self, state, actions, *, rng):
        state["previous_choices"] = {
            p: action.action if action is not None else None for p, action in actions.items()
        }
        state["round"] += 1
        return state

    def status(self, state):
        return GameStatus(is_over=state["round"] >= self.rounds)


def run(output: Path, *, players: int = 3, rounds: int = 2):
    if players < 1:
        raise ValueError("players must be positive")
    config = AgentDeckConfig(run_dir=str(output / "runs"), max_turns=rounds)
    roster = [
        MockPlayer(f"Player {i + 1}", actions=["A" if i % 2 == 0 else "B"]) for i in range(players)
    ]
    with AgentDeck(game=SharedChoiceGame(rounds), session=config) as deck:
        result = deck.play(players=roster, matches=1, seed=7)[0]
        record_dir = Path(deck.session.record_directory)
    # This session ran exactly one match; the directory is scoped to that session.
    record = next(record_dir.glob("match_*.json"))
    html = output / "debug.html"
    export_debug([record], html)
    summary = {
        "record": str(record.resolve()),
        "debug": str(html.resolve()),
        "decision_count": result.metadata["decision_count"],
        "turns": result.metadata["turns"],
        "resolved_phase_count": result.metadata["resolved_phase_count"],
        "outcome": result.metadata["outcome"],
        "winner": result.winner,
    }
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("agentdeck_runs/simultaneous_choices"))
    parser.add_argument("--players", type=int, default=3)
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args()
    run(args.output, players=args.players, rounds=args.rounds)
