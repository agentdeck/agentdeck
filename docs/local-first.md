# Building the AgentDeck portable distribution

AgentDeck 0.6.0 is available as a [source release](../README.md). The steps
below describe how maintainers build and verify portable candidates. This
release does not include downloadable interpreter archives or bootstrap pins.

The portable distribution combines CPython 3.11.18, canonical documentation,
technical examples and locked provider SDKs. Its version follows the library. Archives are
assembled from the exact library wheel and include a dependency SBOM, licenses
and source hashes. A version number or planned release URL is not evidence that
an archive has been published.

Portable build targets are Linux x86-64 with glibc 2.28+, Windows x64 and
macOS arm64. Intel macOS portable archives are retired: the current cryptography
dependency no longer supports that architecture. Source installation remains
separate and needs Python 3.11+ and dependencies supported by the host.

The library and CLI remain independently usable. Downstream products own their
branding, integrations and onboarding. Upgrading this source does not replace a
downstream product's pinned runtime or an existing experiment workspace.

## Contents and use

The wheel and sdist include generated copies of the canonical documentation,
with hashes and source provenance. `docs list`, `docs show`, `docs export` and
`doctor --json` work outside the repository. A platform archive adds its private
interpreter and dependencies. The launcher accepts CLI arguments or `python
FILE.py`, `python -m MODULE` and `python -c CODE`; authored modules can import
all public APIs.

The generic preparation scripts live in `packaging/bootstrap/`. Supply a
reviewed archive with `--archive` (POSIX) or `-Archive` (PowerShell), together
with pins derived from its actual manifest. Planned release URLs are metadata,
not evidence of a public download. Source pins remain empty until archives are
built and verified. No global Python, Node, uv, pip or Git is needed for setup.

Runtime versions live under `AGENTDECK_HOME` or the platform's AgentDeck
application-data directory. Replacing bootstrap scripts or upgrading a runtime
does not own experiment workspaces. Prior versions remain usable; preparation
creates no Matches or Research artifacts. The Windows launcher respects the
host's execution policy. A host without a local executor cannot use this path.

The contracts are [SPEC-LOCAL-SETUP](../specs/SPEC-LOCAL-SETUP.md),
[SPEC-RUNTIME](../specs/SPEC-RUNTIME.md), [SPEC-DOCS](../specs/SPEC-DOCS.md)
and [SPEC-LOCAL-SAFETY](../specs/SPEC-LOCAL-SAFETY.md). Hosted providers use
the user's own account and billing. The Google adapter uses Vertex AI. The
Ollama adapter uses an independently provisioned loopback daemon
and model. Its Python client is included in portable archives.
Mock examples require no credentials and do not measure model behavior.

## Developer reproduction

Build tools are required on the build machine. In a clean candidate checkout
with Python 3.11 and a POSIX shell, install that checkout first and derive the
wheel path from its version. Separate output directories preserve older candidates:

```sh
python -m pip install -e '.[dev]'
python -m pytest tests/
candidate_version=$(python -c 'from agentdeck import __version__; print(__version__)')
python -m build --sdist --wheel --outdir "dist/$candidate_version"
python packaging/runtime.py build --target linux-x86_64-glibc --wheel "dist/$candidate_version/agentdeck_ai-$candidate_version-py3-none-any.whl" --output "dist/$candidate_version/runtime"
python packaging/acceptance.py --launcher /absolute/installed/agentdeck --output /absolute/new-acceptance-directory
```

The runtime builder obtains the archive version from the selected wheel's
metadata. Building an archive does not change
`packaging/bootstrap/runtime-version.txt` or its reviewed archive pins. Before
running acceptance against a new portable archive, prepare that archive with
its explicit `--version` (POSIX) or `-Version` (PowerShell), matching pins and
`--archive`/`-Archive`; then supply its installed launcher to the acceptance
command. The default bootstrap version is `0.6.0`. Generate pins from the
actual validated archives before distribution. A wheel/sdist check alone does not validate a newly
built portable archive.

`packaging/python-lock.json` pins interpreter assets and `packaging/locks/`
pins dependency wheels. Builders verify caches, disable package-index access
and emit SBOMs, licenses, hashes, sizes and manifests. Refreshing locks is a
separate maintainer operation. Changed code or canonical docs require a new
candidate identity; preserve earlier packages and their evidence unchanged.

## Development and validation

AgentDeck development takes place in the private Workbench. Branch names,
commits, contracts and source describe AgentDeck responsibilities. Promotion
to `agentdeck/agentdeck` requires a separate, explicit decision; building or
testing a candidate performs no publication.

Validation belongs to the exact tested revision and platform. Restricted PATH
acceptance does not establish clean-machine usability. Cross-assembly does not
establish native support or signing. The Linux target requires glibc 2.28 or
later; newer hosts do not prove that minimum. The previous candidate's evidence
does not certify this source revision without new checks.

Saved Records can be reopened and replayed under their existing contracts.
Checkpoint and interrupted-execution behavior follows the current execution
[checkpoint](../specs/SPEC-CHECKPOINT.md) and
[continuation](../specs/SPEC-EXECUTION-CONTINUATION.md) contracts; replay never
resumes a provider request or infers an unknown outcome. macOS execution,
signing, live provider access and public distribution require their own evidence.


## Inspect completed Records offline

Install AgentDeck and run `agentdeck debug export record.json --output debug.html`.
Multiple Record paths are supported. The same operation is available as
`agentdeck.debug_viewer.export_debug(records, output)` in Python. Opening the HTML
requires no Python, provider SDK, server or network. Export uses the canonical
Match Surface projection and never executes the recorded Game. Only completed
Recorder v2 Matches are supported. The HTML contains complete supplied Records,
including contexts and responses; it is not a redacted public-sharing artifact.
