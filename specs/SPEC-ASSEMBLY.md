# SPEC-ASSEMBLY v0.6.3

## 1. Purpose

Sequential user interruption follows `SPEC-LOCAL-SAFETY` LS6–LS8: preserve
observed Records, write incomplete receipts, retain uncertain provider custody,
and stop scheduling without automatically repeating provider calls.

Pre-execution reports and runtime configuration binding are specified in
[SPEC-PREPARATION-CONFIGURATION](SPEC-PREPARATION-CONFIGURATION.md).
[SPEC-COMPOSITION-PROVENANCE](SPEC-COMPOSITION-PROVENANCE.md) defines preservation
and revalidation of public Path template inputs, including their exact bytes.

Let an AgentDeck caller author one complete execution composition, inspect its
effective configuration without Player calls, bind approval to that exact
composition, and execute it later without a downstream system reconstructing
Games, Players, Controllers, Renderers, Spectators, or session policy.

AgentDeck owns this contract because the assembly is an execution concern.
Research intent, authorization, payment, interpretation, and user-facing
language remain downstream concerns.

## 2. Terminology

- **Assembly**: one or more named AgentDeck runs composed from AgentDeck
  components.
- **PlayerFactory**: a credential-free declaration that creates one Player only
  when execution begins.
- **PreparedAssembly**: the canonical JSON description and SHA-256 identity of
  an Assembly plus its declared source artifacts.
- **AssemblyRun**: one Game, Player roster, session configuration, match count,
  seed, and optional Spectators.
- **AssemblyRecordReceipt**: authoritative binding from one emitted Record to
  its AssemblyRun, match slot, effective seed, Match id, content hash, and path.
- **AssemblyRunExecution**: complete or failed receipt for one AssemblyRun,
  including expected match count and every emitted Record receipt.

## 3. Public Contract

```python
PlayerFactory(player_type, kwargs)
AssemblyRun(name, game, players, matches=1, seed=None, session=..., spectators=())
Assembly(runs)

validate_assembly(entrypoint, artifacts=(), output_path=None, session=None) -> PreparationReport
prepare_assembly(entrypoint, artifacts=(), output_path=None, session=None) -> PreparedAssembly
execute_prepared_assembly(
    entrypoint,
    prepared,
    output_root,
    runtime_monitor_factory=None,
    sessions=None,
    run_names=(),
) -> AssemblyExecution
```

Session ownership follows PC12–PC16 in
[SPEC-PREPARATION-CONFIGURATION](SPEC-PREPARATION-CONFIGURATION.md): callers can
reserve Sessions before preparation and execution reuses them. Otherwise execution
reserves one per AssemblyRun before revalidation. Full reports/plans are copied
locally into each Session; their envelope identity does not change the plan hash.

The entrypoint MUST export `create_assembly()` and return `Assembly`. Source
artifacts are explicit paths inside the entrypoint directory; preparation MUST
include the entrypoint and MUST content-address every declared artifact. A
PreparedAssembly stores only paths relative to that directory. Machine-local
absolute paths MUST NOT be part of its canonical description.

## 4. Invariants

1. **AS1 — Complete ownership:** The Assembly owns every AgentDeck component and
   execution choice. Downstream callers MUST NOT recreate or override component
   semantics. The execution host MAY replace the output root and attach
   runtime-only Monitors that cannot alter the prepared description, gameplay,
   Records, or execution receipt.
2. **AS2 — No Player calls during preparation:** `prepare_assembly` MUST NOT
   invoke `PlayerFactory.create()` or a Player provider. Constructing the
   credential-free factory declaration itself is part of preparing an Assembly.
3. **AS3 — Credential-free source:** `PlayerFactory` MUST reject credential
   constructor arguments, including nested authorization headers, before describing
   or creating a Player. A Player can supply a pure class-level
   `validate_factory_config(kwargs)` to validate transport configuration before
   it enters the prepared plan. This also applies when authored kwargs changed
   after factory construction. Provider credentials are resolved only by Player
   implementations when execution creates Players.
4. **AS4 — Canonical identity:** Preparation MUST produce deterministic canonical
   JSON and a SHA-256 covering the effective Assembly description, engine
   version, entrypoint identity, and all declared artifact identities.
5. **AS5 — Fail before calls:** Execution MUST reload and prepare the sealed
   source before creating any Player. A changed artifact or plan identity MUST
   fail before Player construction or provider calls.
6. **AS6 — Effective description:** The prepared description MUST include every
   run's Game identity/configuration, Player factory class and constructor
   configuration, Controller/Renderer/template configuration, Spectators,
   session policy, matches, and seed. Non-describable values MUST fail
   preparation explicitly.
7. **AS7 — Exact execution:** Execution MUST run every selected prepared run exactly once
   through `AgentDeck.play` (all runs by default; explicit selection follows
   `SPEC-EXECUTION-CONTINUATION`), preserve canonical Records, and return their paths
   with authoritative accumulated Player usage.
8. **AS8 — Stable names:** Run names and Player names MUST be non-empty and
   unique within their scope. Run output directories MUST derive from sanitized
   run names without escaping the supplied output root.
9. **AS9 — No hidden fallback:** Import, validation, construction, execution, or
   Record-count failures MUST surface explicitly. A partial execution MUST NOT
   be represented as complete.
10. **AS10 — Portable identity:** Prepared source and artifact paths MUST be
    relative to the entrypoint directory. Artifacts outside that directory MUST
    be rejected.
11. **AS11 — Stable authored components:** Component classes defined by the
    entrypoint MUST retain the same canonical class identity across preparation
    and execution. Loader-generated randomness MUST NOT enter the plan identity.
    Source-package imports MUST be loaded fresh rather than reused from a prior
    preparation's process-wide module cache.
12. **AS12 — Deep identity immutability:** every value reachable from a
    `PreparedAssembly` MUST either be immutable or be returned as a detached
    copy. A caller MUST NOT be able to change the representation associated with
    an existing `plan_sha256` by mutating nested mappings or sequences.
13. **AS13 — Exact Record receipts:** every emitted Record returned by execution
    MUST bind to one AssemblyRun, zero-based match slot, effective seed,
    `match_id`, SHA-256, and portable path. Record count alone is insufficient.
14. **AS14 — Partial receipt:** host Monitor construction, Player construction,
    runtime, provider, or Record-count failure MUST
    raise `AssemblyExecutionError` with the best available immutable execution
    receipt. Already emitted Records remain bound to their run/slots and the
    receipt MUST NOT claim completion. A canonical Record whose Match outcome
    is `unavailable` or `aborted` preserves a resolved slot, not a completed
    Match. Such Records MUST remain in the partial receipt even when the number
    of emitted Records equals the requested match count. A valid draw or
    configured turn-limit ending alone does not make execution incomplete.
15. **AS15 — Runtime observation:** an optional `runtime_monitor_factory`
    receives the declared run name and returns Monitors for that run. These
    Monitors MUST be additive to authored monitor policy, MUST NOT enter the
    prepared identity, and MUST retain SPEC-MONITOR failure isolation.
16. **AS16 — Custody identity:** each run's declared provider-call custody mode
   is execution policy and MUST enter prepared identity. The concrete backend
   type and path are execution-host capabilities and MUST NOT enter portable
   prepared identity.
17. **AS17 — Custody receipt:** execution receipts MUST disclose required and
   effective provider-call custody. Known usage from committed provider
   responses MUST survive a downstream failure and MUST be deduplicated by
   `call_id` against usage already incorporated into canonical Records.
   Receipt usage and `inspect_provider_call_custody()` MUST preserve a Record's
   `known_cost_usd` when its total `cost` is unavailable. If any included cost
   is unavailable or provider custody reports an unknown outcome, aggregate
   `cost_usd` MUST be `null` and `known_cost_usd` MUST expose the accumulated
   known subtotal. Otherwise `cost_usd` remains the numeric accumulated cost.
   Per-Player amounts, calls, and tokens report known usage only; these are
   execution estimates, not reconciled provider billing. Receipt `tokens` uses
   the known token subtotal from distinct Record and journal calls per
   SPEC-RECORDER. Missing complete totals still permit a known input or output
   contribution. Historical Records remain readable without rewriting them.
   [Recording integrity](SPEC-RECORDING-INTEGRITY.md) defines separate
   call, token, price and delivery coverage; numeric subtotals do not certify totals.
18. **AS18 — Prepared Game provenance:** every Record emitted by a prepared
    Assembly MUST preserve the same Game implementation descriptor that entered
    that run's prepared identity. Unloading authored source modules between
    preparation and execution MUST NOT degrade known provenance to unresolved.
19. **AS19 — Durable terminal receipt:** before a successful
    `execute_prepared_assembly()` call returns, or an `AssemblyExecutionError`
    escapes, AgentDeck MUST atomically create `assembly-execution.json` in the
    supplied output root with the exact complete or best-available partial
    receipt. New executor receipts declare `schema_type="assembly_execution"`,
    `schema_version=1` and a non-empty `session_id` for every emitted run. Legacy
    unversioned representations are not implicitly relabeled during serialization.
    A pre-existing receipt MUST fail before Player construction rather
    than be overwritten. Downstream validation failure MUST NOT erase the
    Assembly-to-Record binding that execution already established.

## 5. Errors

The private [recording recovery extension](SPEC-RECORDING-RECOVERY.md) preserves
verified declared bytes in a separate source bundle without changing portable
plan identity. It also adds local attempt times/error-stage observations to run
receipts. It does not authorize runtime resume.

- Missing or invalid entrypoint: `ValueError` before preparation.
- Credential-like Player arguments: `ValueError` before preparation.
- Unsupported or non-JSON-describable configuration: `ValueError` naming the
  offending location.
- Prepared/current identity mismatch: `ValueError` before Player construction.
- Runtime, provider, or Record-count failure: raise `AssemblyExecutionError`
  chained from the original failure after preserving emitted Records and an
  incomplete `AssemblyExecution` receipt.

## 6. Security Boundary

Assembly entrypoints are executable Python supplied by a trusted caller. This
contract provides identity, deterministic preparation, and execution fidelity;
it is not a sandbox for hostile code. External-user execution requires a
separate process/capability boundary. No downstream wrapper may claim this
contract alone provides hostile-code isolation.

## 7. Testing

- Preparation describes asymmetric Players without instantiating them.
- Identical source prepares to the same identity.
- Source or artifact mutation is rejected before Player construction.
- Credential constructor arguments are rejected.
- Two heterogeneous Controllers execute and appear in canonical Records.
- Multiple runs with distinct Games/configurations execute under one plan.
- Missing Records or incomplete match counts fail explicitly.
- Record receipts preserve exact run, zero-based slot, effective seed, Match id,
  hash, and portable path; duplicate/missing slots fail.
- Injected partial failure returns an incomplete immutable receipt without
  losing already emitted Records.
- An unavailable or rejected handshake cannot satisfy completion through
  Record count alone. Known usage before that failure survives without
  duplicate counting; unknown total cost is not represented as zero.
- Runtime monitor injection observes exact run names, concurrent progress, and
  bounded live turns without changing `plan_sha256`, results, or Records.
- A Game class defined in the entrypoint retains its prepared class-source
  identity in emitted Records after the loader releases authored modules.
- Complete and partial Assembly executions durably preserve their exact receipt
  before returning control to downstream validation; an existing receipt is
  never overwritten.
- Nested mutation attempts cannot change a PreparedAssembly representation or
  leave changed content associated with its existing plan identity.

See `examples/prepared_assembly.py` for an asymmetric per-Player composition.

## 8. Non-Goals

- Research-question design or statistical inference.
- User approval, accounts, credits, or payment.
- A YAML registry for AgentDeck components.
- Provider credential storage.
- Isolation of hostile Python.
- A second orchestration lifecycle outside `AgentDeck.play`.

## 9. Rationale

AgentDeck already composes arbitrary components through its public Python API.
The missing capability is to preserve that composition across a prepare/approve/
execute boundary. A content-addressed Python entrypoint retains the full public
API without creating a parallel schema that must be extended whenever
AgentDeck gains a component.

## Execution continuation

`SPEC-EXECUTION-CONTINUATION` governs explicit selection of never-attempted
AssemblyRuns, durable dispatch markers, inactive-writer recovery, immutable
continuation receipts, and local admission claims. Default execution retains
its existing complete-selection behavior.
