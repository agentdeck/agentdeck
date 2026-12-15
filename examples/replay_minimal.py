"""
Replay a previously recorded AgentDeck match.

Usage:
    python examples/replay_minimal.py \
        --recording agentdeck_runs/session_<timestamp>/records/match_<id>.json \
        --speed 1.0

If --recording is omitted the script will automatically replay the most recent
match located under the ./agentdeck_runs directory.

The replay uses spectators to demonstrate full lifecycle observation:
    - MatchReporter (displays reasoning, actions, reflections)
    - TokenUsageTracker (reconstructs cost metadata)
    - StatsTracker (rebuilds match statistics)

This demonstrates that spectators observe the replayed match in the exact same
order as during live execution (SPEC-REPLAY EP1 and TO1).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from agentdeck import MatchReporter, ReplayEngine, StatsTracker, TokenUsageTracker


class ReplayFormatter(logging.Formatter):
    """Escape unsupported reporter characters on redirected Windows consoles."""

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        encoding = getattr(sys.stdout, "encoding", None)
        if not encoding:
            return message
        return message.encode(encoding, errors="backslashreplace").decode(encoding)


def find_latest_recording(base_dir: Path) -> Path:
    """
    Locate the newest match recording in the runs directory.

    Args:
        base_dir: Root runs directory (default ./agentdeck_runs)

    Returns:
        Path to the most recently modified match_<id>.json file.

    Raises:
        FileNotFoundError: If no recording files are found.
    """
    # Demos may nest Sessions under their own run directories.
    recordings = (
        path
        for path in base_dir.rglob("match_*.json")
        if path.parent.name == "records" and not path.is_symlink() and path.is_file()
    )
    latest = max(recordings, key=lambda path: path.stat().st_mtime_ns, default=None)
    if latest is not None:
        return latest

    raise FileNotFoundError(
        f"No match recordings found under {base_dir.resolve()}.\n"
        "Run examples/mock_demo.py to generate a recording."
    )


def load_match(path: Path) -> dict:
    """Load match recording JSON."""
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def pretty_print_header(title: str) -> None:
    """Utility to print section headers."""
    line = "=" * 60
    print(f"\n{line}\n{title}\n{line}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay a recorded AgentDeck match.")
    parser.add_argument(
        "--recording",
        type=Path,
        help="Path to match_<id>.json recording (defaults to the newest recording).",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Replay speed multiplier (1.0 = real-time, 0.0 = as fast as possible).",
    )
    args = parser.parse_args()

    runs_root = Path("agentdeck_runs")
    recording_path = args.recording or find_latest_recording(runs_root)

    if not recording_path.exists():
        print(f"Recording file not found: {recording_path}", file=sys.stderr)
        sys.exit(1)

    pretty_print_header("AgentDeck Replay Example")
    print(f"Replaying recording: {recording_path}")
    print(f"Speed multiplier: {args.speed}\n")

    match_data = load_match(recording_path)

    # Configure console logger for spectators
    console_logger = logging.getLogger("replay")
    console_logger.setLevel(logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(ReplayFormatter("[%(asctime)s] %(message)s", datefmt="%H:%M:%S"))
    console_logger.addHandler(handler)
    console_logger.propagate = False

    # Spectators observe the replay just like a live run.
    # MatchReporter displays the full lifecycle (handshake, turns, reflections).
    reporter = MatchReporter(show_state_changes=True, logger=console_logger)
    tokens = TokenUsageTracker()
    stats = StatsTracker()

    engine = ReplayEngine(match_data)
    engine.replay(
        spectators=[
            reporter,
            tokens,
            stats,
        ],
        speed=args.speed,
    )

    # MatchReporter already prints the declared outcome and phase or turn counts.
    pretty_print_header("Token Usage Summary")
    token_summary = tokens.get_summary()
    total = token_summary["total"]
    print(f"API Calls: {total['calls']}")
    print(f"Total Tokens: {total['total_tokens']}")
    print(f"  - Prompt: {total['prompt_tokens']}")
    print(f"  - Completion: {total['completion_tokens']}")
    cost = "unavailable" if total["cost"] is None else f"${total['cost']:.4f}"
    print(f"Total Cost: {cost}")

    if token_summary["per_player"]:
        print("\nPer-Player Usage:")
        for player, info in token_summary["per_player"].items():
            cost = "unavailable" if info["cost"] is None else f"${info['cost']:.4f}"
            print(f"  {player}: {info['calls']} calls | " f"{info['total_tokens']} tokens | {cost}")

    # The tracker distinguishes collective results from individual win rates.
    stats.display_summary()
    pretty_print_header("Replay complete")


if __name__ == "__main__":
    main()
