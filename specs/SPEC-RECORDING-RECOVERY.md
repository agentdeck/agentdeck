# Recording recovery and declared source preservation

Version: 1.0.1. Approved recording recovery contract for the consolidated public release.
Complements SPEC-RECORDER, SPEC-PREPARATION-CONFIGURATION, SPEC-ASSEMBLY and
SPEC-PROVIDER-CALL-CUSTODY. This does not provide runtime resume or retry authority.

## Batch delivery and inspection

R1. Recorder MUST durably persist a minimal Batch at BATCH_START, update it when
Match starts/ends are delivered, and record observed BATCH_END with its failure
diagnostic when supplied. The Batch's lifecycle extension is versioned separately
from its compatible outer schema. Planned volume, starts observed by Recorder,
terminal Records referenced and returned results are distinct counts.

R2. Match references without final bytes remain mutable/unfinalized. After a
successful terminal Match write, Batch MUST pin its exact byte SHA-256 and size.
The flushed Match precedes the Batch reference. A write failure propagates via
existing recording health; it MUST NOT cause reexecution. Atomic replacement
and terminal-reference verification are part of current delivery health; a
consumer must not certify a known mismatch as complete delivery. Replacement
MUST flush file and directory where supported. A partially written update must
not replace an earlier valid snapshot with malformed JSON.

R3. Offline inspection verifies referenced bytes and reports fixed/available,
mutable, unavailable or integrity mismatch, never silently retargeting a path.
An unclosed Batch is inconclusive: it is not evidence of a running process,
failure, or permission to repeat calls. Historical files without the extension
remain recognizable as having unknown lifecycle/reference coverage.

R4. Counters are limited to delivered Recorder events. Parallel worker events
may be buffered; absence from Batch is not absence of execution. No second
execution engine or worker event platform is introduced. Session Batch identity
and the explicit prepared plan/run binding retain their existing authority.

## Operational chronology

R5. Each Session preparation envelope carries the report's observed wall-clock
timestamp outside portable plan/report hashes. Preserving the same observation again is
idempotent; a fresh inspection is a new observation. A caller may explicitly name
the earlier preparation it corrects; order alone never creates supersession or
changes the active plan. Earlier envelopes and their bytes remain preserved.

R6. Provider custody records observed timestamps for intent, dispatch, response
commit and error commit. They describe local transition observations before the
durable write, not provider receipt, server timing, or a distributed clock.
Dispatch without a terminal observation remains unknown. Legacy entries do not
gain synthetic times. Existing custody failure/no-retry rules remain in force.

R7. New Assembly run receipts record the attempt-start and receipt-observation
times plus the active executor stage when an error was observed (not a claim of
the deepest causal component). These times do not enter plan hashes
or imply that provider work ended when the local attempt failed. Preparation
failure remains in its report; activation and receipt pin the attempted plan.

## Declared material sources

R8. New preparation captures exact bytes of its entrypoint and explicitly
declared artifacts, including binary sources and file templates. The portable
plan manifest binds path, SHA-256 and size; a separate versioned source bundle
preserves matching content without changing the stable plan identity. Source
inspection verifies the embedded bytes without importing them or reading current
workspace paths. A legacy plan can identify a source while lacking its content.

This includes blocked preparation: readable entrypoint/declared inputs captured
before import MUST remain recoverable with that report even if import or static
configuration checks fail. Such evidence MUST NOT fabricate a valid PreparedAssembly
or plan hash. Capture scope and inputs that could not be read MUST be explicit;
no content is invented for missing files. Import failure retains the pre-import
disk snapshot, not an attestation of executed Python bytes. File templates not yet
discovered are outside that snapshot; completed composition inspection retains
its captured templates even when subsequent static checks reject the configuration.

R9. Session copies the plan and source bundle; A remains readable after
source correction B or deletion of the original workspace. Only declared sources
inside the existing Assembly root are captured. No scan of imports, credentials,
environment, .venv or unrelated files is permitted. Missing external dependencies
remain outside this preservation scope. Producer was already projected in block 2.

Prepared plan schema stays 1: `as_dict()` remains its stable identity projection.
`source_bundle()` separately exports schema 1, plan hash and per-file base64 bytes.
Session preparation and prepared envelopes (v2) name `source_package_path`, under
`prepared_sources/<plan_sha256>.json`. Available bytes are verified/written before
their envelope; an identity-only imported plan cannot supply absent bytes. Its
expected source path must be checked for availability and its manifest verified
against the selected plan, never replaced by the current workspace. Revalidation
may preserve bytes only when they match the original plan. Existing historical
files are not backfilled. `PreparedAssembly.from_dict(..., source_bundle=...)`
recomputes the selected plan hash and checks the binding;
`artifact.source_bytes()` verifies length/hash before return.
Hashes establish consistency, not source trust or bytes executed by Python.

A blocked report exports a separate `assembly_preparation_sources` bundle (schema 1)
bound to `report_sha256`, with per-file base64 bytes. Its Session envelope names
`preparation_sources/<report_sha256>.json` as `source_package_path`. The reader
recomputes the report hash and verifies bundle type, binding and exact input
manifest; byte inspection uses the same hash/size checks as valid plan sources.
Bytes stay outside portable report identity. Preservation MUST use the captured
snapshot, never reread changed workspace files. A storage failure propagates
without publishing a report reference that claims those bytes were preserved.
Historical reports without a bundle remain identity-only; no backfill or import.

## Acceptance

Kill an isolated process during a Match and inspect from a fresh process; require
the begun Batch, prior terminal Match hash, partial/unfinalized reference and no
fabricated closure/retry. Exercise serial and parallel delivery, early failures,
hash tampering, absent targets and an atomic write failure. Verify timestamped
dispatch left unknown, repeated versus fresh preparation observations, explicit
correction, and A/B sources (including binary/CRLF) recovered after workspace
deletion. Historical sources/times remain absent. No real provider call is needed.
Also reject A on import and on static configuration, correct to B, delete the
workspace and recover A's original binary/CRLF inputs. Exercise partial readability,
missing/foreign/corrupt bundles, mutation after capture but before preservation,
and source-bundle storage failure. Invalid A remains non-executable throughout.
