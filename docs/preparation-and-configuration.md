# Inspect, preserve, then execute

[Recording recovery](recording-recovery.md) covers timestamped preparation
observations, source bundles pinned to the portable plan, and partial Batch inspection.

`validate_assembly()` returns a report before any Player is constructed or any
Match starts. This is separate from Recorder: a blocked preparation still has a
useful artifact even when no Batch or Match exists.

```python
from agentdeck import SessionContext, validate_assembly, execute_prepared_assembly

# Starts the Session even if importing the Game/Assembly subsequently fails.
session = SessionContext.reserve("execution")
print(session.record_path)  # Exists now, before importing the Assembly.
report = validate_assembly("assembly.py", session=session)
for diagnostic in report.diagnostics:
    print(diagnostic.code, diagnostic.location, diagnostic.check_status,
          diagnostic.message)

if report.ready:
    prepared = report.prepared  # Inspect, retain, authorize downstream as needed.
    # Later, with authority to execute:
    result = execute_prepared_assembly("assembly.py", prepared,
                                      output_root="execution",
                                      sessions={"my-run": session})
```

`my-run` is the actual AssemblyRun name. The Session must live inside the execution
output root so existing receipts retain portable relative paths. For multiple
runs, pass one distinct Session per name; missing entries are reserved automatically
before source revalidation. AssemblyRun policy binds to each unstarted reservation
after successful revalidation. A Session created with `SessionContext.create(config)`
already has a fixed configuration, which must agree with the run. Session adoption
is exclusive: an active, closed or uncertain previously activated Session cannot be
used to start another AgentDeck instance.

The report contains input identities, available composition, resolved session
values, check coverage and the prepared plan when there are no static blockers.
`prepare_assembly(..., session=session)` is the convenience path that raises
`AssemblyPreparationError` with `.report` when blocked. An identical retry can
reuse the same reservation. A different preparation adds a preserved revision;
it never overwrites the first report. There is no implicit execution caused by
writing this file. Portable inspection without a Session is still supported, and
`output_path=...` can additionally export a report to an explicit immutable path.

The Session directory contains:

```text
session_<timestamp>_<suffix>/
  session.json                    # immutable identity and creation time
  preparation.json                # immutable FIRST report, not latest
  preparations/<hash>.json         # full Session envelopes for every report
  prepared/<plan_sha256>.json      # full requested plan copied before revalidation
  prepared_sources/<plan_sha256>.json  # declared bytes, when preserved; verify manifest
  preparation_sources/<report_sha256>.json # readable inputs of blocked preparation
  activation.json                 # adoption + policy + exact prepared-run binding
  closure.json                    # observed exit, when it happens
  logs/
  records/
    session_<timestamp>_<suffix>.json  # consolidated Session Record
    batch_*.json
    match_*.json
```

An envelope contains `session_id`, `run_name` (null for unassigned preparation)
and the full `report`. The report retains its own fingerprint and portable
PreparedAssembly. Session identity and paths are outside the bytes covered by
`plan_sha256`; there is no new Assembly UUID. Different Sessions can have different
envelopes with identical prepared content/hash. The `prepared/` copy also preserves
what was requested when revalidation instead sees changed or broken source.

Creating a Session does not create a Batch/Match. Those arise from `play()`. Multiple
calls on one AgentDeck instance produce multiple Batches in the same Session.
The Assembly executor currently uses one instance/Session per AssemblyRun. A Session
can end without reaching Player construction. Absence of `closure.json` means no
durable close was observed, not that work succeeded or can safely be retried.

## Reading the Session cycle

Use `session.read_record()` for a detached snapshot of the current disk Record.
The method serializes with updates on that context, verifies the Session identity
and propagates missing files, persistent
access errors and malformed JSON. Mutating the returned dictionary does not
change the Session. Its source is `session.record_path`, inside the same
`records/` directory as Batch
and Match Records. Its `schema_type="session"`, `schema_version="1.2"` format
contains the operational cycle even when no Match exists:

| Field | Meaning |
| --- | --- |
| `session_id` | Identity shared with Batch/Match/receipt; no new execution ID. |
| `producer.agentdeck` | Imported package version and verified Core checkout commit/dirty state at creation, or null checkout provenance. |
| `started_at` | Session reservation/creation, before preparation. |
| `activated_at` | AgentDeck facade adoption before Player construction; null until observed. |
| `ended_at` | Observed Session closure; null when unknown. |
| `status` | `open` or `closed`; open does not certify a live process. |
| `failed` | Null until closure; then exceptional/incomplete facade teardown, not Match success. |
| `activation` | Exact activated policy/mode and prepared plan/run binding, when applicable. |
| `preparations` | Paths and byte hashes of all preserved reports, including blocked/corrected versions. |
| `prepared_plans` | Paths, byte hashes and portable plan hashes of locally preserved plans. |
| `batches` | Begun Batch IDs; actual Batch Records establish results and Match references. |
| `sources` | Explicit paths and byte hashes for identity, activation and closure facts. |
| `revision`, `updated_at` | Projection version and write time; not a liveness heartbeat. |

All timestamps are UTC Unix seconds, directly usable for timeline ordering.
`ended_at - started_at` includes preparation and waiting by the caller;
`ended_at - activated_at` covers the adopted facade lifetime, also potentially
including waiting between plays. Neither measures provider latency or CPU time.
These differences require both endpoints; abrupt process death leaves the end
unknown. Wall-clock changes can affect differences; these are observed times,
not a monotonic performance measurement.

The Record updates by atomic replacement and stops changing after closure.
Atomic replacement preserves complete old/new bytes; it does not promise
uninterrupted access by the operating system. Windows can briefly deny a read
or replacement while another handle is open. Projection reads and replacement
of the same flushed bytes retry only Windows access/sharing denials, at most
six attempts with 155 ms of scheduled delays, plus filesystem latency. Persistent failures still raise;
invalid JSON is never retried, and no preparation or execution is repeated.
Consumers opening the raw path directly must apply their own bounded handling
of transient sharing denials. A failed read never falls back to cached state.
Use immutable plan/report references for earlier decisions; the active Session
Record path is a changing summary, not a pinned revision. The unchanged
`session.json`, `activation.json` and `closure.json` remain its source facts and
exclusive lifecycle markers. This avoids making the summary a competing authority.
Source facts are durable before the summary is published. Storage failure raises
an error and may leave an older complete summary alongside a newer fact; a later
operation cannot silently replace it with an apparently current incomplete summary.
Reconcile against the explicit facts; no automatic runtime resume is provided.
If replacement happened but its directory flush failed, the visible summary can
already be newer: persistence remains uncertain and the error is still surfaced.

Batch registration happens before BATCH_START and outside spectator error isolation.
A storage error prevents dispatch. A begun Batch ID does not promise that a
corresponding file has already been written: a crash or a custom/no Recorder can
leave the identity without a Batch Record. No file path is fabricated. Standalone
Console use can index Batches without observing facade activation or Session close.

Call `session.close()` to finish a preparation-only cycle deliberately. An activated
Session is closed by its AgentDeck context manager; callers should not close it
while the facade is running. Closing prevents further adoption/preparation. A
blocked preparation is a report outcome, not automatically the end of the Session.
Historical Sessions do not gain this Record through reading or directory setup.
Its absence is missing format coverage, not proof of age or failed execution.

`producer.agentdeck.version` is the imported package's declared version.
`source_checkout` records `commit`, `commit_source="git_repository"` and
`scope="agentdeck_source_checkout"` only when Git verifies the checkout containing
the imported Core sources. It is not the Game/caller repository or a claim about
the public upstream. `dirty` retains its repository-wide meaning, now explicit as
`dirty_scope="repository"`; `package_dirty` separately observes tracked/untracked
changes under `package_dirty_scope="src/agentdeck"`. A documentation-only change
can make the first true while the second is false. A status timeout nulls only
that observation, retaining the stable commit and the other status observation.

`installation` reads Git `vcs_info.commit_id` from installed `direct_url.json`
for distribution **`agentdeck-ai`**, after its file inventory binds it to the
imported `agentdeck/__init__.py`. It records `commit_source="installed_direct_url"`,
`assurance="installer_declared"`, distribution/version and `metadata_sha256` of
the exact metadata bytes. This works without a source checkout or Git executable.
It is the installer's declaration, not an attestation of currently installed code;
there is no fabricated `dirty=false`. URLs, requested refs, paths and credentials
are not persisted. Missing package inventory (including some editable installs)
means binding is unavailable; a shadowed unrelated distribution is not attributed.

`diagnostics` records a source, classified status and stable code. Missing Git,
timeout and metadata-read failures are `unavailable`; verified root/package
mismatch is `inconsistent`. A failed Git command alone does not prove a mismatch.
Changed HEAD is `changed`, retaining the before/after hashes without selecting a
stable commit. Non-VCS/index installs are `not_applicable`; other VCS types are
`unsupported`. Associated sources with differing commits or versions remain
visible with diagnostics; neither silently overwrites the other.

The producer object is captured once in `session.json` (identity schema v3) and
projected unchanged into Session Record v1.2, including after closure. Observation
failure does not block creation. Older identity v2 / Session Record v1.1 captured
only checkout provenance and do not promise installer coverage or diagnostics.

Commit plus `dirty=true` cannot reconstruct uncommitted code. These fields observe
the checkout at Session creation; they do not attest loaded bytecode, hot reload,
dependencies or later source changes. Older identity v1 / Session Record v1.0
remain without guaranteed producer coverage. No historical metadata is invented.

Local Git ancestry does not prove remote recoverability: an upstream ref can be
stale, the commit may live on a different ref, and access differs by reader. No
network query or `reachable_from_upstream` guarantee is added. A local-only commit
is still a valid observed identity, not inherently inconsistent evidence.

### Proposed embedded provenance for published packages

This Workbench increment observes source checkouts and installed VCS metadata.
Embedded package-build provenance is a separate next packaging extension,
not an implemented or published path.
The requested design is to embed build metadata in the wheel/sdist and preserve
both where the Session reads it and where the build obtained the commit:

- Live Core checkout: `source=git_repository`, observed Git commit and dirty state.
- Embedded build metadata: `source=package_build_metadata`, with original
  `commit_source=git_repository` or an explicitly declared build input.
- Direct VCS installation: installer-provided `direct_url.json` with Git `commit_id`,
  already supported after associating that distribution with the imported package.
- Unavailable: null commit/source, not a guessed hash based on version or cwd.

The standard `[project]` metadata table has no commit field; custom configuration
belongs under `[tool]`. A build can consume such configuration, but a normal wheel
does not need to include `pyproject.toml`. Prefer a generated package metadata file
over manually maintaining a hash in a tracked source file. The build must carry
the file into its wheel and source distribution; the runtime must read it without
requiring Git or the source checkout. Avoid self-referential/stale hashes.

Do not interpret ambient `GITHUB_SHA`, `CI_COMMIT_SHA` or similar variables as
Core identity at runtime: they may describe the consuming product. If an explicit
build input supplies a commit, preserve that as a declaration and record its
source. Conflicting sources must remain visible rather than being silently merged.
No build declaration alone is a cryptographic attestation. Acceptance of this
extension should build/install a package without `.git`, verify embedded metadata
and its origin, and test absent/conflicting metadata before publication.

References: [PyPA pyproject.toml](https://packaging.python.org/en/latest/specifications/pyproject-toml/),
[Setuptools package data](https://setuptools.pypa.io/en/latest/userguide/datafiles.html),
[PyPA direct installation origin](https://packaging.python.org/en/latest/specifications/recording-installed-packages/#the-direct-url-json-file).

To reopen a saved valid plan, load the envelope's `report["prepared"]` with
`PreparedAssembly.from_dict()`. Execution still reloads/revalidates the source
and checks the plan hash before constructing Players. This opens a portable plan
for a new Session; it does not resume a previous runtime or its in-flight calls.

## Integrating with a product

Never infer the attempted plan by choosing the newest preparation. In prepared
execution, the terminal Assembly receipt supplies `plan_sha256`, and each run
supplies `run_name` and `session_id` even when no Batch/Match was created. That
Session's `activation.json.preparation` pins the same hash/run and a relative
`path` to its preserved full plan. This binding is durable before constructing
the first Player. Historical files lacking it remain incomplete evidence; do not
backfill by recency. Direct activation has no fabricated prepared binding.

New terminal receipts declare `schema_type="assembly_execution"` and
`schema_version=1`; all emitted runs must have `session_id`, including a failure
with zero Records. New activation declares `schema_type="session_activation"`,
`schema_version=2` and `execution_mode` (`prepared` or `direct`). Prepared mode
requires its plan binding. These versions are independent per artifact: the
PreparedAssembly, Batch/Match and closure schemas are not upgraded along with
activation or receipt. Producer metadata independently uses Session identity v3
and Session Record v1.2.

For an audit, distinguish:

| Observed contract | Meaning of an absent Session/plan binding |
| --- | --- |
| Current receipt v1 or prepared activation v2 | Required evidence is missing; a contract violation. |
| Direct activation v2 | No prepared-plan binding is expected. |
| Untagged receipt or activation v1 | Coverage unspecified; cannot infer age or blame from absence alone. |
| Unrecognized version | Unsupported contract; do not interpret as legacy or valid current data. |

Preserved producer provenance may establish that an untagged artifact was created
before the requirement. File modification times, directory naming or merely
lacking `session_id` do not establish that. No historical files are rewritten.

The plan hash identifies what was prepared and requested for execution. The
calling application decides whether existing authorization covers a correction.
A new hash by itself neither grants permission nor requires another confirmation.
One downstream run may span several Core Sessions. Link the actual Sessions and
receipts, and document the reason for a correction explicitly. File order alone
cannot establish that reason or the meaning of a comparison.

## Session configuration and reuse

Treat `AgentDeckConfig` as input for a new Session. Set the policy before
creating the context. Changing the original settings later cannot change the
active turn limit, logging, conclusion policy or provider-call custody. Create
a new Session for different settings. Host monitors still receive notifications.

With `seed=None`, each new Session resolves its own seed. Inspect
`deck.session.seed` to save that value for reuse. Passing an explicit seed to
`play` overrides it for that Batch alone. Use integer seeds and counts. A
fractional number or a boolean cannot identify an integer seed or Match count.
The [release notes](releases/0.6.0.md) describe how to interpret older Records.

## What validation means

The same session/roster constraints run during preparation and direct Console
execution. All independently checkable conflicts in loaded runs are returned
together; constructor signatures are checked without invoking constructors.
If Python import or object construction prevents loading the Assembly, checks
that need that object remain `not_checked`.

`ready=true` means **no detected static blockers**, not successful execution.
Player construction, actual Game setup, state-dependent hooks, prompts and
provider acceptance still require runtime. Prepared Player kwargs are declared
arguments, not an assertion about every constructor default or SDK request.

For example, an overridden `get_player_order()` can return `None` to delegate
to Console. Preparation does not invoke it with invented Players. The report
marks it deferred. If it actually returns an order while non-default Console
ordering is configured, execution blocks before handshake, even if both orders
would match. The error includes both authorities, configured values and the two
ways to resolve the conflict. Provider-internal defaults cannot be certified.

## What a new Match Record carries

Prepared Batch and Match Records both expose `metadata.session_id`,
`metadata.plan_sha256`, and `metadata.run_name`. Direct play records its actual
Session without inventing a prepared-plan hash. This binding is scoped to the
executed Batch. Research APIs/schemas continue to use their existing source
references and hashes; they do not gain a forced single-Session identity.

`metadata.execution_configuration` is the versioned snapshot that Console
emits at Match start after component binding, before handshake. It includes:

- session policy, including defaults such as `max_turns`, concurrency, conclusion,
  fairness and provider-call custody;
- Game definition/configuration and implementation identity;
- resolved Player descriptors, including Controllers, Renderers and templates;
- effective seed, its known source, original roster indices in effective order
  and the authority that selected that order;
- for prepared execution, the exact `plan_sha256`, run name and declaration.

The snapshot is JSON with its own SHA-256; this identifies content, not its
scientific validity. Records remain standalone. Recorder persists the snapshot
it receives and projects the older Game/Player metadata fields from it. Replay
re-emits the preserved snapshot, including when its Match-start envelope comes
from Record metadata. Historical Records without this field are not filled with
current defaults.

Origins name the resolving objects and known selection decisions; they do not
guess whether a caller explicitly passed a constructor's default value. Output
paths, credentials and Monitor implementation state are not portable policy.
Custom components must describe their own configuration. Per-call SDK arguments
and subsequent prompts/decisions remain in interaction events and provider
custody, rather than being predicted in a static snapshot.

## Local demonstration

Run `python examples/preparation_report.py /tmp/hangman-preparation` to create
a preparation-only Session. Running with `--execute-local` starts another Session,
prepares and executes two deterministic local Hangman fixtures within that same
new Session. Inspect its receipt and Records. No participant
provider calls occur; these are fixtures, not observations of model behavior.

The work is governed by
[SPEC-PREPARATION-CONFIGURATION](../specs/SPEC-PREPARATION-CONFIGURATION.md).
