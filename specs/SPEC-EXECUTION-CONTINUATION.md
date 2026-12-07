# SPEC-EXECUTION-CONTINUATION v0.1

> Status: Final\
> Version: 0.1.0\
> Audience: execution callers and Research authors\
> Implementation: Assembly and Study execution\
> Last Updated: 2026-11-17

## 1. Purpose

Let a caller continue the never-attempted remainder of an interrupted Study
without repeating a failed or ambiguously dispatched attempt, editing historical
Records, or reconstructing framework execution in a private harness.

Assembly owns dispatch facts; Study binds those facts to its unchanged prepared
design; Research composes immutable receipts. This follows `SPEC.md` §3 and
`SPEC-ASSEMBLY` AS5, AS13–AS19: identity is not authorization or scientific validity.

## 2. Supported Boundary

The continuation unit is one original **AssemblyRun**. A run is attempted once
its dispatch marker is durable, before Monitor or Player construction. Every
slot of an attempted run is excluded from continuation even when no Record
exists. Absence of a Record MUST NOT establish absence of dispatch.

One-match AssemblyRuns support exact match continuation within a partial
ExecutionGroup. A wholly unattempted multi-match run MAY continue unchanged,
including its original match indices, seed policy, roster, and pairing policy.
Continuing a suffix inside an attempted multi-match run is unsupported and MUST
be reported as blocked with the original group/run and unresolved slot indices.
Match checkpoint resumption is a separate execution operation.

## 3. Public API

```python
execute_prepared_assembly(entrypoint, prepared, *, output_root,
                          runtime_monitor_factory=None, run_names=())
    -> AssemblyExecution

plan_study_continuation(prepared, executions) -> StudyContinuation
continue_prepared_study(path, prepared, executions, *, output_root)
    -> StudyExecution
recover_study_execution(execution_root, prepared) -> StudyExecution
validate_study_execution_chain(prepared, executions) -> tuple[StudyExecution, ...]
```

- Assembly `run_names` selects unique original run names in prepared order;
  empty selects all. Selection MUST NOT change the prepared identity or run
  composition. Unknown, duplicate, or reordered names fail before construction.
- `StudyContinuation` exposes the original selected groups, exact remaining
  `run_selection`, prior receipt identities, and blocked attempted-run diagnostics.
  Planning is read-only and creates no Players.
- `continue_prepared_study` revalidates the complete supplied history and current
  source, then executes only the planned remainder in a fresh output directory.
  No remaining runs raises `ValueError` before construction. Blocked runs remain
  excluded while independent never-attempted runs proceed.
- `recover_study_execution` reads durable pending metadata and Assembly dispatch
  markers after obtaining the same exclusive local operating-system lock held by the
  original execution writer. It preserves every
  valid observed Record and known custody, marks unresolved work incomplete, and
  creates the missing terminal receipt once. An existing terminal receipt is
  verified and returned. It MUST NOT resume an active process or call a Player.
- `validate_study_execution_chain` returns deterministic dependency order after
  validating receipt identity, prepared scope, slot binding, lineage, and Record
  bytes. It is shared with Research corpus construction.

## 4. Artifacts and Invariants

1. **EC1 — Immutable history:** Records, dispatch markers, prepared plans, and
   terminal receipts are append-only. Continuation writes new artifacts in a new
   execution root. Historical errors and unknown outcomes remain visible.
2. **EC2 — Crash boundary:** a durable Study pending descriptor precedes group
   execution; an immutable Assembly dispatch marker precedes every attempted
   run's construction. A marker conservatively establishes attempted work even
   if the process stopped immediately afterward. Recovery without the required
   marker history MUST fail closed; markers bind the prepared identity and
   original run, and their ordered frontier MUST be validated. An admitted group
   without intact marker history MUST NOT appear wholly unattempted. Legacy
   terminal receipts remain usable.
3. **EC3 — Stable slots:** the identity `(execution_group_id, assembly_run,
   match_index)` always names the original prepared slot. Continuation MUST NOT
   renumber runs, substitute seeds, or fabricate a new prepared configuration.
4. **EC4 — Exact lineage:** a continuation receipt uses schema version 2 and
   adds `continuation_of` (ordered prior receipt hashes) and `run_selection`
   (group to ordered original run names). It contains only newly attempted
   Records and usage; its completion flag describes that selected remainder.
   Original version 1 receipt serialization and loading remain supported.
5. **EC5 — No repeated attempts:** selected run sets in a continuation MUST equal
   the original selection minus all attempted runs in its complete ancestry.
   Independent version 1 executions with overlapping selected groups, duplicate
   receipts, missing ancestors, repeated attempts, and competing continuations
   MUST be rejected before Player construction or corpus creation. An attempted
   run with missing Records is blocked, not retried. Before dispatch, continuation
   MUST atomically claim each supplied lineage tip with an append-only claim
   naming its durable pending child execution and canonical output root. Recovery
   MUST verify that root before using the child lock; a copied pending descriptor
   cannot acquire recovery authority at another location. A claimed stale tip MUST reject
   another continuation, even if the caller omits the new child receipt. A crash
   during admission leaves recoverable pending output or an explicit conservative
   stranded-claim diagnostic; it MUST NOT authorize retry.
6. **EC6 — Identity checks:** altered receipt payloads or Record bytes, unknown
   groups/runs, invalid paths, altered prepared source/configuration, mismatched
   counts, cell bindings, or deterministic seeds MUST fail before construction.
   Hashes establish scoped integrity, not signatures against an attacker who
   replaces an entire unsigned history.
7. **EC7 — Research composition:** corpus construction MAY combine original and
   continuation receipts with overlapping groups only when EC5 establishes a
   disjoint attempted-run history. Every Record retains its originating receipt
   identity. Composition MUST NOT turn a failed or unknown Match into completion
   or silently remove a historical failure diagnostic. Observation eligibility
   remains owned by the Measure/Evidence contract.
8. **EC8 — Recovery uncertainty:** a recovered unfinished run remains incomplete
   even if all expected Records happen to exist. Missing/unreadable custody MUST
   NOT fabricate zero total cost. Recovery reports the known subtotal separately
   from unknown total cost.

## 5. Failures and Compatibility

Invalid identity, scope, lineage, missing durable dispatch history, active
execution recovery, or no remaining work raises `ValueError` naming the relevant
group/run or artifact. Existing execution failures retain `StudyExecutionError`
and its partial receipt. Receipt-writing failures remain explicit; no implicit
retry occurs. Recovery requires an inactive writer and local intact artifacts;
distributed lease management and hostile-history authentication are non-goals.

Existing callers execute all Assembly runs and retain version 1 Study receipts.
Public continuation does not retry failed provider calls, repair an incomplete
Record, choose a replacement Player, or change scientific exclusions.

## 6. Acceptance

- Interrupt a Study after one completed and one failed single-match run; continue
  only later runs in the same group, preserve hashes and original slot bindings,
  and compose all receipts into one traceable Research corpus (EC1, EC3–EC7).
- A started run without a Record remains blocked; a never-started multi-match
  run executes with its unchanged deterministic seed sequence (EC2, EC3, EC5).
- Simulate process death after a durable dispatch marker; recover from pending
  artifacts, preserve observations/uncertainty, and exclude that run (EC2, EC8).
- Reject tampered Records/receipts, changed prepared source, missing ancestors,
  duplicated attempts, and competing continuations before Player creation
  (EC5–EC6).
- Concurrent continuation calls and stale-parent reuse MUST permit at most one
  child admission and cause zero duplicate Player constructions. Recovery while
  the original local writer holds its OS lock MUST fail before artifact mutation.
- Load existing version 1 receipts unchanged; a continuation receipt reloads
  identically and its original Records retain their source receipt identities.

## 7. Example

```python
from agentdeck.research import (
    continue_prepared_study, load_study_execution, plan_study_continuation,
)

original = load_study_execution("runs/study/run_interrupted")
plan = plan_study_continuation(prepared, [original])
print(plan.run_selection, plan.blocked_runs)
continued = continue_prepared_study(
    "study.yaml", prepared, [original], output_root="runs",
)
# Pass [original, continued] to build_record_corpus(..., study_executions=...).
```
