"""BattleGame with four individual Players or two fixed teams.

The default uses scripted Players. --ollama explicitly opts into local inference
against an already running daemon with llama3.2:3b and gemma:7b installed.
"""

import argparse
from pathlib import Path

from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    AgentDeckConfig,
    BattleGame,
    ConclusionPolicy,
    MockPlayer,
    OllamaPlayer,
    ReasoningController,
    Team,
)
from agentdeck.debug_viewer import export_debug

ROSTER = (
    ("Llama3.2-3B-AO", "llama3.2:3b", ActionOnlyController),
    ("Gemma-7B-AO", "gemma:7b", ActionOnlyController),
    ("Gemma-7B-RC", "gemma:7b", ReasoningController),
    ("Llama3.2-3B-RC", "llama3.2:3b", ReasoningController),
)


class ScriptedAttacker(MockPlayer):
    """Attack the first available rival in the actor's configured preference list."""

    def __init__(self, name, controller, rivals):
        super().__init__(name, controller=controller)
        self.rivals = rivals

    def get_response(self, prompt):
        response = super().get_response(prompt)
        if response == "OK":
            return response
        section = prompt.split("Living Players:\n", 1)[1].split("\n\n", 1)[0]
        living = {line.removeprefix("  - ") for line in section.splitlines()}
        target = next(name for name in self.rivals if name in living)
        return f"{response}\nTARGET: {target}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--teams", action="store_true")
    parser.add_argument("--variable-damage", action="store_true")
    parser.add_argument("--ollama", action="store_true")
    parser.add_argument("--host", default="http://127.0.0.1:11434")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    names = [row[0] if args.ollama else "Mock-" + row[0] for row in ROSTER]
    teams = (
        [Team("blue", (names[0], names[2])), Team("red", (names[1], names[3]))]
        if args.teams
        else ()
    )
    game = BattleGame(
        max_health=40,
        attack_damage=(10, 30) if args.variable_damage else 20,
        potion_heal=20,
        starting_potions=1,
        teams=teams,
    )
    players = [
        (
            OllamaPlayer(
                name,
                model=model,
                controller=controller(),
                host=args.host,
                timeout=90,
                temperature=0,
                max_tokens=256,
                max_retries=0,
                context_policy="no_history",
            )
            if args.ollama
            else ScriptedAttacker(
                name,
                controller(),
                [
                    other
                    for other in names
                    if other != name
                    and not any(name in team.members and other in team.members for team in teams)
                ],
            )
        )
        for name, (_, model, controller) in zip(names, ROSTER)
    ]
    session = AgentDeckConfig(
        run_dir=str(args.output / "runs"),
        first_player_policy="fixed",
        max_turns=32,
        conclusion=ConclusionPolicy(enabled=False),
        provider_call_custody="durable" if args.ollama else "volatile",
    )
    with AgentDeck(game=game, session=session) as deck:
        result = deck.play(players=players, matches=1, seed=42).single
        record_dir = Path(deck.session.record_directory)
    export_debug(sorted(record_dir.glob("match_*.json")), args.output / "debug.html")
    print({"winner": result.winner, "team_outcomes": result.team_outcomes})


if __name__ == "__main__":
    main()
