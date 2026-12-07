# Release Checklist

This checklist tracks public package releases. It is operational release prep,
not a product roadmap.

## Before Tagging

### Local-first candidate gate

- Follow [local distribution](local-first.md) and preserve the acceptance report
  for the exact candidate commit, wheel/sdist, runtime archives and bootstrap scripts.
- Run native bootstrap plus dynamic-Game/Research acceptance on every advertised
  platform; cross-assembled macOS bytes do not count as native execution.
- Verify all packaged spec bytes/hashes against the clean canonical source, and
  inspect both wheel and sdist members. Include the current Debug assets; exclude the legacy viewer, frozen datasets and retired Study campaigns.
- Use the `canonical-library` artifact from the candidate's portable-runtime
  workflow as the release wheel and sdist. Its Linux job builds them once and
  compares every indexed document with the exact Git source bytes. Each native
  job downloads that same wheel; it does not rebuild the library on its host.
- Confirm all runtime manifests have the canonical wheel SHA256, documentation
  manifest SHA256, clean source commit and package version. A platform-local
  documentation index can verify its own CRLF-transformed files while differing
  from the canonical source; a successful `doctor` alone is not this parity gate.
- Retain interpreter/wheel locks, SBOM, licenses, archive hashes, extracted size,
  file counts, component breakdowns, setup/reuse timings and A01–A25 evidence.
- Confirm SDK sentinel redaction, execution-plan binding and host authorization, interruption
  receipts, archive rejection, concurrent setup and rollback tests pass.
- Obtain separate authorization before promoting source to the public repository
  or publishing PyPI and GitHub Releases. The workflow only uploads CI artifacts.
- A `release-candidate/**` integration branch runs the native portable-runtime
  matrix on push, alongside CI. This supports private validation before public
  promotion; it does not create a release, tag, or package publication.
- Do not advertise macOS signing/notarization, Windows reputation, a public
  download before the corresponding external gate passes.

### Library release gate

- Push the approved consolidated public candidate and wait for CI to pass.

- Confirm the README, package metadata, and PyPI long description contain no
  stale beta/team/contact wording.
- Verify that README documentation links and images in wheel METADATA and
  sdist PKG-INFO point to the exact public release tag, not relative paths on
  PyPI. Check repository targets on the candidate tree, run `twine check --strict`
  on both distributions, and verify those URLs after the authorized tag is
  available and before uploading to PyPI.
- Confirm the package author is `Diego ZoracKy`.
- Confirm current Debug assets are present and legacy viewer assets, retired Games,
  private review notes and frozen Study datasets are excluded from wheel/sdist.
- Build the candidate artifacts and compare the candidate `sdist` against the
  latest published `sdist` on PyPI. Choose the version number from that diff,
  not from the size of the final release commit.
- Build release artifacts from a clean clone or disposable worktree. Setuptools
  can retain removed packages from local ignored source and `build/` directories;
  artifacts built in a long-lived development worktree are not release candidates.
- Run the local checks:

```bash
./scripts/ci.sh

RELEASE_ROOT="$(mktemp -d /tmp/agentdeck-release.XXXXXX)"
git clone --local . "$RELEASE_ROOT/source"
(
  cd "$RELEASE_ROOT/source"
  python -m build --sdist --wheel --outdir "$RELEASE_ROOT/dist"
)
```

### Published Package Diff Gate

Before publishing, compare against the package that users can actually install:

```bash
PREVIOUS=0.4.0
CANDIDATE=0.5.0
WORKDIR=/tmp/agentdeck-release-diff
export PREVIOUS CANDIDATE WORKDIR

mkdir -p "$WORKDIR/previous" "$WORKDIR/candidate"

python - <<'PY'
import json
import os
import urllib.request
from pathlib import Path

version = os.environ["PREVIOUS"]
out = Path(os.environ["WORKDIR"]) / f"agentdeck_ai-{version}.tar.gz"
with urllib.request.urlopen(f"https://pypi.org/pypi/agentdeck-ai/{version}/json", timeout=30) as r:
    data = json.load(r)
sdist = next(item for item in data["urls"] if item["packagetype"] == "sdist")
with urllib.request.urlopen(sdist["url"], timeout=30) as r:
    out.write_bytes(r.read())
PY

tar -xzf "$WORKDIR/agentdeck_ai-$PREVIOUS.tar.gz" -C "$WORKDIR/previous" --strip-components=1
tar -xzf "$RELEASE_ROOT/dist/agentdeck_ai-$CANDIDATE.tar.gz" -C "$WORKDIR/candidate" --strip-components=1
diff -ru "$WORKDIR/previous/src/agentdeck" "$WORKDIR/candidate/src/agentdeck" | less
```

If code or artifact schema changed, do not publish a patch-only version. If a
record/replay field, public import path, or artifact contract changed, call that
out explicitly in the release notes and choose at least a minor version.

## Release Steps

- Use the exact validated canonical wheel and sdist for the approved commit;
  do not rebuild or substitute them while publishing. Native dependency archives
  remain platform-specific, but every runtime consumes this same library wheel.
- Create and push the version tag before upload; every PyPI artifact must be
  reachable from a Git tag.
- Publish to PyPI.
- Create a GitHub Release for the version tag with concise release notes.
- Verify the PyPI page, GitHub README, Hugging Face dataset, and Hugging Face
  Space point to consistent public surfaces.

## Release Notes Must Mention

- AgentDeck positioning: the game console for AI agents.
- Agentic Edge flagship study package and replay viewer.
- Replacement of the legacy Research APIs by Study, RecordCorpus, Measure,
  Evidence, and Finding; the `agentic-edge-research` tag remains available for
  historical reproduction.
- The packaged Debug viewer is distinct from the historical repository viewer;
  current Debug assets ship with the library.
