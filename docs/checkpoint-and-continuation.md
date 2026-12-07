# Continue interrupted work

AgentDeck distinguishes two operations: restoring one Match at a saved safe
boundary, and executing never-attempted AssemblyRuns from an interrupted Study.
Neither operation retries a provider request with an uncertain outcome.

## Resume a Match

```python
from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame, MockPlayer

with AgentDeck(session=AgentDeckConfig(run_dir="runs", seed=42)) as deck:
    result = deck.run_checkpointed(
        FixedDamageGame(),
        [MockPlayer("A"), MockPlayer("B")],
        checkpoint="checkpoints/duel.json",
    )
```

After an interruption, recreate the same components in a fresh AgentDeck session
and call the same method with `resume=True`. Omit `seed` to accept the saved seed.
State, framework RNG, conversation history, action cursor, usage and the Record
prefix are restored. Setup, completed handshakes and completed turns are not
repeated. Old Records remain unchanged; the continued Record links to its source
and recovery session. Framework seed restoration does not make new LLM responses
deterministic.

Checkpoints are written after successful handshakes and after complete turns.
A completed checkpoint cannot be executed again. Initialization interrupted
before the first safe boundary cannot resume. An unsafe provider dispatch after
the last boundary blocks restoration, including a response received but not yet
incorporated into that boundary. Its journal remains available for inspection.

Provider Players require durable custody. Use a caller-owned journal directory
on both starts, passing a fresh handle to the same directory when resuming:

```python
from agentdeck import FilesystemProviderCallJournal

journal = FilesystemProviderCallJournal("custody/duel")
deck = AgentDeck(
    session=AgentDeckConfig(run_dir="runs", provider_call_custody="durable"),
    provider_call_journal=journal,
)
```

Supply credentials through the usual Player configuration; checkpoints never
serialize SDK clients or credentials. Keep checkpoint and custody files private:
they contain the observations and responses of the original execution.

The first supported composition uses the built-in turn mechanic, standard
Recorder, sequential execution, built-in Mock/OpenAI/Anthropic/Google Players,
ActionOnly or Reasoning controllers, and TextRenderer. Custom stateful Players,
record collectors and callable prompt providers are rejected. A Game must
explicitly declare the canonical-state capability in its concrete class; see
[the state contract](../specs/SPEC-CHECKPOINT.md) before opting in. Changed code or
configuration is rejected, even if the package version has not changed.

## Continue a Study

```python
from agentdeck.research import (
    continue_prepared_study,
    load_study_execution,
    plan_study_continuation,
    prepare_study,
)

prepared = prepare_study("study.yaml")
previous = load_study_execution("runs/study/interrupted-execution")
plan = plan_study_continuation(prepared, [previous])
print(plan.run_selection)
print(plan.blocked_runs)
continued = continue_prepared_study(
    "study.yaml", prepared, [previous], output_root="runs",
)
```

Planning creates no Players and incurs no provider calls. Execution revalidates
the source and complete receipt history before starting. A durable dispatch
marker is written before constructing each run's Players. An attempted run is
never inferred to be unstarted merely because it has no Record.

The continuation unit is an **AssemblyRun**. Use one-match runs when a study
requires independent continuation per planned Match. A wholly unattempted
multi-match run can continue unchanged; a suffix of an already attempted
multi-match run stays blocked. Original run names, match indices, seeds and
Cell assignments remain fixed.

Continuation covers the original selected groups. Groups that were never
selected are new work: select them explicitly through the normal Study API;
their existence in a prepared design does not itself authorize execution.

If the process died before writing a terminal Study receipt, first call
`recover_study_execution(execution_root, prepared)`. Recovery inspects durable
pending and dispatch metadata and creates the missing receipt. It executes no
Game or provider call and refuses an active writer. Legacy executions without
the required durable metadata cannot acquire crash recovery retroactively.

Continuation creates a new execution root and receipt. Use the complete chain,
including the newest receipt, on subsequent continuation. A local durable claim
prevents two continuations from dispatching from the same history tip. Failed
and uncertain attempts remain visible in their original artifacts.

## Analyze recorded failures explicitly

A newly built corpus is complete when each selected planned slot has one valid,
identified Record. A Record of failure occupies its slot; a missing Record does
not. Execution status remains separate and visible in diagnostics.

Measures default to `completed_records` and refuse affected failed execution.
An operational Measure can explicitly accept recorded failures:

```yaml
id: response-availability
implementation:
  entrypoint: measures.py:response_availability
  artifacts: []
analysis_eligibility: observed_records
parameters: {}
```

The Measure still defines the event, denominator and unavailable results. Core
does not assign a zero score to a failed observation or infer a scientific
conclusion. Both policies refuse a corpus with missing planned observations.

Pass original and continuation receipts together to `build_record_corpus`.
Validated chains may fill disjoint runs in the same group; overlapping attempts,
altered sources and missing ancestors are rejected. Each Record retains its
producing receipt identity. New corpus/Evidence artifacts use schema 2; historical
schema-1 Evidence remains readable without rewriting its identity.

## Inspect custody without resending

The existing `inspect_provider_call_custody(output_root)` API reports durable
attempts, unknown outcomes and known usage not yet incorporated into Records.
Use that public API instead of a separate journal parser with assumptions about
internal state names. A known subtotal is not a complete cost when attempts
remain uncertain. Recovery neither releases that uncertainty nor repeats calls
to resolve it.

Contracts: [Checkpoint](../specs/SPEC-CHECKPOINT.md),
[Execution Continuation](../specs/SPEC-EXECUTION-CONTINUATION.md),
[Observed Failures](../specs/SPEC-EVIDENCE-OBSERVED-FAILURES.md).
