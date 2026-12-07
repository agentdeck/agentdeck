"""Installed Debug acceptance: three Players, no network or provider SDK required."""

import argparse
import hashlib
import json
import re
import socket
import sys
from pathlib import Path

from agentdeck import AgentDeck, AgentDeckConfig, MockPlayer, Recorder, LogLevel
from agentdeck.core.mechanics.turn_based import TurnBasedGame
from agentdeck.core.types import GameStatus
from agentdeck.debug_viewer import export_debug


class ThreePlayerInspection(TurnBasedGame):
    """Acceptance-only round robin: each Player increments their own counter twice."""

    name = "ThreePlayerInspection"
    instructions = "Three Players take turns choosing WAIT. Each receives two turns. No winner."
    allowed_actions = ["WAIT"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def setup(self, players, seed):
        return {"counts": {p: 0 for p in players}, "decisions": 0}

    def update(self, game_state, player, action, *, rng):
        game_state["counts"][player] += 1
        game_state["decisions"] += 1
        return game_state

    def status(self, game_state):
        return GameStatus(is_over=game_state["decisions"] == 6, winner=None)

    def get_view(self, game_state, player):
        return {"player": player, "own_count": game_state["counts"][player], "action": "WAIT"}


def run(output):
    output.mkdir(parents=True, exist_ok=True)

    def no_network(*args, **kwargs):
        raise AssertionError("Installed offline acceptance attempted network access")

    socket.create_connection = no_network
    socket.socket.connect = no_network
    players = [MockPlayer(name=name, actions=["WAIT"]) for name in ["Ágata", "Bruno", "Célia"]]
    with AgentDeck(
        game=ThreePlayerInspection(),
        recorder=Recorder(),
        session=AgentDeckConfig(seed=28, run_dir=str(output / "run"), log_level=LogLevel.INFO),
    ) as deck:
        deck.play(players=players, matches=1)
        records = sorted(Path(deck.session.record_directory).glob("match_*.json"))
    assert len(records) == 1
    original = records[0].read_bytes()
    record = json.loads(original)
    decisions = [e for e in record["events"] if e["type"] == "gameplay"]
    assert len(decisions) == 6
    assert {e["data"]["player"] for e in decisions} == {p.name for p in players}
    assert record["final_state"]["counts"] == {p.name: 2 for p in players}
    result = export_debug(records, output / "three-players.html")
    assert result["matches"] == 1 and result["frames"] == 6
    assert records[0].read_bytes() == original
    text = (output / "three-players.html").read_text(encoding="utf-8")
    payloads = {
        key: json.loads(value)
        for key, value in re.findall(
            r'<script id="([^"]+)" type="application/json">(.*?)</script>', text, re.S
        )
    }
    assert payloads["poc-files"]["matches/record-1.json"].encode() == original
    frames = payloads["debug-surfaces"]["matches/record-1.json"]["surface"]["frames"]
    assert [f["player"] for f in frames] == [e["data"]["player"] for e in decisions]
    assert not any(
        name in sys.modules for name in ("openai", "anthropic", "google.genai", "ollama")
    )
    result.update(
        record_sha256=hashlib.sha256(original).hexdigest(),
        players=3,
        record=str(records[0]),
        status="PASS",
    )
    (output / "installed-validation.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().output)))
