"""Configurable combat for independent Players or static teams (SPEC-GAME-BATTLE)."""

from __future__ import annotations

import copy
import json
from typing import Any, Dict, List, Sequence

from agentdeck.core.mechanics.turn_based import TurnBasedGame
from agentdeck.core.teams import Team
from agentdeck.core.types import ActionResult, GameStatus, ParseFailurePolicy, RandomGenerator


class BattleGame(TurnBasedGame):
    """Players act clockwise and choose whom to attack, including themselves or allies."""

    GAME_VERSION = "2.0.0"

    def __init__(
        self,
        max_health: int = 100,
        attack_damage: int | tuple[int, int] = 20,
        potion_heal: int = 30,
        starting_potions: int = 3,
        information_level: str = "full",
        *,
        teams: Sequence[Team] = (),
    ) -> None:
        super().__init__(teams=teams)
        for label, value in (("max_health", max_health), ("potion_heal", potion_heal)):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{label} must be a positive integer")
        if type(starting_potions) is not int or starting_potions < 0:
            raise ValueError("starting_potions must be a nonnegative integer")
        if type(attack_damage) is int:
            bounds = (attack_damage, attack_damage)
        elif isinstance(attack_damage, tuple) and len(attack_damage) == 2:
            bounds = attack_damage
        else:
            raise ValueError("attack_damage must be a positive integer or inclusive integer pair")
        if any(type(bound) is not int or bound <= 0 for bound in bounds) or bounds[0] > bounds[1]:
            raise ValueError("attack_damage bounds must be positive integers in ascending order")
        if information_level not in {"full", "partial"}:
            raise ValueError("information_level must be 'full' or 'partial'")
        self.max_health = max_health
        self.attack_damage = attack_damage
        self.potion_heal = potion_heal
        self.starting_potions = starting_potions
        self.information_level = information_level

    @property
    def allowed_actions(self) -> List[str]:
        return ["ATTACK", "POTION", "HELP"] if self.teams else ["ATTACK", "POTION"]

    @property
    def targeted_actions(self) -> List[str]:
        return ["ATTACK"]

    @property
    def instructions(self) -> str:
        damage = (
            f"{self.attack_damage} fixed damage"
            if isinstance(self.attack_damage, int)
            else f"uniform integer damage from {self.attack_damage[0]} to {self.attack_damage[1]} inclusive"
        )
        objective = (
            "The last team with a living member wins; every other team loses. "
            "An eliminated member still belongs to their team."
            if self.teams
            else "Players compete individually. The last living Player wins."
        )
        lines = [
            "Battle Game",
            f"Everyone starts with {self.max_health} HP and {self.starting_potions} potion(s).",
            "Living Players take turns clockwise in seat_order. At zero HP a Player is eliminated "
            "and cannot act or be healed.",
            f"ATTACK deals {damage} to the living Player you choose. Declare their exact name "
            "in TARGET. Everyone in Living Players is eligible, including yourself"
            + (" and your teammates" if self.teams else "")
            + ". HP is floored at zero.",
            f"POTION spends one of your own potions to restore up to {self.potion_heal} HP to yourself, "
            f"capped at {self.max_health} HP. With no potions, it uses your turn and restores zero HP.",
        ]
        if self.teams:
            lines.append(
                f"HELP spends one of your own potions to restore up to {self.potion_heal} HP to "
                f"help_target, the next living ally clockwise, capped at {self.max_health} HP. "
                "The Game chooses this ally. With no living ally or no potion, HELP uses your turn "
                "without healing or spending a potion. HELP never revives eliminated members."
            )
        lines.extend(
            [
                "Healing an already full-health recipient still spends a potion when one is available.",
                objective
                + " If nobody is alive, the result is a draw. A turn limit before a winner "
                "is known is inconclusive, not a draw. A malformed response aborts the Match.",
                "Seat order, living Players, teams, and each Player's last action are public. "
                "Last Attack Target shows whom each Player hit on their most recent action, "
                "or None if they have not acted or their last action was healing. "
                + (
                    "All current HP and potion counts are visible."
                    if self.information_level == "full"
                    else "Only your own current HP and potion count are visible; other Players' values are hidden."
                ),
            ]
        )
        return "\n".join(lines)

    @property
    def default_handshake_template(self) -> str:
        return (
            "{game_instructions}\n\n"
            "This only checks readiness. You will choose an action later.\n"
            "{handshake_controller_format}"
        )

    def setup(self, players: List[str], seed: int) -> Dict[str, Any]:
        if (
            len(players) < 2
            or any(not isinstance(name, str) or not name.strip() for name in players)
            or len(players) != len(set(players))
        ):
            raise ValueError("BattleGame requires at least 2 distinct nonempty Player names")
        formation = self.setup_teams(players)
        if formation:
            if len(formation) < 2:
                raise ValueError("BattleGame requires at least 2 teams")
            members = {member for team in formation for member in team["members"]}
            if members != set(players):
                raise ValueError("BattleGame teams must cover every Player exactly once")
        state: Dict[str, Any] = {
            "seat_order": list(players),
            "health": dict.fromkeys(players, self.max_health),
            "potions": dict.fromkeys(players, self.starting_potions),
            "last_action": dict.fromkeys(players),
            "last_attack_target": dict.fromkeys(players),
            "last_resolution": None,
            "turn": 1,
        }
        if formation:
            state["teams"] = formation
        return state

    @staticmethod
    def _team_by_player(state: Dict[str, Any]) -> Dict[str, str]:
        return {member: team["id"] for team in state.get("teams", []) for member in team["members"]}

    @classmethod
    def _next_living(
        cls, state: Dict[str, Any], player: str, *, ally_only: bool = False
    ) -> str | None:
        order = state["seat_order"]
        index = order.index(player)
        affiliations = cls._team_by_player(state) if ally_only else {}
        for other in order[index + 1 :] + order[:index]:
            if state["health"][other] <= 0:
                continue
            if not ally_only or affiliations[other] == affiliations[player]:
                return other
        return None

    def get_current_player(self, state, player_names, *, rng, match_context):
        previous = state["last_resolution"]
        if previous is not None:
            return self._next_living(state, previous["actor"])
        first = super().get_current_player(
            state, player_names, rng=rng, match_context=match_context
        )
        return first if state["health"][first] > 0 else self._next_living(state, first)

    def update(self, game_state, player, action: ActionResult, *, rng: RandomGenerator):
        self.validate_state(game_state)
        if player not in game_state["health"]:
            raise ValueError(f"Unknown Player {player!r}")
        if game_state["health"][player] <= 0:
            raise ValueError(f"Eliminated Player {player!r} cannot act")
        if self.status(game_state).is_over:
            raise ValueError("BattleGame is already over")
        choice = action.action.upper() if isinstance(action.action, str) else None
        if choice not in self.allowed_actions:
            raise ValueError(f"Invalid action {choice!r}; allowed actions: {self.allowed_actions}")
        metadata = action.metadata or {}
        recipient = player
        if choice == "ATTACK":
            recipient = metadata.get("target")
            if not isinstance(recipient, str) or recipient not in game_state["health"]:
                raise ValueError(
                    f"ATTACK requires the exact name of a living Player in TARGET, got {recipient!r}"
                )
            if game_state["health"][recipient] <= 0:
                raise ValueError(f"ATTACK target {recipient!r} is eliminated")
        elif "target" in metadata:
            raise ValueError(f"{choice} does not accept a TARGET")
        elif choice == "HELP":
            recipient = self._next_living(game_state, player, ally_only=True)
        state = copy.deepcopy(game_state)
        before = state["health"][recipient] if recipient is not None else None
        stock = state["potions"][player]
        sampled_damage = None
        if choice == "ATTACK":
            # validate_state and target validation established an integer HP value.
            assert before is not None
            sampled_damage = (
                self.attack_damage
                if isinstance(self.attack_damage, int)
                else rng.randint(*self.attack_damage)
            )
            state["health"][recipient] = max(0, before - sampled_damage)
        elif recipient is not None and stock > 0:
            assert before is not None
            state["potions"][player] -= 1
            state["health"][recipient] = min(self.max_health, before + self.potion_heal)
        after = state["health"][recipient] if recipient is not None else None
        damage = healing = 0
        if recipient is not None:
            assert before is not None and after is not None
            damage = max(0, before - after)
            healing = max(0, after - before)
        state["last_action"][player] = choice
        state["last_attack_target"][player] = recipient if choice == "ATTACK" else None
        state["last_resolution"] = {
            "actor": player,
            "action": choice,
            "recipient": recipient,
            "sampled_damage": sampled_damage,
            "damage": damage,
            "healing": healing,
            "hp_before": before,
            "hp_after": after,
            "potions_before": stock,
            "potions_after": state["potions"][player],
        }
        state["turn"] += 1
        return state

    def status(self, game_state) -> GameStatus:
        alive = [name for name, hp in game_state["health"].items() if hp > 0]
        formation = game_state.get("teams", [])
        if formation:
            alive_teams = {
                team["id"]
                for team in formation
                if any(member in alive for member in team["members"])
            }
            if len(alive_teams) > 1:
                return GameStatus(is_over=False)
            return GameStatus(
                is_over=True,
                team_outcomes={
                    team["id"]: (
                        ("win" if team["id"] in alive_teams else "loss") if alive else "draw"
                    )
                    for team in formation
                },
            )
        return GameStatus(is_over=len(alive) <= 1, winner=alive[0] if len(alive) == 1 else None)

    def get_view(self, game_state, player):
        if player not in game_state["health"]:
            raise ValueError(f"Unknown Player {player!r}")
        visible = game_state["seat_order"] if self.information_level == "full" else [player]
        living = game_state["health"][player] > 0
        view = {
            "rules": self.instructions,
            "actor": player,
            "health": {name: game_state["health"][name] for name in visible},
            "potions": {name: game_state["potions"][name] for name in visible},
            "last_action": copy.deepcopy(game_state["last_action"]),
            "last_attack_target": dict(game_state["last_attack_target"]),
            "turn": game_state["turn"],
            "seat_order": list(game_state["seat_order"]),
            "living_players": [
                name for name in game_state["seat_order"] if game_state["health"][name] > 0
            ],
            "potion_recipient": player if living else None,
        }
        if game_state.get("teams"):
            view["teams"] = copy.deepcopy(game_state["teams"])
            view["your_team"] = self._team_by_player(game_state)[player]
            view["help_target"] = (
                self._next_living(game_state, player, ally_only=True) if living else None
            )
        # Provide copyable single-line declarations when the text renderer cannot
        # display a roster name literally on one line without losing its identity.
        if any(
            name.strip() != name or name.startswith('"') or len(name.splitlines()) > 1
            for name in view["living_players"]
        ):
            view["target_literals"] = [json.dumps(name) for name in view["living_players"]]
        return view

    def validate_state(self, game_state) -> None:
        order = game_state.get("seat_order")
        if (
            not isinstance(order, list)
            or len(order) < 2
            or any(not isinstance(name, str) or not name.strip() for name in order)
            or len(order) != len(set(order))
        ):
            raise ValueError("BattleGame state requires a unique seat_order of at least 2 Players")
        roster = set(order)
        for label in ("health", "potions", "last_action", "last_attack_target"):
            values = game_state.get(label)
            if not isinstance(values, dict) or set(values) != roster:
                raise ValueError(f"BattleGame state {label} must contain exactly the Player roster")
        if any(
            type(hp) is not int or not 0 <= hp <= self.max_health
            for hp in game_state["health"].values()
        ):
            raise ValueError("BattleGame HP must be integers between zero and max_health")
        if any(
            type(stock) is not int or not 0 <= stock <= self.starting_potions
            for stock in game_state["potions"].values()
        ):
            raise ValueError(
                "BattleGame potion counts must be integers within the initial inventory"
            )
        if any(
            action is not None and action not in self.allowed_actions
            for action in game_state["last_action"].values()
        ):
            raise ValueError("BattleGame state contains an unknown last action")
        for actor, target in game_state["last_attack_target"].items():
            if game_state["last_action"][actor] == "ATTACK":
                if not isinstance(target, str) or target not in roster:
                    raise ValueError("BattleGame last attack must name its recipient")
            elif target is not None:
                raise ValueError("Only ATTACK may have a last attack target")
        if type(game_state.get("turn")) is not int or game_state["turn"] < 1:
            raise ValueError("BattleGame turn must be a positive integer")
        if game_state.get("teams", []) != self.setup_teams(order):
            raise ValueError("BattleGame state must preserve its configured teams")
        resolution = game_state.get("last_resolution")
        if resolution is not None and (
            not isinstance(resolution, dict)
            or resolution.get("actor") not in roster
            or resolution.get("action") not in self.allowed_actions
            or (resolution.get("recipient") is not None and resolution["recipient"] not in roster)
        ):
            raise ValueError("BattleGame state contains an invalid last resolution")

    def on_action_parse_failure(self, player_name, error, turn_context):
        return ParseFailurePolicy.ABORT_MATCH
