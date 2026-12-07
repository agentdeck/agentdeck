# SPEC-RUNTIME v1.2.0

> Status: Active
> Last Updated: 2026-12-05
> Review State: Maintainer-authorized stable consolidation and target/dependency refresh.
> Audience: local users, Game authors, distribution maintainers
> Implementation: `packaging/`
> Related: SPEC.md §3, SPEC-GAME, SPEC-ASSEMBLY, SPEC-RECORDER, SPEC-REPLAY,
> SPEC-STUDY, SPEC-MEASURE, SPEC-EVIDENCE, SPEC-FINDING

## 1. Purpose

Users and their local agents can import AgentDeck, author new Python Games,
execute Matches and analyze their Records without installing Python, pip, uv,
Node.js or provider credentials globally. The portable distribution reuses the
Python library and its versioned canonical documentation.

## 2. Scope and architecture

Verified CPython + hash-locked provider wheels + AgentDeck wheel → offline
installation → relocatable archive → local bootstrap → library/CLI/script.

The runtime owns distribution, not Game rules or Research meaning. Games,
Assemblies, Records, replay and Research retain their existing specifications.
The runtime contains no execution service, MCP server, model weights, API keys
or prior user artifacts. Provider calls require the host's execution/cost authorization. Authenticated transports also require the caller's provider access. The Ollama Player supports a credential-free loopback daemon provisioned separately by the caller. Downloading public binaries is not an
inference service.

The 0.5 target set is `linux-x86_64-glibc`, `windows-x86_64` and `macos-arm64`.
The Intel macOS portable target is retired because the bundled cryptography
provider dependency no longer supports that architecture. Source installations
remain separate and must resolve supported dependencies for their host. A built archive MUST NOT imply native support validation:
release evidence MUST distinguish assembly, native execution and signing.
Linux compatibility is determined by the strictest bundled native dependency;
the manifest records this floor. Unsupported architectures MUST fail explicitly.

## 3. Interfaces and data

An extracted runtime exposes `agentdeck` on POSIX and `agentdeck.ps1`
on Windows. `agentdeck <arguments>` delegates to the existing
CLI. `agentdeck python <arguments>` delegates to the private CPython and accepts
new script files, `-m module`, `-c code` and ordinary interpreter options.
Exit status and standard streams propagate without shell evaluation of arguments.
User code executes with the caller's working directory and local imports.
Launchers MUST disable automatic bytecode-cache writes so importing a generated
Game does not mutate an authored Study source tree or the installed runtime.
`PYTHONHOME`, `PYTHONPATH` and user site packages MUST NOT replace private runtime
dependencies. This isolation is not a security sandbox for arbitrary Python.

Build frontends such as pip and setuptools MAY be omitted; the interpreter and
standard library MUST remain complete. User setup installs no Python packages.

The archive root contains `python/`, launchers, `VERSION`,
`runtime-manifest.json`, `sbom.cdx.json` and `LICENSES/`. Windows uses
`python/python.exe`; POSIX uses `python/bin/python3`. Runtime paths may contain
spaces and Unicode. User workspaces and Records MUST remain outside the runtime.

The release manifest has `schema_version: 1`, `version` and `targets` keyed by
target. Each entry records `filename`, `url`, `sha256`, `compressed_bytes`,
`extracted_bytes`, `file_count`, `launcher`, and native validation status.
The internal manifest records package version, Python version/release/source
hash, dependency lock hash, wheel hash, source commit, canonical specs manifest
hash, component size breakdown and compatibility floor. The SBOM identifies
CPython and installed distributions with versions, hashes and available license
metadata; bundled license notices retain their original terms.

## 4. Invariants

- **RT1 Programability:** new Python source authored after installation MUST
  import AgentDeck, standard library modules and included provider SDKs, run a
  Game and preserve canonical Records. A frozen command-only executable fails.
- **RT2 Self containment:** after setup, demo, script execution, docs and
  Research MUST work offline without global language runtimes or package tools.
- **RT3 Provenance:** CPython release/asset/SHA256 and every transitive dependency
  version/wheel SHA256 MUST be pinned per target before installation. Installing
  dependencies MUST use a local verified wheelhouse with index access disabled.
- **RT4 Documentation:** runtime documentation MUST match the installed library
  version and canonical source content; resource discovery MUST work away from
  the repository. Package documentation contracts own content parity.
- **RT5 Integrity:** builders MUST reject hash mismatches and unsafe archive
  paths before extraction. Final archives MUST contain only directories and
  ordinary files; links MUST be dereferenced safely before packaging. Names
  MUST NOT contain whitespace, backslashes, controls, traversal or absolute
  paths so no-Python bootstraps can inspect the archive unambiguously.
- **RT6 Transparency:** archives MUST contain no secrets or user run data;
  installation MUST NOT invoke providers. Validation MUST distinguish mocks,
  native execution, cross-assembly and externally blocked tests.
- **RT7 Reproducibility:** builds MUST record all input hashes and measured
  output sizes. Network resolution is a separate deliberate lock-refresh step;
  normal builds MUST NOT silently choose newer dependencies. Publishing requires
  separate maintainer authorization.
- **RT8 Platform trust:** launchers/CI MUST NOT disable OS signing, antivirus,
  sandbox, host consent or execution-policy controls. Unsigned release candidates
  MUST be identified as such; public signing/notarization is a release gate.

## 5. Errors

Hash mismatch, missing target wheel, missing notices, malformed archive and
native import failure abort the build with a specific diagnostic. Build steps
must not report a usable native runtime when execution has not occurred. A
failed build does not replace an existing completed archive. Native SDK import
errors block the affected target. User script exceptions retain the interpreter's
exit code; no Match success or evidence is fabricated.

## 6. Verification

RT1/RT2: execute a newly written Game outside the checkout with global interpreter
commands absent from PATH, create Records, replay and run downstream Research.
Import stdlib and all bundled SDKs. Include the official Ollama SDK in the optional Python provider groups and candidate portable locks for each target. Exercise native chat in the packaged runtime using a synthetic server without model inference. Check optional installation through wheel and sdist with and without the extra. Test `-m`, script arguments and Unicode paths.
RT3/RT5: tampered downloads, traversal, escaping links, missing wheels and
unexpected index use fail before activation. RT4: verify installed documentation
hashes against source. RT6–RT8: preserve native logs, input provenance, SBOM,
license notices, real compressed/extracted/component sizes and build duration.
Native Windows, macOS arm64 and Linux jobs run independently, with read-only
repository permissions and artifact uploads only; no publication credentials.

## 7. Examples

```sh
/path/to/runtime/agentdeck doctor --json
/path/to/runtime/agentdeck docs show SPEC-GAME.md
/path/to/runtime/agentdeck python ./workspace/new_game.py
/path/to/runtime/agentdeck python -m my_experiment
```

## 8. Rationale

A complete CPython preserves normal library imports and dynamic authorship.
One package per target with all documented provider SDKs minimizes user setup;
measured size, rather than a speculative budget, governs any future split.
Canonical specs remain single-source package data. This follows SPEC.md §3:
compose existing components, separate execution truth from interpretation, keep
mechanisms explicit, and make failures observable.
