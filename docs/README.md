# AgentDeck Documentation

This directory contains the user-facing documentation that sits between the
root README and the component specifications.

## Start Here

- [Repository README](../README.md) - product overview, versioned installation, quiet/provider-free quick start, and The Agentic Edge evidence
- [Local Distribution](local-first.md) - portable runtimes, offline docs, canonical artifacts and native acceptance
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
- [Release Notes and Migration](releases/0.5.0.md) - 0.5.0 features, supported boundaries and 0.4.0 compatibility changes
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

For quiet framework logging, use `AgentDeckConfig(log_level=None)`; default file
logs and Records remain enabled. `monitors=[]` separately disables automatic
parallel progress. See the [README quiet-mode example](../README.md#quiet-console-preserved-evidence).

Installed `agentdeck docs` includes the versioned guides/specs/examples listed in
its index. Historical datasets, the legacy viewer, and repository-only contributor
resources are accessed through their repository links; those links do not imply
that the files are installed in the library.
