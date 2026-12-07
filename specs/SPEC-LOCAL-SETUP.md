# SPEC-LOCAL-SETUP: Local Runtime Preparation

> Status: Final
> Version: 0.4.1
> Last Updated: 2026-10-22
> Review State: Local AgentDeck runtime scope approved; platform acceptance remains separate
> Audience: local execution hosts, distribution maintainers, end users

## 1. Purpose

Prepare the programmable AgentDeck runtime on a user's computer without a
preinstalled Python, pip, uv, Node.js, npm, or Git. Native bootstrap scripts
expose the engine through the host's local terminal/file capabilities;
it does not add an execution service or change Game, Record, or Research semantics.

## 2. Terminology and architecture

- **Bootstrap root**: replaceable directory containing native setup scripts and pins.
- **Data root**: persistent user-owned location independent of the bootstrap directory.
- **Pin**: version, target, HTTPS URL, archive filename, SHA-256 digest distributed
  with the reviewed runtime distribution. A remote manifest is not a trust anchor.
- **Preparation**: discover target → select pin → verify download → inspect and
  extract into staging → validate bundled interpreter → activate installation.

Default data roots are `$XDG_DATA_HOME/agentdeck` or `~/.local/share/agentdeck`
on Linux, `~/Library/Application Support/AgentDeck` on macOS, and
`%LOCALAPPDATA%\AgentDeck` on Windows. `AGENTDECK_HOME` or an explicit bootstrap
data-directory argument may select another writable location. User workspaces
and Records remain separate from immutable runtime directories.
Downstream product identities do not rename AgentDeck imports, launchers,
environment variables, runtime assets, or existing data roots.

## 3. Interface and state

POSIX `packaging/bootstrap/setup.sh` and Windows `packaging/bootstrap/setup.ps1` prepare one exact
version, defaulting to the packaged `runtime-version.txt`. Both accept an
explicit version, data directory, pins file, and optional local archive for
offline/release-candidate installation. Preparation prints the absolute launcher
path only after successful validation. Target discovery is available without
installation. POSIX uses native shell, tar, hashing utilities, and curl or wget;
Windows uses PowerShell/.NET. Linux additionally requires `getconf` and glibc
2.28 or newer; musl is not a supported runtime target. Missing native facilities produce an actionable
error rather than installing unrelated package managers.

Pins use UTF-8 TSV with five fields: `version`, `target`, `url`, `sha256`,
`filename`. Blank lines and lines beginning with `#` are ignored. Target names
are `linux-x86_64-glibc`, `windows-x86_64`, `macos-arm64`.
The running process selects the target; WSL is Linux. Unsupported targets fail.
Pins MUST identify an exact asset under
`https://github.com/agentdeck/agentdeck/releases/download/`; download redirects
MUST retain HTTPS. Explicit local archives are checked against the same pins.

Runtime archives have their contents at the root and contain `python/`,
`VERSION`, `runtime-manifest.json`, and a platform launcher. Only regular files
and directories are allowed; links and special files are rejected. Archive
names are portable ASCII paths without whitespace, backslashes, empty, `.` or
`..` segments, absolute roots, drive prefixes, or platform-special names.
The Linux runtime contains case-distinct standard-library resources; WSL
preparation uses a Linux filesystem and rejects conflicting paths on a
case-insensitive Windows mount.

Completed installations live at `runtimes/<version>/<target>/`. A receipt binds
the installation to the selected pin. `current-runtime.txt` contains the last
successfully prepared runtime directory. A new version never removes prior
versions. There is no automatic uninstall or data migration.

## 4. Invariants

1. **LS1 Native Bootstrap**: preparation MUST NOT invoke global language runtimes
   or package managers. The private Python MUST remain available for new scripts.
2. **LS2 Pinned Integrity**: archive digest MUST equal the packaged pin before any
   archive member executes. Download failures MUST NOT create an installed state.
3. **LS3 Confined Extraction**: all archive entries MUST be checked before
   extraction; traversal, absolute paths, duplicate paths, links, special files,
   and ambiguous platform paths MUST fail without writing outside staging.
4. **LS4 Atomic Installation**: an incomplete candidate MUST NOT become current.
   Validation includes the embedded Python importing AgentDeck and its bundled
   provider SDKs, plus successful `doctor --json` validation of packaged specs.
   The receipt is written only after validation succeeds.
5. **LS5 Concurrency**: only one preparation may modify a version/target at once.
   Other sessions wait a bounded interval or fail explicitly. Stale locks are
   reported, not silently taken over.
6. **LS6 Reuse and Rollback**: successful reuse MUST avoid downloads. Failed
   preparation MUST preserve prior runtime directories, the active pointer,
   workspaces, and Records. Reuse MUST reject a receipt for a different pin.
7. **LS7 Persistent Data**: bootstrap refresh/removal MUST NOT remove the data root.
8. **LS8 Host Authority**: integrators MUST respect the host's permissions and sandbox;
   they MUST NOT disable security controls or claim that a venv is a sandbox.
   Conversational security and approval mechanisms belong to the host. Integrators
   MUST reuse authorization already given for the requested scope and MUST NOT
   impose additional consent, credential-origin vetoes, or fixed smoke/concurrency
   prerequisites. `SPEC-LOCAL-SAFETY` defines the credential and billing contract.
9. **LS9 Honest Capability**: no local executor means no execution. Integrators MUST
   report that limit and MUST NOT fabricate Matches or provider availability.
10. **LS10 Evidence and Billing**: credential-free mock demonstrations MUST
    remain available when requested. Paid runs require the user's own credentials
    and informed authorization. Prefer the host's credential facilities and do
    not solicit secrets in chat; a voluntarily supplied credential is subject
    to host controls, not an AgentDeck origin veto. Integrators MUST NOT disclose
    secrets in artifacts or infer API access from a host subscription.
    Record and Research artifacts retain their canonical contracts; setup does
    not impose a research workflow on execution, replay, or analysis requests.
11. **LS11 Distribution Honesty**: preparation contains no execution backend,
    credentials, or lifecycle hooks. Native platform support MUST be claimed
    only after actual validation. A build is not a public release.
12. **LS12 Preparation Only**: preparation MUST establish runtime readiness with
    interpreter and `doctor --json` checks. Preparation alone MUST NOT create
    Games, Studies, Matches, Records or Research artifacts. Callers may then
    perform the work authorized by their own host and user.
13. **LS13 One Canonical Revision**: the distribution MUST bind an exact runtime
    version to its archive pins. Runtime docs MUST match the installed code;
    bootstrap copies and downstream guidance MUST NOT replace the runtime's
    canonical README or specs. Changed documentation requires a new candidate.

## 5. Errors and recovery

Errors identify unsupported target, missing native facility, absent pin,
network failure, checksum mismatch, invalid archive, lock timeout, write denial,
invalid existing receipt, or interpreter validation failure. Diagnostics MUST
not include credential values. The host may retry a failed preparation after
fixing the reported cause; it MUST NOT override hashes or OS protections.
Interrupted staging directories and locks may require explicit inspection and
cleanup after confirming no installer remains active.

## 6. Distribution and integration boundary

The generic scripts and source pin templates live in `packaging/bootstrap/`.
A consumer may distribute these scripts with pins derived from actual runtime
manifests. The consumer owns its branding, plugin manifests, skills, host
onboarding and directory submissions; those are not AgentDeck interfaces.
Consumers use the installed README and relevant specs to learn AgentDeck's
capabilities. The full Python API and CLI remain available without a plugin.

Preparation is caller initiated and does not imply a host can run local tools.
The running executor determines the target; host support remains an observed
property. Building or validating a runtime never publishes it. Missing public
assets mean only a reviewed local archive can be used.

## 7. Testing

Map LS1–LS7 to process-level tests with a PATH containing native tools only,
paths with spaces/Unicode/metacharacters, interrupted/bad downloads, concurrent
setup, repeated setup, failed upgrades, hostile archives, and cache refresh.
Map LS8–LS12 to host integration validation and an observed local workflow. For a
setup-only request, verify runtime health and the absence of generated
experiment artifacts; do not assert a particular welcome wording. Separately
verify that an explicitly requested demonstration still produces real Records. Test
Windows/macOS on native hosts before advertising support; Linux simulation is
not equivalent. Test full runtime imports and a newly written Game independently
of bootstrap fixtures. Keep platform, commands, measured times, and artifacts.
Map LS13 to version and pin checks. Packaged-documentation checks belong to
`SPEC-DOCS`; downstream plugin identity checks belong to their owning product.

## 8. Examples

Developer verification with a local release candidate:

```sh
sh packaging/bootstrap/setup.sh --version 0.5.0 --archive /tmp/runtime.tar.gz \
  --pins /tmp/reviewed-pins.tsv --data-dir '/tmp/AgentDeck demo'
```

The agent invokes the returned launcher with `python ./new_game.py` to run code
written after installation, and uses the existing CLI for canonical artifacts.
The end user requests the workflow in natural language rather than typing these
developer commands.

## 9. Rationale and references

Native bootstrap solves the first-interpreter problem; reviewed pins separate
artifact integrity from mutable network metadata. Immutable version directories
make rollback explicit without rewriting user evidence. This applies the
composition and execution-truth principles in [SPEC.md](SPEC.md) §3.

- [SPEC-GAME](SPEC-GAME.md), [SPEC-RECORDER](SPEC-RECORDER.md),
  [SPEC-STUDY](SPEC-STUDY.md), [SPEC-EVIDENCE](SPEC-EVIDENCE.md).
- [SPEC-RUNTIME](SPEC-RUNTIME.md), [SPEC-DOCS](SPEC-DOCS.md).
