# Inspecting interrupted work and preserved sources

This is an offline evidence path. It does not resume Games, issue provider calls,
repair historical files or grant permission to repeat uncertain work.

## Batch lifecycle and exact Match references

```python
from agentdeck import Recorder
inspection = Recorder.inspect_batch("execution/session_example/records/batch_example.json")
print(inspection["status"])
for reference in inspection["references"]:
    print(reference["match_id"], reference["state"])
```

Inspection reads one complete on-disk Batch snapshot. On Windows, transient
access/sharing denials during a concurrent replacement receive at most six
attempts and 155 ms of scheduled delays, plus filesystem latency. Persistent errors and malformed JSON still
raise; this read never repairs files, returns a cached substitute or repeats
execution. Batch replacement uses the same bounded policy for installing its
already-flushed bytes.

New Batches are written when `BATCH_START` reaches the Recorder. They contain
`match_attempts` as starts are observed and `match_refs` after terminal Match bytes
are flushed. A terminal reference pins `record_sha256` and `size_bytes`.
`metadata.lifecycle` distinguishes an observed end from an open snapshot.

- `fixed_available`: the terminal reference resolves the exact hashed bytes.
- `mutable_path`: bytes exist, but no terminal hash was preserved.
- `unavailable`: the reference cannot currently be read within the Batch directory.
- `integrity_mismatch`: bytes differ from the pinned hash/size.

`inconclusive` means no Batch end was observed, not that a process is still alive
or that restarting is safe. `legacy_coverage_unknown` identifies historical or
unsupported lifecycle coverage. A closed Batch does not imply every Match won,
every provider call succeeded or all files remain available; inspect those facts
separately. Hashes establish byte consistency, not scientific support or authorship.

Planned Matches, starts observed, terminal references and returned results are
separate counts. In parallel execution, workers buffer events; the Recorder's
counts can lag actual work. `provider_calls/`, when durable custody was enabled,
provides another source of evidence. Do not turn a zero observed count into a
claim that workers made no calls.

## Preserving and reading the sources of a plan

`PreparedAssembly.as_dict()` remains the stable portable identity projection.
Its artifact manifest identifies path, size and SHA-256. Material captured during
preparation can separately be exported with `prepared.source_bundle()`.

For preparation owned by a Session, the service writes:

```text
preparations/<observation-hash>.json  # report + observation time + source_package_path
prepared/<plan-sha256>.json         # requested plan + source_package_path
prepared_sources/<plan-sha256>.json # verified declared source bytes, when available
preparation_sources/<report-sha256>.json # observed inputs when preparation was blocked
```

The source bundle includes base64 bytes, preserving binary data and original CRLF.
Only the entrypoint, explicitly declared artifacts and the public file-template
inputs are included. Imports, environment, installed dependencies and arbitrary
files are not inventoried. Complete source retention does not reproduce provider
responses or prove which Python bytes executed.

```python
import json
from pathlib import Path
from agentdeck.core.assembly import PreparedAssembly

session = Path("execution/session_example")
envelope = json.loads((session / "prepared/PLAN_HASH.json").read_bytes())
# Missing source_package_path or file means unavailable, not a workspace fallback.
bundle = json.loads((session / envelope["source_package_path"]).read_bytes())
plan = PreparedAssembly.from_dict(envelope["prepared"], source_bundle=bundle)
for artifact in plan.artifacts:
    print(artifact.inspect_source())
    original_bytes = artifact.source_bytes()  # verifies hash/size; never imports code
```

The reader recomputes the selected plan hash. The bundle's schema, plan hash and
manifest must match that plan; each
source's bytes must match its manifest. A bundle from B cannot stand in for A.
The same bundle can accompany a plan outside the original Session. Export both;
exporting `as_dict()` alone exports identity, not retained content.

An imported historical plan without a bundle retains its identity. Its expected
source path may be absent. If explicitly executed, normal preparation can capture
sources only after exact plan revalidation; a changed source still blocks before
Player construction. This is not backfilling old Session files.

## When preparation failed before yielding a plan

A blocked report has `prepared: null`. Its observed sources still belong to that
inspection: correcting the workspace does not replace them. The Session stores a
report-bound source bundle under `preparation_sources/`; it has no `plan_sha256`
and grants no ability or permission to execute. Read it without importing anything:

```python
from agentdeck.core.assembly import PreparationReport

envelope = json.loads((session / "preparations/OBSERVATION_HASH.json").read_bytes())
bundle = json.loads((session / envelope["source_package_path"]).read_bytes())
for artifact in PreparationReport.read_sources(envelope["report"], source_bundle=bundle):
    print(artifact.inspect_source())
    original_bytes = artifact.source_bytes()
```

Import failures retain readable entrypoint/explicit inputs from the disk snapshot
before import. `inputs.source_capture` names that scope and inputs that were
unavailable or rejected; readable siblings are retained even if another input
was missing. A file template not yet discovered is not covered. When composition
loaded but static configuration failed, its captured file templates are retained
too. None of these observations attests the bytes executed by Python.

The reader recomputes the report hash and verifies type, binding and exact
manifest before making bytes available for hash/size verification. For a legacy
report or missing bundle, omit `source_bundle`: its known artifact identities
report `unavailable`, even if the workspace still exists. An empty manifest is
not a claim that every requested input was readable; inspect `source_capture`.

Outside a Session, `validate_assembly(..., output_path=...)` still writes only
the portable report. To export its material, also retain `report.source_bundle()`
(and use `PreparationReport.read_sources`); the report JSON alone does not retain
bytes. Session persistence performs that export automatically. It verifies/writes
the captured bytes before referencing the bundle and propagates storage failure.
It never recaptures a later revision to make an old report look recoverable.

## Chronology and corrections

Session preparation envelope v2 records `observed_at` from `PreparationReport`,
outside `report_sha256` and `plan_sha256`. Re-preserving the same report object is
idempotent; calling `validate_assembly()` again is a fresh observation even if the
portable report is identical. To explicitly record a correction:

```python
first = session_context.preserve_preparation(report_a)
second = session_context.preserve_preparation(report_b, supersedes=first)
```

`supersedes` verifies the earlier registered envelope and its bytes. It does not
change activation or transfer approval to B. `preparation.json` remains the first
observation. Use activation/receipt bindings to find the attempted plan; never
select a preparation by recency.

Assembly run receipts include `attempt_started_at`, `receipt_observed_at`, and,
when failing, `error_stage`: the active executor operation when the error was
observed, not a diagnosis of the deepest cause. Provider journals in schema 0.2
add local `observed_times` for intent, dispatch, response commit and error commit.
They use Unix wall-clock seconds observed before persistence, not server clocks,
provider-reported timing or a cross-host order. Clock adjustments can affect order.
A dispatch with no terminal observation stays unknown. Historical timestamps are
not fabricated.

Recording failures remain separate from execution outcomes and Session closure.
`results.recording_health` and Assembly partial receipts report incomplete delivery;
there is no automatic reexecution to repair it.

Contract: [SPEC-RECORDING-RECOVERY](../specs/SPEC-RECORDING-RECOVERY.md).
