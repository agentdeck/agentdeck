# SPEC-DOCS v0.1.1

> Status: Final
> Version: 0.1.1
> Last Updated: 2026-12-05
> Implementation: Packaged documentation and local discovery
> Review State: approved
> Audience: Game authors, agents, distribution maintainers

## 1. Purpose

Allow callers to discover the contracts and runnable examples matching their
installed AgentDeck library, without a repository checkout or network access.
The Python library remains the programmable authority for execution; discovering
documentation MUST NOT construct Players, execute example code, or call providers.

## 2. Scope & Philosophy Alignment

This component distributes and locates documentation. It preserves the single
canonical source in repository `specs/`, composition and separation in `SPEC.md`
§3, and the execution/Research boundary in `SPEC-RECORDER`, `SPEC-STUDY`,
`SPEC-MEASURE`, `SPEC-EVIDENCE`, and `SPEC-FINDING`. The existing Study command
contract remains governed by `SPEC-STUDY-CLI`.

## 3. Responsibilities

- Include every canonical Markdown file under `specs/`, including `SPEC.md`,
  `GUIDELINES.md`, and `_template.md`, in wheel and sdist builds.
- Exclude `specs/drafts/` because drafts are unapproved, and
  `SPECS_BUNDLE.md` because it duplicates generated content. These exclusions
  MUST NOT remove an independently maintained canonical specification.
- Distribute compact examples for mock execution, Game creation, replay,
  Assembly, and Research. Historical Records and viewer assets are not required
  documentation resources and MUST NOT be pulled into the package by this feature.
- Include the root `README.md`, `docs/README.md`, `docs/research-arc.md`,
  `docs/local-first.md`, preparation/configuration, recording recovery, TypeSafe,
  checkpoint/continuation, current release/migration notes, and `CONTRIBUTING.md`
  as discoverable guides. They retain
  their repository source paths and exact bytes; no separate rewritten quickstart
  becomes authoritative. The root README is the installed agent's starting guide.
- Discover and export installed documents through Python resources and an additive
  CLI. Exported Python is readable source; export never executes it.

## 4. Index Contract

`documentation-index.json` has `schema_version: 1`, `package_version`,
`source_commit` (full Git commit or null when unavailable), `source_dirty`,
`manifest_sha256`, and `documents`.

Each document contains `kind` (`specs`, `examples`, or `guides`), `name` (relative
to that kind), `path` (relative to the package), `source_path` (relative to the
canonical repository), `title`, `purpose`, `version` (or null),
`canonical` (repository source reference), `size_bytes`, and `sha256` of its
exact bytes. Documents are sorted by kind and name. The manifest hash is SHA-256
of UTF-8 JSON with sorted keys, compact separators, and `ensure_ascii=False`,
omitting only `manifest_sha256` itself. Indexes contain no timestamps.

Guides retain repository-relative names, such as `README.md` and
`docs/research-arc.md`, under resource paths `guides/<name>`. Agents resolve
references through the index's kind/name/source_path rather than assuming a
source checkout exists. Guide links to optional repository assets do not imply
those assets are installed.

A source distribution MUST retain the original source commit and dirty state
when a wheel is rebuilt without Git metadata. Unknown provenance MUST remain
explicit; a build MUST NOT invent a release identity. A candidate built with
uncommitted changes MUST report that state. The package version MUST match the
installed Python library version.

## 5. Public API

`agentdeck.documentation` exposes:

```python
get_index() -> dict
list_documents(*, kind="specs", query=None) -> list[dict]
read_document(name, *, kind="specs") -> str
export_documents(destination) -> pathlib.Path
verify_documents() -> dict
doctor() -> dict
```

- Discovery uses installed resources, with a canonical-source fallback for an
  editable/source checkout. Callers MUST NOT need to infer `site-packages` paths.
- Search matches document names, titles, and purposes case-insensitively.
- Reads accept exact indexed names and verify their hashes before returning UTF-8.
- Export writes all indexed specs, examples, guides, and the index into a new directory.
  It refuses an existing destination, unsafe paths, and corrupt resources.
- Verification reports `ok`, document count, and diagnostics for absent,
  mismatched, or unsafe resources and index integrity failures.
- Doctor reports library/Python/platform identity, documentation integrity and
  manifest hash, and availability of the OpenAI, Anthropic, Google GenAI, Ollama,
  and TypeSafe SDKs.
  It MUST NOT read or print credential values, call providers, or promise a
  working provider account merely because its SDK is installed.

The CLI provides:

```text
agentdeck docs list [--kind specs|examples|guides] [--query TEXT] [--json]
agentdeck docs show NAME [--kind specs|examples|guides] [--json]
agentdeck docs export DESTINATION [--json]
agentdeck doctor [--json]
```

JSON results use `schema_version`, `command`, `ok`, `data`, and `diagnostics`.
Success exits 0; invalid/missing documents, corrupt resources, or failed exports
exit 2; doctor exits 2 when documentation integrity fails. These commands do not
change the Study CLI envelope or exit codes.

## 6. Invariants & Guarantees

- **DOC1 — Single source:** installed specs match canonical source bytes exactly;
  no manually maintained second copy is authoritative.
- **DOC2 — Build parity:** wheel, sdist, and a wheel rebuilt from sdist carry the
  same versioned documentation and provenance for a given source tree.
- **DOC3 — Offline discovery:** index, reads, export, and doctor work outside the
  repository without network access or provider credentials.
- **DOC4 — Integrity:** document and manifest digests expose content drift; reads
  and export fail before returning corrupt content or executing anything.
- **DOC5 — Bounded output:** discovery lists summaries; full contents are returned
  only for an explicit document request or filesystem export.
- **DOC6 — Safe paths:** resource names are relative POSIX paths without empty,
  dot, traversal, backslash, drive-prefix, or absolute segments. Export never
  overwrites an existing destination.
- **DOC7 — No execution:** discovery/export/doctor never runs examples or creates
  Players, and never reads credential values into diagnostics.

## 7. Data Flow & Interaction

Canonical specs/examples → package build → resource index and exact resource
bytes → Python discovery / CLI → agent-selected contract or exported workspace.

The portable runtime consumes the same wheel. It does not maintain a second spec
tree or alter Game, Recorder, replay, Assembly, or Research semantics.

## 8. Error Handling & Edge Cases

Unknown document names raise `FileNotFoundError`; invalid kinds and unsafe paths
raise `ValueError`; digest/version failures raise `ValueError`; export filesystem
failures retain their specific `OSError` type. CLI diagnostics identify the failed
operation without including environment variables. Verification reports failures
instead of treating missing resources as an empty valid collection. SDK presence
is a local package check, not a network probe.

## 9. Examples

```python
from agentdeck.documentation import list_documents, read_document
contracts = list_documents(query="Game")
game_contract = read_document("SPEC-GAME.md")
```

```text
agentdeck docs list --kind examples --json
agentdeck docs show README.md --kind guides
agentdeck docs export ./agentdeck-reference
agentdeck doctor --json
```

## 10. Testing Strategy

DOC1–DOC2 require real wheel and sdist member inspection, complete byte/hash
parity, a wheel rebuild from sdist, and clean installation tests outside the
checkout. DOC3–DOC5 require installed API and CLI discovery/export and mutation
tests detecting corrupt documents/indexes. DOC6 covers traversal and existing
destinations. DOC7 covers sentinel secrets absent from diagnostics and verifies
no provider calls. Execute distributed mock and Game/replay examples from the
exported directory, not repository-relative paths.

## 11. Design Rationale

Build-generated resources preserve the repository's source of truth. A searchable
index supports loading one contract at a time and can be verified independently
of Git. An explicit filesystem export avoids requiring agents to manage the
lifetime of temporary resource paths. No new server, protocol, or execution
engine is needed.
