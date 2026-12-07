"""Run one checkpointed Match; resume after interruption without replaying calls.

    python examples/checkpoint_match.py --checkpoint /tmp/agentdeck-match.json
    python examples/checkpoint_match.py --checkpoint /tmp/agentdeck-match.json --resume

The second command applies only to an interrupted, resumable checkpoint. A
completed Match cannot be resumed. This example uses no provider or credentials.
"""

import argparse
from pathlib import Path

from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame, MockPlayer


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    config = AgentDeckConfig(
        run_dir=str(args.checkpoint.parent / "records"),
        seed=42,
        log_level=None,
    )
    with AgentDeck(session=config, spectators=[]) as deck:
        result = deck.run_checkpointed(
            FixedDamageGame(),
            [MockPlayer("A"), MockPlayer("B", actions=["POTION", "ATTACK", "ATTACK"])],
            checkpoint=args.checkpoint,
            resume=args.resume,
        )
        print(f"Winner: {result.winner}; seed: {result.seed}")
        print(f"Records: {deck.session.record_directory}")
        print(f"Checkpoint: {args.checkpoint.resolve()}")


if __name__ == "__main__":
    main()
