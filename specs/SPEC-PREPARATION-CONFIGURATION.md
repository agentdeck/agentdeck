# SPEC-PREPARATION-CONFIGURATION v0.3.3

Status: Approved for the consolidated public release. The maintainer authorized
this prepare/validate/preserve contract. This extends SPEC-ASSEMBLY,
SPEC-CONSOLE and SPEC-RECORDER.

## 1. Purpose and boundaries

The additive selected-composition, preserved file-template and Session-producer
projection contract is defined in
[SPEC-COMPOSITION-PROVENANCE](SPEC-COMPOSITION-PROVENANCE.md).

Preserve what a caller could validate **before** `play()`, then preserve what
Console actually resolved for each Match. Preparation is not a Batch or Match
Record, an execution, an authorization, or a guarantee about provider behavior.
There is no new engine, storage service, or Research dependency.

## 2. Public preparation contract

```python
validate_assembly(entrypoint, *, artifacts=(), output_path=None, session=None) -> PreparationReport
prepare_assembly(entrypoint, *, artifacts=(), output_path=None, session=None) -> PreparedAssembly
```

`PreparationReport` exposes `prepared` (optional PreparedAssembly), `diagnostics`,
`ready`, and `as_dict()`. `AssemblyPreparationError(ValueError)` exposes `report`.
Each diagnostic has `code`, `severity` (`error`, `warning`, `info`), `location`,
`message`, and `check_status` (`failed`, `passed`, `deferred`, `not_checked`).

- **PC01**: Neither preparation API constructs Players (`PlayerFactory.create()`), invokes ordering
  hooks with surrogate Players, creates Batch/Match Records, nor calls providers.
  A caller can reserve a Session before loading even an invalid entrypoint and
  pass it to preparation. Portable inspection without a Session remains valid.
  Entrypoints remain trusted executable Python; this is not a sandbox promise.
- **PC02**: Validation collects independent checkable errors across all loaded
  runs, including roster-dependent session rules and constructor signatures.
  An import/constructor failure may prevent assembling the object; preserve that
  failure and identify downstream checks as not checked, not as passed.
- **PC03**: Custom ordering hooks, Game setup/state validity, Player construction,
  dynamic prompts, provider acceptance, and hidden provider defaults are not
  certified by static validation. Declare these limits. An override returning
  `None` delegates to Console and MUST NOT be classified as an ordering conflict
  merely because the hook exists. Do not execute arbitrary hooks to predict the
  first or subsequent prompts. `ready` means no detected static blockers.
- **PC04**: Optional `output_path` writes a versioned, self-contained report,
  including available source identities, configuration description, diagnostics,
  and the PreparedAssembly when statically ready. A blocked preparation is also
  durable. The file is immutable: exact retries are idempotent; different bytes
  at an occupied path are rejected. Durability precedes return or raising the
  preparation error. Failed persistence is an error, never claimed success.
- **PC05**: `prepare_assembly` uses the same validation and raises a structured
  error on blockers. Existing callers without `output_path` still receive a
  PreparedAssembly. Existing prepared-plan identity/schema remains compatible;
  the validation report has its own version/hash. Report fingerprints prove
  identity, not correctness. Execution revalidates before creating Players.
- **PC06**: Report the resolved session defaults as values from the session
  object, but do not invent whether the caller explicitly passed a default.
  PlayerFactory kwargs remain declarations; constructor/provider defaults not
  resolved without construction remain explicitly outside that description.

## 3. Runtime resolution and Records

- **PC07**: Console uses the same static session/roster validation, plus its
  existing dynamic ordering check. If Game returns an order and non-default
  Console ordering policy is configured, block even if the orders would agree.
  The error names both authorities, offending values and concrete alternatives;
  never silently choose one. Existing `None` delegation remains valid.
- **PC08**: After component binding and ordering resolution, before handshake,
  Console emits a detached, versioned `execution_configuration` in MATCH_START.
  It contains the session policy (including defaults), Game descriptor/version,
  resolved Player descriptors, ordering resolution and effective Match seed.
  Seed origin distinguishes an explicit play seed, session seed or generated
  seed when the runtime knows it; unavailable origins stay unknown. Static
  ordering does not assert the first actor of an arbitrary Game mechanic.
- **PC09**: For prepared execution this snapshot additionally binds the exact
  prepared plan hash, run name and declaration. Direct `play()` is supported
  with no fabricated preparation. The snapshot describes match-start state;
  later dynamic decisions, prompts and SDK arguments remain per-interaction
  facts. It does not certify arbitrary undescribed custom state or server-side
  provider internals. Host paths and credentials are not configuration evidence.
- **PC10**: Recorder persists Console's snapshot unchanged in Match metadata,
  instead of resolving a second competing snapshot. Existing Game/Player
  metadata fields project that snapshot. Live and replay carry the same object;
  every Match Record is independently readable without a preparation sidecar.
  The optional versioned metadata is additive to schema 2.0. Old Records lacking
  it stay unchanged; no current defaults or origin are backfilled on load.
- **PC11**: A preparation file survives a later execution failure. Failure
  during Player construction also yields the existing partial Assembly receipt
  (zero Records when none started), without manufacturing a Match envelope.

## 4. Session-owned preparation

The [recording recovery extension](SPEC-RECORDING-RECOVERY.md) defines Session
preparation envelope v2: observation time outside portable hashes, idempotence of
the same observation, and optional explicit `supersedes` with verified prior bytes.
A fresh validation is a new observation even when it produces the same plan.

- **PC12**: `SessionContext.reserve(run_dir)` durably creates a Session identity
  and directories before configuration loading, Player construction or `play()`.
  `session.json` contains identity and creation time, not a promise that a Console
  or Match started. Reservation is the beginning of a cycle that may never reach
  execution. `AgentDeck(session=context)` adopts that identity exactly once;
  multiple `play()` calls on the same AgentDeck are multiple Batches in that
  Session. A used Session cannot be adopted by another instance, even after close.
- **PC13**: Preparation with `session=context` automatically writes a full report
  in a Session envelope (`session_id`, optional `run_name`, `report`). The first
  `preparation.json` is immutable; all reports also live under content-addressed
  `preparations/`. A correction adds a file; no mutable `latest` reference replaces
  the original. Each Session receives its own full local copy. Neither Session
  identity, host paths nor envelopes enter `plan_sha256`. No new Assembly UUID.
- **PC14**: `execute_prepared_assembly(..., sessions={run_name: context})` can reuse
  reservations. Otherwise it reserves one Session per declared AssemblyRun
  automatically, before source revalidation. Invalid/revised source reports are
  retained there before failure. Runtime configuration binds to a reservation
  only after successful revalidation; a context created with an already fixed
  configuration must agree with the run's configuration. Execution starts the
  AgentDeck using that context before constructing Players. A preparation-only
  or Player-construction failure therefore leaves a Session without fake Records.
  Supplied contexts must be distinct, unused, and inside `output_root`, so receipts
  keep their existing relative-path contract. Unstarted runs remain reservations.
- **PC15**: A Session stores immutable `activation.json` at adoption, with resolved
  policy, then `closure.json` on normal context exit (including an exception).
  Prepared activation additionally pins `preparation.plan_sha256`, `run_name`
  and the Session-relative path to the preserved requested plan, before Player
  construction. Every emitted AssemblyRun receipt identifies `session_id`, even
  with zero Records. This explicitly joins the terminal receipt's plan/run to
  the activated Session without selecting a preparation by timestamp or filename.
  Direct activation has no invented prepared binding. Historical activation and
  receipt files are not backfilled; missing links remain missing evidence.
  New activations use `schema_type="session_activation"`, `schema_version=2`
  and `execution_mode="prepared"|"direct"`. Prepared mode requires the explicit
  preparation binding; direct mode must not invent it. New executor receipts use
  `schema_type="assembly_execution"`, `schema_version=1`, requiring a non-empty
  `session_id` on every emitted run. These are per-artifact contract versions,
  independent of PreparedAssembly/Record schemas and `plan_sha256`.
  Untagged receipts and v1 activations have unspecified binding coverage unless
  independently preserved producer provenance establishes their contract. Missing
  markers alone do not prove age; missing required fields in a declared current
  contract are violations, not automatic legacy. Unsupported versions remain
  unsupported. No timestamp/path heuristic or retrospective marker insertion.
  Absence of closure means no durable closure was observed, not success/failure
  inference. This is not crash recovery or permission to retry provider calls.
- **PC16**: Prepared BATCH_START and MATCH_START/Record metadata expose
  `plan_sha256` and `run_name`, alongside existing `session_id`. Binding is scoped
  to the executed Batch; direct `play()` must not inherit an earlier plan. Snapshot
  `execution_configuration.preparation` remains the full prepared declaration.
  Additive fields do not fabricate identity in direct/historical Records. Research
  contracts and schemas stay unchanged; their existing tests remain regression
  coverage, and Research continues to reference actual source Record hashes.

### Consolidated Session Record

The approved Session Record consolidates the operational cycle without replacing
the portable prepared plan.

- **PC17**: New `SessionContext.create/reserve` writes
  `records/<session_id>.json` immediately (`session_id` already starts with
  `session_`). `SessionContext.record_path` exposes that path. The Record uses
  `schema_type="session"`, `schema_version="1.2"`, `session_id`, `started_at`,
  `activated_at`, `ended_at`, `status`, `failed`, `activation`, `preparations`,
  `prepared_plans`, `batches`, `sources`, `revision` and `updated_at`.
  Times are UTC Unix seconds. `started_at` is reservation/creation, before
  preparation; `activated_at` is facade adoption before Player construction;
  `ended_at` is observed Session closure. Unknown times and failure outcome are
  null. `status="open"` means closure has not been projected, not proof that a
  process is alive; `status="closed"` requires observed closure. `failed`
  describes exceptional/incomplete facade teardown, not the success of every
  Match or the scientific validity of a result. Total elapsed time includes
  preparation and caller waiting; it is not provider latency or CPU time.
- **PC18**: The Session Record is an atomically replaced, revision-numbered
  projection while open, finalized on explicit/context-managed closure. It is
  not an immutable citation of earlier preparation. Immutable `session.json`,
  `activation.json`, `closure.json`, reports and plans remain the source facts;
  `sources` and preparation/plan references identify their paths and byte hashes.
  Facts are written before the projection. A write failure is surfaced and can
  leave a prior complete projection plus a newer fact, never a half JSON or an
  invented closure. Consumers reconcile against those explicit facts if needed;
  `updated_at` is not a liveness lease. No automatic disk-history reconstruction,
  historical backfill, cross-process writer/resume or implicit execution retry.
  `SessionContext.read_record()` reads a detached snapshot of this on-disk
  projection, serializes with updates owned by that context, and checks its
  Session identity. Atomicity guarantees complete
  old/new bytes, not uninterrupted filesystem access. On Windows, projection
  reads and installation of the same flushed bytes retry EACCES/EPERM at most
  six attempts with 155 ms of scheduled delays, plus filesystem latency. Persistent access errors and all
  other storage errors propagate; malformed JSON is never retried. Raw-path
  consumers must handle their own transient sharing denials. This policy never
  repeats preparation, provider calls or gameplay and never returns cached
  state as if it were a successful disk read.
- **PC19**: Successful preparation/plan preservation updates the Record's
  references idempotently, including blocked reports and all corrections.
  `activation` projects the exact activated policy/mode and prepared binding,
  never the newest report/plan. The binding is durable in both activation and
  Session Record before Player construction. A failure updating the projection
  blocks construction. Closing a preparation-only Session is supported and
  prevents further adoption or preparation through that context. After closure
  its Record and historical preparations stay unchanged.
- **PC20**: Console registers each Batch identity in the Session Record before
  dispatching BATCH_START, outside fallible spectator callbacks. `batches` is an
  index of begun Batch IDs, not a promise of completed/persisted Batch Records;
  actual Batch/Match Records retain their own contracts. Custom/no Recorder does
  not fabricate file paths. Multiple direct plays accumulate IDs; pre-Batch
  failure leaves the list empty. Storage failure in this registration blocks
  dispatch. Standalone Console use does not invent facade activation/closure.
  Session Record timestamps, revision and references do not enter plan hashes.
  Session ownership remains exclusive; concurrent calls on one context serialize
  projection updates. Existing Batch/Match and Research schemas remain unchanged.
- **PC21**: At new Session creation, capture `producer.agentdeck` with the imported
  package's declared `version`, `source_checkout`, `installation` and `diagnostics`.
  A verified checkout preserves its `commit`, `commit_source="git_repository"`,
  and `scope="agentdeck_source_checkout"`. Keep the existing repository-wide
  `dirty` meaning explicit as `dirty_scope="repository"`; separately observe
  `package_dirty` scoped to `src/agentdeck` (tracked and untracked changes).
  Either status query can fail independently: retain a verified stable commit,
  null only that unknown status and record its diagnostic. Git probes remain
  bounded (two seconds per command); no new runtime configuration knob.
  Never use the caller's current-directory repository as Core provenance.
  A wheel has no live checkout, but may have installer provenance (PC22).
  Diagnostic entries contain `source`, `status`, `code` and optional bounded
  detail such as the query stage or observed commit hashes. Status distinguishes
  `not_applicable`, `unavailable`, `unsupported`, `inconsistent`, and `changed`.
  Missing Git/timeout is unavailable; verified root mismatch or absence of the
  package in HEAD is inconsistent; changed HEAD preserves both observed hashes
  as a changed capture, without selecting one as stable provenance. Git errors
  alone do not establish a contradiction or malicious modification.
  Observation failure must not prevent a Session. Do not expose absolute source
  paths, raw Git errors, remote URLs or credentials. This observes checkout state,
  not loaded bytecode, dependency identity, reproducibility or remote availability.
  Persist this captured value once in new `session.json` identities
  (`schema_type="session_identity"`, `schema_version=3`) and project it unchanged
  into the Session Record, including after activation/closure. Old identity v1 and
  Session Record v1.0 have unspecified producer coverage. Identity v2 / Session
  Record v1.1 do not promise installer provenance or classified diagnostics.
  None are backfilled or retrospectively treated as violating the new contract.
  Producer/schema metadata remains outside `plan_sha256`.
- **PC22**: Read existing installer `direct_url.json` from distribution
  `agentdeck-ai`, after its installed-file inventory associates it with the
  imported `agentdeck/__init__.py`. A same-name shadowed distribution or missing
  inventory is insufficient; preserve a binding diagnostic, not its commit.
  For a valid Git VCS declaration, `installation` retains `commit`,
  `commit_source="installed_direct_url"`, `assurance="installer_declared"`,
  distribution version and the metadata's byte hash, without persisting URL,
  requested ref, local path or credentials. It does not assert `dirty=false` or
  certify currently installed bytes. Package version disagreement, malformed
  metadata and differing associated Git/installer commits remain diagnostic
  evidence; do not silently merge or choose between the two sources. Ordinary
  index, directory/editable or archive installs may have no VCS commit. Missing
  provenance stays null, with its observed reason; unsupported VCS stays unsupported.
  Capture is offline. Embedding build metadata remains a separate packaging task;
  neither installer/build declarations nor checkout observation are attestations.

## 5. Acceptance

1. Prepare and persist valid and blocked assemblies without Players, calls, or
   `play()`; report multiple independently checkable errors in one response.
2. Constructor/import failure is preserved with partial check coverage. Immutable
   report write accepts identical retry and refuses different content.
3. Custom order conflicts still block with actionable structured diagnostics;
   overriding a hook to return None still delegates. No fake prompt preview.
4. Execute prepared and direct runs, serial and parallel; inspect portable
   configuration defaults, exact plan binding, actual ordering and components.
5. Observe identical snapshot through live events, standalone Record and replay;
   loading historical Records does not add a snapshot. Runtime snapshot is
   captured once; mutation after capture cannot rewrite it.
6. Source change is rejected before construction; existing prepared identities,
   receipt behavior and full offline regression suite remain valid.
7. Reserve before import; preserve blocked preparation, then corrected preparation
   without changing the original bytes; execute using that exact Session identity.
8. Multiple Sessions of the same plan have distinct IDs and byte-equivalent plan
   content/hash. Multi-run Assemblies copy the full plan into each Session.
9. Batch/Match provenance agrees for serial and parallel prepared execution. Direct
   multi-batch play shares a Session and never invents a plan hash. Used/mismatched
   reservations are rejected before Players; missing closure remains distinguishable.
10. Preserve preparations A/B inside one Session, execute B and fail constructing
    a Player before any Batch. The partial receipt resolves that Session directly;
    activation resolves B and its full preserved plan. A remains the first report.
    These hashes describe preparation/execution, not human approval. This Core
    acceptance verifies operational identity only; product authorization rules
    and their normative source belong to the consuming product. Core preserves
    operational identity without adding a second product approval policy.
11. Complete and partial executor receipts declare the current receipt schema.
    A current receipt cannot be serialized with a run missing `session_id`.
    Direct and prepared activation declare their modes. Existing unversioned
    payloads are not silently upgraded by reserializing legacy in-memory receipts.
12. Read a Session Record immediately after reservation, after blocked/corrected
    preparation, during activated Player construction and after closure. Check
    exact times, source byte hashes, explicit B binding despite newer unused C,
    null unknowns, all preserved revisions and unchanged portable plan identity.
13. Verify multi-Batch direct and serial/parallel prepared Session indexes against
    actual Batch/Match IDs; pre-Batch failure never invents a Batch. Closing an
    unused reservation prevents adoption and further writes. Abrupt process exit
    leaves no invented end time and cannot be adopted as a resumable execution.
14. Inject atomic replacement failures during preparation, activation and closure;
    prior Record bytes remain readable, newer facts survive, construction does
    not proceed on failed activation, and explicit persistence errors propagate.
    Concurrent updates on one context preserve all references; readers observe
    complete old/new JSON. Existing artifacts are not rewritten or backfilled.
15. Verify imported-package version and Core checkout provenance when the process
    works inside a different Git repository. Verify clean/dirty source checkout,
    a wheel inside a caller's Git tree, unavailable Git and timeout. Unknown stays
    null, creation still works, and captured producer data does not change later.
16. Distinguish missing Git, verified root/package mismatch and changed HEAD.
    Dirty-query timeouts preserve a stable commit; docs-only changes can make
    repository dirty while package clean. Observe package edits/untracked files.
17. Exercise valid Git direct-install metadata without a checkout/Git, ordinary
    wheel/editable/no-metadata installations, a shadowed distribution, malformed
    hashes/JSON, unsupported VCS and disagreeing sources/versions. No sensitive
    URL/path/exception text leaks. Install the current Core from a local Git URL
    in isolation and verify a Session records the installer's exact commit.

## 6. Deliberate limits

No static verifier for arbitrary Python. No speculative ordering-authority API.
No provider capability database added here. No migration of historical Records.
No product-specific policy or participant-run authority is added. Later extensions
can expand check coverage without changing the meaning of checks already recorded.
