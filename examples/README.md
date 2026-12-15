# AgentDeck Examples

These examples target AgentDeck 0.6.0 and teach its public execution contracts.
Install the [tagged source](../README.md#-quick-start) before running them.
The command `agentdeck doctor --json` reports the installed version. A plain
PyPI install may select a different release.

The Agentic Edge is the sole maintained Study reference. The examples below are
technical exercises in Game authoring, composition, recording and replay; they
are not additional reference Studies.

## Start without a provider

The following examples use ordinary library dependencies and work without
provider SDKs, credentials or model inference. If you installed the library
outside a checkout, export the bundled examples to a new directory first.

```sh
agentdeck docs export ./agentdeck-reference
cd ./agentdeck-reference
python examples/mock_demo.py
python examples/first_game_walkthrough.py
```

If you already have the repository, run the Python commands from its root.
Use `agentdeck docs list --kind examples` to inspect your installation. Human
play and the spectator example in this table require a source checkout.

| Example | What it demonstrates |
| --- | --- |
| [mock_demo.py](mock_demo.py) | A complete Match, canonical Records, file logs and spectator output. |
| [local_first_demo.py](local_first_demo.py) | Create a Game and a Study in a new workspace, then derive Evidence offline. |
| [first_game_walkthrough.py](first_game_walkthrough.py) | A small custom turn-based Game and replay. |
| [human_fixed_damage.py](human_fixed_damage.py), [human_hangman.py](human_hangman.py) | Synchronous terminal input through the same Controller/Record path. |
| [simultaneous_choices.py](simultaneous_choices.py) | Private choices, joint resolution and standalone Debug export. |
| [battle_teams.py](battle_teams.py) | Four independent Players in individual combat or static teams. |
| [checkpoint_match.py](checkpoint_match.py) | Durable checkpoints for a supported Match composition. |
| [replay_minimal.py](replay_minimal.py) | Replaying an existing Record without invoking a provider. |
| [spectator_example.py](spectator_example.py) | Progress and statistics from ten mock Matches; no provider requests. |

Run these from either the exported directory or the repository root.

```sh
python examples/simultaneous_choices.py --players 3 --rounds 2
python examples/battle_teams.py --teams --output agentdeck_runs/teams-demo
python examples/checkpoint_match.py --checkpoint agentdeck_runs/checkpoint-demo.json
python examples/local_first_demo.py --workspace ./my-study
```

Run `python examples/replay_minimal.py --speed 0` to replay the newest Match
under `./agentdeck_runs`. To select one, add `--recording PATH_TO_MATCH.json`
with the actual path printed by the mock demo.

Use a new output directory for the teams example. Add `--variable-damage` to
change its damage rule. `--ollama` explicitly replaces its mock Players with
local model inference and requires the models/daemon listed in the script.

The simultaneous example produces six decisions and two joint resolutions with
three Players and two rounds. Each Player sees its own filtered view; current
choices remain private until `resolve_actions`. A custom `Game.run` can reuse
`SimultaneousLoop.run_phase` for different participant subsets. Explicit skips,
parse failure policy, decision limits and unresolved phases follow the
[simultaneous contract](../specs/SPEC-GAME-MECHANIC-SIMULTANEOUS.md).

For human play, respond `OK` to the handshake and follow the displayed action
format during turns. Human execution is synchronous (`concurrency=1`); it does
not fabricate model, token or pricing metadata.

Use checkpoint `--resume` only after interruption. Completed checkpoints cannot
run again, and this version supports only the compositions described in the
[checkpoint and continuation guide](../docs/checkpoint-and-continuation.md).
Study continuation is a different operation: it selects never-attempted runs,
not a suffix of an already attempted run.

## Quiet console with logs and Records

```python
from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame, MockPlayer

config = AgentDeckConfig(
    seed=42,
    log_level=None,
    monitors=[],
    run_dir="agentdeck_runs/quiet-demo",
)
with AgentDeck(game=FixedDamageGame(), session=config) as deck:
    results = deck.play([
        MockPlayer("Alice", actions=["ATTACK"]),
        MockPlayer("Bob", actions=["ATTACK"]),
    ])
    record_directory = deck.session.record_directory
    log_directory = deck.session.log_directory
```

`log_level=None` suppresses the framework console logger. The default
`log_file_levels=None` still creates `info.log` and `debug.log`; Records and
provider-call custody are unchanged. `monitors=[]` disables automatic parallel
progress. Explicit progress spectators, custom observers and caller `print()`
statements control their own output.

Use `LogLevel.INFO`, `LogLevel.DEBUG` or `None`, not strings such as `"warning"`,
`"info"` or `"debug"`. Setting `log_file_levels=[]` separately disables file logs.
Failures still propagate. A Session keeps the execution policy it activated.
To change that policy, supply the revised configuration to a new Session.

## Prepare before provider execution

[prepared_assembly.py](prepared_assembly.py) declares an asymmetric hosted-provider
composition. Preparation imports authored Python and seals its declared identity;
it constructs no Players and makes no provider calls:

```python
from agentdeck import prepare_assembly

prepared = prepare_assembly("examples/prepared_assembly.py")
print(prepared.plan_sha256)
```

Running `python examples/prepared_assembly.py` also executes that plan and makes
real OpenAI and Gemini requests. Configure those SDKs and credentials first.
Preparation is static validation, not a sandbox or permission to spend. Use
`validate_assembly` for a structured report and `SessionContext.reserve` to retain
preparation evidence before execution. See
[preparation and configuration](../docs/preparation-and-configuration.md).

The [interaction specification](../specs/SPEC-INTERACTION.md) describes
`interaction_protocol="contract-v1"`, dynamic `ChoiceGame` choices, response
compliance and synthetic preflight coverage. The
[TypeSafe guide](../docs/typesafe.md) covers `TypeSafePlayer` with static
`TypeSafeChoiceController` choices. These static choices do not encode Battle
attack targets or dynamic contract-v1 choices.

## Select a provider explicitly

Choose the [provider extra](../README.md#source-installation-and-optional-providers)
for your tagged installation. The choices are `openai`, `anthropic`, `google`,
`ollama` and `typesafe`. The `providers` extra includes them all. Hosted calls use your account and
billing. Ollama requires a separately provisioned local daemon and text model.
Choose an explicit model supported by your provider account/daemon.

```python
from agentdeck import ActionOnlyController, GPTPlayer

player = GPTPlayer(
    name="Hosted participant",
    model="your-openai-model-id",
    controller=ActionOnlyController(),
    instructions="Use the visible game state to choose an action.",
)
# Pass player to deck.play(...); close its client after its final use.
```

The other native adapters use the same Player composition:

```python
from agentdeck import ActionOnlyController, ClaudePlayer, GeminiPlayer, OllamaPlayer

claude = ClaudePlayer(
    "Claude participant", model="your-anthropic-model-id",
    controller=ActionOnlyController(),
)
gemini = GeminiPlayer(
    "Gemini participant", model="your-vertex-model-id",
    project_id="your-gcp-project-id", location="us-central1",
    controller=ActionOnlyController(),
)
local = OllamaPlayer(
    "Local participant", model="your-installed-ollama-model",
    controller=ActionOnlyController(),
)
```

OpenAI uses `OPENAI_API_KEY`; Anthropic uses `ANTHROPIC_API_KEY`. Gemini uses
Vertex ADC and project/location configuration, or
`GOOGLE_APPLICATION_CREDENTIALS_B64` for a service-account payload. TypeSafe uses
`TYPESAFE_API_KEY`; Ollama requires no key. See [`.env.example`](../.env.example).
AgentDeck does not automatically load `.env` files.

These hosted examples require the repository checkout.

- [minimal_experiment.py](minimal_experiment.py): one hosted Match to inspect
  credentials, Records and replay before scaling up.
- [test_parallel_execution.py](test_parallel_execution.py): sequential/parallel
  hosted execution and ordered event observation. Seeds control framework RNG;
  they do not guarantee identical LLM responses or win rates across runs.

## Inspect outcomes, costs and replay

Records are written under `<run_dir>/<session_id>/records/`; default file logs
live in the sibling `logs/` directory. Inspect the Batch summary and its Match
references. [Recording recovery](../docs/recording-recovery.md) explains partial
or failed work without inferring missing facts or repeating provider calls.

Individual win rates, team outcomes, no-winner completion and incomplete execution
are distinct. For team Games, use `result.team_outcomes`; an individual win rate
may be `None`. For simultaneous Games, inspect decision and phase counts rather
than treating every decision as an ordinary turn.

Token/cost summaries preserve unknown quantities. For an attached
`TokenUsageTracker` after a run:

```python
summary = tokens.get_summary()
complete_cost = summary["total"]["cost"]
if complete_cost is None:
    print("Complete cost is unknown")
    print("Known subtotal:", summary["total"]["known_cost"])
else:
    print(f"Observed total cost: ${complete_cost:.6f}")
print(summary["coverage"])
```

Do not format nullable totals as numbers or use a known subtotal as a complete
bill. New tariff calculations use structured
[`agentdeck.utils.rate_card.estimate_cost`](../specs/SPEC-PRICING.md).

Replay emits the recorded lifecycle without invoking Players. Use `speed=0` for
immediate replay; `speed=1` follows recorded timing and can include long pauses.
`agentdeck debug export record.json --output debug.html` creates an offline
technical inspection artifact containing the supplied prompts and responses.
It is not a redacted sharing export.

## Learn the Research journey with The Agentic Edge

Follow the [reproduction guide](../research/2026-04-27-agentic-edge-strategy-stack/reproduction.md)
for the maintained path from pinned historical Records to the current Study,
Measures, Evidence and authored Findings. Reproducing a derivation is different
from running new Matches or establishing that all historical Records were
observed again.

Other Game demos, including [archivist_choice_demo.py](archivist_choice_demo.py)
and the Hangman scripts, remain targeted authoring/interaction examples. The
`test_*` scripts and `run_auction_replay.py` are diagnostic utilities; they are not
a second onboarding or Study reference.

See the [documentation index](../docs/README.md),
[component specifications](../specs/SPEC.md) and
[contribution guide](../CONTRIBUTING.md) for the governing contracts.
