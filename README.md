# AgentDeck 🎮

**The game console for AI agents.**

Put agents in a Game with explicit rules, record their decisions and replay
a Match without calling the agents again. Use those Records to investigate
behavior with deterministic Measures and traceable Evidence.

**AgentDeck 0.6.0** keeps an active Session's execution policy separate from
later edits to the configuration you supplied. Create a new Session to change
that policy. See the [release and migration notes](https://github.com/agentdeck/agentdeck/blob/v0.6.0/docs/releases/0.6.0.md)
for the upgrade path and the limits of recovery.

## 🚀 Quick Start

Use a virtual environment with Python 3.11 or later and make sure Git is on
your PATH. Install the
[versioned source](https://github.com/agentdeck/agentdeck/tree/v0.6.0)
and check that `agentdeck doctor` reports version `0.6.0` and verifies the
bundled documentation.

```sh
python -m pip install "agentdeck-ai @ git+https://github.com/agentdeck/agentdeck.git@v0.6.0"
agentdeck doctor --json
```

AgentDeck 0.6.0 is distributed as a Git tag. The plain `pip install agentdeck-ai`
command selects the version on PyPI, which may differ. Missing provider SDKs are
expected for this installation. You supply Python and can run the example below
without provider credentials.

### Your First Run Without a Provider

```python
from pathlib import Path

from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame, MockPlayer

config = AgentDeckConfig(seed=42, log_level=None)
with AgentDeck(game=FixedDamageGame(), session=config) as deck:
    results = deck.play(
        [MockPlayer("Alice", actions=["ATTACK"]),
         MockPlayer("Bob", actions=["ATTACK"])],
        matches=1,
    )
    record_directory = deck.session.record_directory

print(results.win_rates)
match_path = next(Path(record_directory).glob("match_*.json"))
print(match_path)
```

This deterministic example creates canonical Records and file logs without
provider SDKs, credentials or network requests. `log_level=None` suppresses the
framework console logger while preserving the default `info.log` and `debug.log`.

The script prints the win rates and the path of the Match Record. To inspect
its decisions in a browser, replace `PATH_TO_MATCH.json` with that path and run
`agentdeck debug export PATH_TO_MATCH.json --output debug.html`. Open
`debug.html` locally. It contains the original prompts and responses.

### Run the packaged examples

Export to a directory that does not yet exist. This works outside a checkout.

```sh
agentdeck docs export ./agentdeck-reference
cd ./agentdeck-reference
python examples/mock_demo.py
python examples/first_game_walkthrough.py
```

The mock demo prints results and file paths. The walkthrough builds a Game and
replays it. Use `agentdeck docs list --kind examples` to see which scripts ship
with your installation. The [example guide](https://github.com/agentdeck/agentdeck/blob/v0.6.0/examples/README.md)
also covers scripts that require the source checkout.

[Why Games?](#-why-games) · [Replay](#-run-record-replay) · [Source and providers](#source-installation-and-optional-providers) · [Research](#-flagship-evidence) · [Documentation](#-documentation)

---

## Games and Players

`FixedDamageGame` and `VariableDamageGame` retain their historical rules.
`BattleGame` supports two or more individual combatants or static teams, with
fixed `attack_damage=20` or seeded variable `attack_damage=(10, 30)`. Teams are
configured on the Game; each member remains an independent Player:

```python
from agentdeck import BattleGame, Team

game = BattleGame(
    max_health=40, attack_damage=20, potion_heal=20, starting_potions=1,
    teams=[Team("blue", ("model-AO", "partner-RC")),
           Team("red", ("opponent-AO", "opponent-RC"))],
)
# Supply the four independently configured Players with these exact names to
# AgentDeck(game=game).play(players=[...]). Omit teams for individual combat.
```

`ATTACK` requires the Player to name any living combatant, including themselves
or an ally. For example, one decision could read:

```text
ACTION: ATTACK
TARGET: opponent-RC
```

Each Player sees who was targeted on every combatant's most recent action.
For `POTION` and team-only `HELP`, omit `TARGET`. The actor spends their own
potion to heal themselves or the displayed next living ally, respectively.
Team results live in `result.team_outcomes` and
`metadata.match.team_outcomes` in the Record, without invented individual wins.
See the [runnable four-Player example](https://github.com/agentdeck/agentdeck/blob/v0.6.0/examples/battle_teams.py),
[Battle rules](https://github.com/agentdeck/agentdeck/blob/v0.6.0/specs/SPEC-GAME-BATTLE.md) and
[Teams contract](https://github.com/agentdeck/agentdeck/blob/v0.6.0/specs/SPEC-TEAMS.md).

## 🎯 Purpose & Vision

AgentDeck turns behavioral questions into explicit, inspectable situations:
define a Game or reuse an existing one, compose its Players, run controlled
Matches, preserve the canonical event stream, and determine what the resulting
Records support.

It is useful when static prompt-response evaluation is not enough. By putting agents inside structured games, AgentDeck makes state, incentives, and resource tradeoffs explicit so behavior is easier to observe, compare, replay, and explain.

![AgentDeck Overview](https://raw.githubusercontent.com/agentdeck/agentdeck/v0.6.0/docs/images/agentdeck-whiteboard-overview.png)

## Scope and Availability

AgentDeck owns **execution truth**: game state transitions, provider interactions,
resolved actions, lifecycle events, runtime configuration, costs, recordings, and
replay. It is intentionally obsessive about making a Record describe what happened.

AgentDeck 0.6.0 combines this execution kernel with the
Research path: Study preparation and selected execution, exact Record corpora,
deterministic Measures, immutable Evidence, and authored Findings with granular
citations.
The Agentic Edge is the sole maintained Study reference under
[`research/`](https://github.com/agentdeck/agentdeck/blob/v0.6.0/research/README.md), and
the former implementation remains reproducible at the
[`agentic-edge-research`](https://github.com/agentdeck/agentdeck/tree/agentic-edge-research)
tag. Historical `agentdeck-research-*` commands are not part of the current API.

The current command surface is one coherent journey:

```text
agentdeck study inspect
agentdeck study validate
agentdeck study run
agentdeck study analyze
agentdeck study report
```

The architectural boundary is explicit: canonical Records
state what happened; deterministic Measures and Evidence are derived separately;
Findings remain explicit authored interpretations.

New Records preserve the effective Game and Player configuration, a scoped Game
implementation fingerprint, exact retained conversation selection, provider-native SDK
arguments and response metadata, retries, stop reasons, costs, and state transitions.
`ActionOnlyController` and `ReasoningController` apply only actions explicitly
declared in an `ACTION:` field;
mentions inside reasoning or narration fail closed and remain visible as parse failures.
`TypeSafeChoiceController` resolves a native structured choice through its own
declared response contract.

### Simultaneous phases

Games can collect simultaneous decisions from one or more Players with
`SimultaneousGame`. Implement `resolve_actions(state, actions, *, rng)` alongside
`setup()`, `get_view()`, and `status()`: each Player receives its own filtered
view of the same state, and the Game applies the complete choice set once.
Calls may run sequentially; current-phase choices remain private until the
Game resolves them. `SimultaneousLoop.run_phase()` lets a custom `Game.run()`
compose single-Player and multiple-Player phases using ordinary Python.

From the exported directory or repository root, run the provider-free
[simultaneous authoring example](https://github.com/agentdeck/agentdeck/blob/v0.6.0/examples/simultaneous_choices.py):

```sh
python examples/simultaneous_choices.py --players 3 --rounds 2
```

It creates six recorded decisions, two joint resolution events, and an offline
Debug export with exact links between them. A failed collection retains earlier
decisions without inventing a transition. `decision_count`, observed `turns`,
and `resolved_phase_count` remain separate; a completed Game with no declared
winner is not automatically a draw. See the
[simultaneous mechanic contract](https://github.com/agentdeck/agentdeck/blob/v0.6.0/specs/SPEC-GAME-MECHANIC-SIMULTANEOUS.md) for
phase composition, limits, explicit skips, retries, and failure behavior.

---

## 🎬 Run, Record, Replay

Run AI-agent matches from Python, record every turn as structured artifacts, then replay the decisions in a browser viewer for inspection and storytelling.

Inspect completed Recorder v2 Matches with the offline Debug Viewer:

```sh
agentdeck debug export record.json --output debug.html
```

The HTML opens without Python or a server and includes the complete supplied
Records, including contexts and responses. Treat it as a local technical artifact;
it is not a redacted public-sharing export. See
[SPEC-DEBUG-VIEWER](https://github.com/agentdeck/agentdeck/blob/v0.6.0/specs/SPEC-DEBUG-VIEWER.md) for the supported scope and evidence
contracts.

![AgentDeck CLI and Replay Viewer](https://raw.githubusercontent.com/agentdeck/agentdeck/v0.6.0/docs/images/agentdeck-cli-plus-replay-viewer.gif)

---

## 🎮 Why Games?

Most LLM benchmarks measure **knowledge** through static questions. AgentDeck focuses on **behavior**: maintaining state, adapting over time, and making tradeoffs inside explicit rules.

Game scenarios work well because they make the important variables legible:
- **Constrained environments** – Isolate specific variables (for example, resource scarcity or turn order)
- **Iterative decision making** – Agents live with consequences, testing longer-horizon behavior
- **Social dynamics** – Multiplayer games reveal cooperation, betrayal, and negotiation patterns
- **Measurable outcomes** – Win/lose provides a clean signal for cost/quality trade-offs

---

## 🔎 Flagship Evidence

The [Agentic Edge study](https://github.com/agentdeck/agentdeck/blob/v0.6.0/research/2026-04-27-agentic-edge-strategy-stack/README.md) uses AgentDeck to test whether agent design can overcome model-tier gaps in sequential decision games.

In FixedDamage, the same lower-tier model moves from failure to a tier inversion as the agent wrapper changes:

| Agent configuration | Opponent | Result |
| --- | --- | --- |
| FlashLite S0 action-only | GPT-4o-mini S0 action-only | 0/48 wins (0.0%) |
| FlashLite S1 reasoning controller | GPT-4o-mini S0 action-only | 34/48 wins (70.8%) |
| FlashLite S3 reasoning + HP grounding | GPT-4o-mini S0 action-only | 38/48 wins (79.2%) |

The VariableDamage transfer result is more cautious: the adapted risk-grounded stack wins its same-model mechanism test, but the cross-tier result is seat-sensitive and not statistically strong. That caveat is the point: AgentDeck is built to expose behavior, not hide messy evidence.

Study artifacts are mirrored on Hugging Face:
[dataset + recordings](https://huggingface.co/datasets/agentdeck/agentic-edge-strategy-stack-study) ·
[curated replay viewer](https://agentdeck-agentic-edge-viewer.static.hf.space/)

The [reproduction guide](https://github.com/agentdeck/agentdeck/blob/v0.6.0/research/2026-04-27-agentic-edge-strategy-stack/reproduction.md)
binds 432 primary/supplemental Match Records from the pinned public dataset
through Study → corpus → Measures → Evidence → Findings. It rederives results
from retained Records; it does not rerun those provider interactions or establish
coverage of every historical Match in the original study.

---

## Source installation and optional providers

For the full example collection, tests and The Agentic Edge reproduction,
clone the release tag in a fresh directory. Run source examples from the
repository root. The development extra includes provider SDKs and test tools.

```sh
git clone --branch v0.6.0 --depth 1 https://github.com/agentdeck/agentdeck.git
cd agentdeck
python -m pip install -e ".[dev]"
```

To install just one provider SDK, use its extra with the same Git tag. For example, the hosted example below uses OpenAI.

```sh
python -m pip install "agentdeck-ai[openai] @ git+https://github.com/agentdeck/agentdeck.git@v0.6.0"
```

Replace `openai` with `anthropic`, `google` (Vertex AI), `ollama` or `typesafe`
as needed. The `providers` extra installs all five. Hosted requests use your
own credentials and billing.

### Local Ollama

Install the `ollama` extra and start a local Ollama daemon with the desired
text model installed. Pass this Player to the same Game, Assembly and Recorder as other Players:

```python
from agentdeck import ActionOnlyController, OllamaPlayer

player = OllamaPlayer("Llama3.2-3B-AO", model="llama3.2:3b", controller=ActionOnlyController())
```

The default endpoint is `http://127.0.0.1:11434`. The adapter supports
synchronous text chat with a loopback daemon and requires no API key. The
daemon chooses the inference backend. Records preserve returned token counts
and report total cost as unknown when an applicable tariff is unavailable.

### Run with a Hosted Provider

Install the selected SDK extra and configure its credentials before constructing
the Player. This example makes real provider requests.

```python
from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    FixedDamageGame,
    GPTPlayer,
    ReasoningController,
)

# 1. Create a game
game = FixedDamageGame(
    max_health=100,
    attack_damage=20,
    potion_heal=30,
    starting_potions=3,
    information_level="full",  # use "partial" to hide opponent HP/potions
)

# 2. Create AI players: same model, different behavioral interface
players = [
    GPTPlayer(
        name="SameModel-AO",
        model="gpt-4o-mini",
        temperature=0.7,
        controller=ActionOnlyController(),
    ),
    GPTPlayer(
        name="SameModel-RC",
        model="gpt-4o-mini",
        temperature=0.7,
        controller=ReasoningController(),
    ),
]

# Models must be provided explicitly for every provider-backed player.

# 3. Run matches
with AgentDeck(game=game) as deck:
    results = deck.play(
        players=players,
        matches=1,
        seed=42,  # Seeded framework RNG; provider responses may vary
    )

# 4. Inspect the factual outcome summary
print(f"Win rates: {results.win_rates}")
```

> 🔒 **Models are explicit**  
> Pass the intended model as `model=` when constructing a provider-backed Player.
>
> **Player instructions**
> Use `instructions="..."` for optional guidance separate from conversation messages.
> AgentDeck maps it to OpenAI Responses `instructions`, Anthropic `system`,
> Gemini `system_instruction`, or an Ollama `system` message. Existing `prompt=` callers remain supported as an
> alias. Game rules and phase-specific response formats still use the existing
> prompt templates. See [SPEC-LLM](https://github.com/agentdeck/agentdeck/blob/v0.6.0/specs/SPEC-LLM.md).
>
> ℹ️ **Provider credentials**  
> Hosted provider examples use the corresponding environment variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, and `VERTEX_PROJECT_ID`/`VERTEX_LOCATION` for Gemini). For Gemini on Vertex, AgentDeck also supports `GOOGLE_APPLICATION_CREDENTIALS_B64` for base64-encoded service-account JSON. Start from [`.env.example`](https://github.com/agentdeck/agentdeck/blob/v0.6.0/.env.example) for local setup. The Ollama Player uses no credential environment variables.

> 📝 **`.env` loading policy**  
> AgentDeck does not auto-load `.env` at the library level. Source it in your shell or load it in your entry script.
> In `bash`/`zsh`, a simple local setup is:
> `set -a; source .env; set +a`

> ✅ **First real provider-backed run**
> Start with `matches=1` to check the selected provider connection, the resulting Record and its replay.

> 🎮 **FixedDamageGame information level**
> `information_level="full"` shows both players' HP and potion counts.
> `information_level="partial"` hides the opponent's HP and potions while still showing last actions.

### Where to go next

- From the exported examples, run `python examples/local_first_demo.py --workspace ./my-study`
  in a fresh workspace to create a Game, run mock Matches and derive Evidence offline.
- From a source checkout, try `examples/spectator_example.py` with mock Players.
  `examples/minimal_experiment.py` makes real provider requests.
- Follow [The Agentic Edge reproduction guide](https://github.com/agentdeck/agentdeck/blob/v0.6.0/research/2026-04-27-agentic-edge-strategy-stack/reproduction.md)
  to reanalyze pinned historical Records without new inference.

### Prepare, Inspect, Then Execute an Exact Composition

For approval or remote-host boundaries, define one entrypoint whose
`create_assembly()` returns a complete `Assembly`. `prepare_assembly()` loads
and content-addresses that composition without creating Players or calling a
provider. After an external authority accepts the returned identity,
`execute_prepared_assembly()` reloads it, rejects any change before Player
construction, and executes every declared run through `AgentDeck.play`.

Running the full script makes real OpenAI and Gemini requests. See
[`examples/prepared_assembly.py`](https://github.com/agentdeck/agentdeck/blob/v0.6.0/examples/prepared_assembly.py) and
[`SPEC-ASSEMBLY`](https://github.com/agentdeck/agentdeck/blob/v0.6.0/specs/SPEC-ASSEMBLY.md).

### Artifacts (Recordings + Logs)

After you run a batch, AgentDeck writes artifacts under `agentdeck_runs/<session_id>/` (or your
configured `run_dir`):

- `records/` contains the Session Record, a `batch_<batch_id>.json` summary for each Batch and `match_*.json` files for recorded Matches
- `logs/` contains `info.log` and `debug.log` by default

Tip: open `batch_<batch_id>.json` first for the high-level batch summary, then open `match_*.json`
for the full audit trail, replay source, prompts, raw responses, parsed actions, costs, and event
timeline.

### Quiet Console, Preserved Evidence

Use the native configuration rather than redirecting or disabling logging:

```python
from agentdeck import AgentDeckConfig, LogLevel

config = AgentDeckConfig(log_level=None, monitors=[])
# Keep default log_file_levels=None: info.log + debug.log still exist.
# Use LogLevel.INFO or LogLevel.DEBUG when console logging is wanted.
```

`monitors=[]` disables automatic parallel progress output. Explicit progress
spectators, custom observers and your own `print()` calls have their own output.
Quiet mode leaves Recorder output, provider-call custody and failure propagation
unchanged. Log-level strings such as `"warning"`, `"info"` and `"debug"` are not
configuration values; use the `LogLevel` enum or `None`.

### Parallel Execution (Workload-Dependent Speedups)
```python
from agentdeck import AgentDeck, AgentDeckConfig
from agentdeck import LogLevel

# Configure parallel execution with real-time monitoring
config = AgentDeckConfig(
    seed=42,
    concurrency=10,      # Run 10 matches in parallel
    log_level=LogLevel.INFO
)

# Run 100 matches with automatic progress tracking
with AgentDeck(game=game, session=config) as deck:
    results = deck.play(players=players, matches=100)

# ProgressMonitor is auto-attached when concurrency > 1 (unless monitors=[] is provided)
```
> Performance depends on provider rate limits and workload. For a determinism + concurrency comparison,
> see [`examples/test_parallel_execution.py`](https://github.com/agentdeck/agentdeck/blob/v0.6.0/examples/test_parallel_execution.py).

---

## ⚙️ Architecture

### The Console Metaphor

AgentDeck follows a **gaming console metaphor** with clean separation of concerns:

```
┌─────────────────────────────────────┐
│         AgentDeck (Facade)          │  ← You interact here
├─────────────────────────────────────┤
│         Console (Orchestrator)       │  ← Manages lifecycle
├─────────────┬───────────────────────┤
│    Game     │     EventBus          │  ← Game logic + Events
├─────────────┼───────────────────────┤
│   Players   │     Spectators        │  ← Configured actors + Observers
└─────────────┴───────────────────────┘
```

### Single Turn Flow

![Single Turn Flow](https://raw.githubusercontent.com/agentdeck/agentdeck/v0.6.0/docs/images/agentdeck-whiteboard-single-turn-flow.png)

### Core Components

**Games** define rules and state
- Required properties: `instructions`, `allowed_actions`, `default_handshake_template`
- Implement `setup()`, `get_view()` and `status()`. Turn-based Games implement `update()`, simultaneous Games implement `resolve_actions()`.
- State is JSON-serializable dicts (no complex objects)
- Examples: [FixedDamageGame](https://github.com/agentdeck/agentdeck/tree/v0.6.0/src/agentdeck/games/examples/fixed_damage) and
  [ArchivistChoiceGame](https://github.com/agentdeck/agentdeck/blob/v0.6.0/src/agentdeck/games/examples/archivist_choice.py)

**Players** are configured actors making decisions
- Three-phase lifecycle: Handshake → Turn → Conclusion
- Built-in Players include `GPTPlayer`, `ClaudePlayer`, `GeminiPlayer`, `OllamaPlayer`, `TypeSafePlayer`, `HumanPlayer` and `MockPlayer`.
- `HumanPlayer` provides synchronous local play with the same Controller, Record, and replay path
- Composable prompt templates via `PromptBuilder`

**Controllers** parse Player responses into actions
- `ActionOnlyController` - extracts single action token
- `ReasoningController` - extracts reasoning + action
- `TypeSafeChoiceController` - resolves a structured choice among static Game actions
- Handshake validation is built into the base `Controller` (default accepts `OK` after normalization)

**Renderers** format game state for Player consumption
- `TextRenderer` - human-readable text format
- Custom renderers can provide JSON, images, etc.

**Spectators** observe matches without affecting execution
- `MatchReporter` - turn-by-turn reporting
- `ProgressDisplay` - real-time progress with ETA
- `TokenUsageTracker` - cost tracking per player/model
- `StatsTracker` - win rates and performance metrics

**Recording & Replay**
- `Recorder` - captures complete match data to JSON
- `ReplayEngine` - reconstructs matches with event parity guarantee

---

## 💡 Key Features

### 1. Event-Driven Observation
Everything is observable through events - no modifications needed to games:

```python
from agentdeck import AgentDeck
from agentdeck.spectators import MatchReporter, TokenUsageTracker

# Add spectators for observation
with AgentDeck(game=game, spectators=[
    MatchReporter(),      # Turn-by-turn reporting
    TokenUsageTracker()   # Cost tracking
]) as deck:
    results = deck.play(players, matches=1)
```

### 2. Complete Recording & Replay
The default Recorder writes canonical Match and Batch artifacts. Interrupted or
failed work retains the available evidence with its actual status; a required
recording failure is an execution failure, not a successful unrecorded Match:


```python
from pathlib import Path

from agentdeck import AgentDeck, MatchReporter

with AgentDeck(game=game) as deck:
    results = deck.play(players, matches=3, seed=7)

    # Replay from memory (no file I/O)
    deck.replay(match=results[0], spectators=[MatchReporter()], speed=0.0)

    # Or replay from disk (recorded under records/)
    record_dir = Path(deck.session.record_directory)
    match_path = sorted(record_dir.glob("match_*.json"))[0]
    deck.replay(path=match_path, spectators=[MatchReporter()], speed=0.0)
```

Replay emits the events present in a valid Recorder v2 Match in recorded order,
with their recorded payloads. It does not rerun the Game or call a Player, and
it does not invent gameplay or conclusions missing from an incomplete Match.
See [the replay contract](https://github.com/agentdeck/agentdeck/blob/v0.6.0/specs/SPEC-REPLAY.md) for lifecycle events and timing.

### 3. Reproducible Execution
Seeding makes **game-level randomness** reproducible (player ordering, RNG).
Replay reconstructs recorded facts from the canonical event stream.
However, **LLM outputs are not guaranteed to be deterministic across runs**, even with a fixed seed.

```python
from agentdeck import AgentDeck, AgentDeckConfig, MockPlayer

config = AgentDeckConfig(seed=42)
players = [
    MockPlayer(name="Alice", actions=["ATTACK", "POTION"]),
    MockPlayer(name="Bob", actions=["POTION", "ATTACK"]),
]

with AgentDeck(game=game, session=config) as deck:
    results = deck.play(players=players, matches=10)
```

### 4. Three-Phase Player Lifecycle
Players go through structured interaction phases:

1. **Handshake** (Mandatory): Player acknowledges rules and format
2. **Turn** (Gameplay): Player makes decisions each turn
3. **Conclusion** (Optional): Player reflects on match outcome

This provides rich canonical data for downstream behavioral analysis.

---

## 📚 Documentation

- **[Documentation Index](https://github.com/agentdeck/agentdeck/blob/v0.6.0/docs/README.md)** - Main docs entry point
- **[CONTRIBUTING.md](https://github.com/agentdeck/agentdeck/blob/v0.6.0/CONTRIBUTING.md)** - Workflow, local setup, tests
- **[Specs](https://github.com/agentdeck/agentdeck/blob/v0.6.0/specs/SPEC.md)** - Specification index (source of truth)
- **[Examples](https://github.com/agentdeck/agentdeck/blob/v0.6.0/examples/README.md)** - Runnable examples and tutorials
- **[Preparation and Configuration](https://github.com/agentdeck/agentdeck/blob/v0.6.0/docs/preparation-and-configuration.md)** - inspect a composition and reserve its Session before execution
- **[Recording Recovery](https://github.com/agentdeck/agentdeck/blob/v0.6.0/docs/recording-recovery.md)** - inspect interrupted evidence without repeating inference
- **[Checkpoint and Continuation](https://github.com/agentdeck/agentdeck/blob/v0.6.0/docs/checkpoint-and-continuation.md)** - supported durable boundaries and never-attempted runs
- **[TypeSafe](https://github.com/agentdeck/agentdeck/blob/v0.6.0/docs/typesafe.md)** - optional structured-choice Player and its limits
- **[0.6.0 Release Notes](https://github.com/agentdeck/agentdeck/blob/v0.6.0/docs/releases/0.6.0.md)** - Session policy isolation, distribution and migration
- **[Security Policy](https://github.com/agentdeck/agentdeck/blob/v0.6.0/SECURITY.md)** - Vulnerability reporting process

---

## 🎯 Design Principles

1. **Spec-Driven**: Every component has a rigorous specification
2. **Observable**: Every decision is captured and analyzable
3. **Reproducible**: Everything we control is reproducible (seeding + recordings + replay parity)
4. **Composable**: Mix and match components freely
5. **Execution Truth**: Keep recorded facts, deterministic derivations, and authored interpretation explicitly separate

---

## Spec-Driven and AI-First by Design

AgentDeck is human-led and AI-written: a codebase built with AI agents, designed for humans and AI agents, and validated through tests, replayable execution, historical artifacts, and blind QA rounds performed by autonomous agents.

Specs are the source of truth. They define intent, contracts, boundaries, and expected behavior. Code, tests, docs, and examples derive from that specification layer and are validated through execution.

AgentDeck is therefore designed to be legible to both humans and AI agents, treating AI agents as first-class users, contributors, evaluators, and execution operators.

---

## 📝 License

MIT License (see [LICENSE](https://github.com/agentdeck/agentdeck/blob/v0.6.0/LICENSE)).

---

**Built for people and agents who need execution they can inspect.**
