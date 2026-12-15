# AgentDeck Documentation

Start with the [0.6.0 installation and mock Match](../README.md#-quick-start).
This version is available from the Git tag. A PyPI installation may select a
different version. For a local check, run `agentdeck doctor --json` and inspect
the version and documentation status.

## Start Here

- [Repository README](../README.md) - product overview, versioned installation, quiet/provider-free quick start, and The Agentic Edge evidence
- [Release Notes and Migration](releases/0.6.0.md) - Session policy isolation, installation and upgrade guidance
- [Local Distribution](local-first.md) - offline docs, developer builds and separate portable runtime validation
- [Research Arc](research-arc.md) - end-to-end architecture, genericity, extension requirements, deterministic/LLM boundaries, and user value
- [Preparation and Configuration](preparation-and-configuration.md) - static preparation, durable Session identity, and current disk snapshots
- [Recording Recovery](recording-recovery.md) - inspect partial Batches and preserve exact source evidence
- [TypeSafe Player](typesafe.md) - configure constrained-choice requests with the optional TypeSafe SDK
- [Checkpoint and Continuation](checkpoint-and-continuation.md) - safely resume interrupted Matches, continue never-attempted Study runs, and analyze recorded failures
- [Specification Hub](../specs/SPEC.md) - source of truth for system contracts
- [Contributing Guide](../CONTRIBUTING.md) - development workflow, local setup, and review checklist
- [Historical Study Viewer](../viewer/README.md) - repository-only replay presentation for The Agentic Edge
- [Debug Viewer](../specs/SPEC-DEBUG-VIEWER.md) - local Record v2 inspection using the canonical Match Surface projection
- [Security Policy](../SECURITY.md) - vulnerability reporting process
- [Release Checklist](release-checklist.md) - operational checklist for the next package release
- [0.5.0 Migration](releases/0.5.0.md) - earlier compatibility changes for callers upgrading from 0.4.0
- [Execution Migration](e2e-hardening-migration.md) - partial Records, nullable totals, retries and changed defaults
- [Examples](../examples/README.md) - provider-free learning path, then explicitly selected provider execution
- [The Agentic Edge Reproduction](../research/2026-04-27-agentic-edge-strategy-stack/reproduction.md) - derive Evidence and Findings from pinned historical Records

The docs are intentionally layered. Component-level behavior belongs in
`specs/`; Research remains downstream from the execution kernel while still
closing the public AgentDeck journey through Evidence and authored Findings.
The historical Agentic Edge workflow remains available at the
`agentic-edge-research` tag.

The Agentic Edge is the sole maintained Study reference. Technical Game examples
exercise reusable contracts without becoming additional reference Studies.

For quiet framework logging, use `AgentDeckConfig(log_level=None)`. Default file
logs and Records remain enabled. `monitors=[]` separately disables automatic
parallel progress. See the [README quiet-mode example](../README.md#quiet-console-preserved-evidence).

To read a local guide, run `agentdeck docs show README.md --kind guides`.
To run the packaged examples outside a checkout, use `agentdeck docs export
./agentdeck-reference` in a directory where that destination does not yet exist.
Then run `python agentdeck-reference/examples/mock_demo.py`.

Installed `agentdeck docs` includes the versioned guides, specifications and
examples listed in its index. Historical datasets, the legacy viewer, and repository-only contributor
resources are accessed through their repository links; those links do not imply
that the files are installed in the library.
