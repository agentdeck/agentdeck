# Contributing to AgentDeck

> **First Time?** Start with [SPEC.md](specs/SPEC.md) §3 Core Design Principles, then read this guide.

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [Core Philosophy](#core-philosophy)
3. [Contribution Workflow](#contribution-workflow)
4. [Writing Specifications](#writing-specifications)
5. [Writing Code](#writing-code)
6. [Testing Requirements](#testing-requirements)
7. [Code Review Checklist](#code-review-checklist)

---

## Project Overview

AgentDeck is an **open execution and research system for AI agents in game
scenarios**. Think of it as a "game console" where:

- **Games** define rules and environments
- **Players** are configured actors making decisions (primarily AI agents; local human control is also supported)
- **Controllers** parse Player responses into game actions
- **Renderers** format game state for Player consumption
- **Spectators** observe matches without interfering

**Target Audience**: people investigating AI behavior, AI-agent developers,
Game authors, and systems that need inspectable execution Records and traceable
Research artifacts

AgentDeck's execution kernel owns execution truth. Its Research layer operates
strictly downstream from immutable Records: Game Research Profiles explain
Research affordances without controlling execution; Studies preserve intent and
design; Measures derive deterministic values; Evidence binds those values to
exact inputs; and Findings remain explicit authored interpretations. The
execution kernel never imports or infers Research meaning.

Callers include people working directly with Python or the CLI and products
whose users never see AgentDeck. Both use the same public composition and
artifact contracts. Human-authored and Assistant-authored components carry the
same responsibilities; neither needs a product-specific execution path.

AgentDeck supplies mechanisms and inspectable facts. Downstream products own
their conversational experience, accounts, access policy, wallets, pricing,
and permission to spend. Research authors own the suitability of a method and
the interpretation of its results. A valid execution or Evidence artifact does
not certify those judgments.

**For complete architectural principles**, see [SPEC.md](specs/SPEC.md) §3.

### Repository Layout

```
src/agentdeck/      # Library code
tests/              # Unit + integration tests
examples/           # Runnable examples
specs/              # Specifications (source of truth)
docs/               # Documentation + diagrams
research/           # Frozen historical study artifacts
scripts/            # CI/dev utilities
```

Runtime artifacts (recordings/logs) are written under `agentdeck_runs/` by default and are ignored by git.

Game file location convention:
- Put reusable game implementations under `src/agentdeck/games/` so tests and downstream users can import them from the package.
- Keep runnable demos, walkthroughs, and one-off harnesses in `examples/`.
- Add coverage under `tests/`.
- Only place a game directly under `examples/` when it is intentionally example-only and not meant to ship as part of the importable library surface.
- For repo-local example games that should remain importable but not become core built-ins, prefer `src/agentdeck/games/examples/<slug>/`.

---

## Core Philosophy

AgentDeck marries modern software engineering best practices with the timeless Unix philosophy:

### Architecture: Modularity & Composition

- **Do One Thing Well**: Each component must have a single, well-defined responsibility
  > *Unix Rule of Modularity*: Write simple parts connected by clean interfaces

- **Compose, Don't Integrate**: Components must be pluggable and interchangeable
  > *Unix Rule of Composition*: Design programs to be connected to other programs

- **Separate Policy from Mechanism**: Core logic must be independent of presentation layer
  > *Unix Rule of Separation*: Separate policy from mechanism; separate interfaces from engines

### Code Quality: Simplicity & Clarity

- **Simplicity is Sacred**: Design for simplicity; add complexity only where you must
  > *Unix Rule of Simplicity*

- **Clarity Over Cleverness**: Write code for humans first
  > *Unix Rule of Clarity*: Clarity is better than cleverness

- **KISS — Keep It Simple**: Prefer the smallest coherent contract that lets a
  caller complete real work. Evaluate concepts, lifecycle states, dependencies,
  and competing authorities as well as lines of code.

- **YAGNI — You Aren't Gonna Need It**: Earn abstractions, registries, extension
  points, and policies through demonstrated caller needs. This applies to specs
  and contributor instructions as well as implementation.

- **Don't Repeat Yourself (DRY)**: Share behavior when its responsibility and
  semantics are the same. Similar code alone does not justify a common domain
  abstraction. Prefer direct composition through existing contracts.

### Robustness & Data Flow

- **Data is King**: Fold knowledge into data structures so program logic can be simple and robust
  > *Unix Rule of Representation*

- **Fail Fast & Noisily**: When a component must fail, do so as early and loudly as possible
  > *Unix Rule of Repair*: When you must fail, fail noisily and as soon as possible

### Execution Substrate Focus

AgentDeck supports:

- **Usable Public Composition**: Can callers prepare, execute, inspect, and
  continue a concrete case through documented APIs and artifacts, without
  importing internals or reproducing framework logic?
- **Controlled Reproducibility**: Deterministic framework behavior via seeded RNG
- **Flexibility**: Support different input formats (text/image/JSON)
- **Execution Truth**: Comprehensive event emission and canonical recording
- **Interoperability**: Components compose through explicit contracts;
  bindings preserve meaning as well as data shape

### Make It Work, Make It Right, Make It Fast

- **Work:** complete a concrete caller journey using the public surface,
  canonical outputs, and an honest account of unsupported behavior.
- **Right:** establish coherent responsibilities, failure behavior,
  compatibility, and recovery; simplify the contract using what the case taught.
- **Fast:** optimize measured latency, throughput, memory, or cost while
  preserving the established semantics.

Execution truth, provider-call custody, and artifact integrity apply from the
first execution that depends on them. A narrow implementation can satisfy
these guarantees without anticipating every future caller or environment.

The Agentic Edge reproduction is a useful acceptance case for composition,
Records, Measures, Evidence, and Findings. Its model roster, phases, metrics,
and expected results belong to the study package. General framework contracts
must not encode its ladder or a downstream product's workflow. A continuation
with new Players or a changed Game should exercise the same public contracts.

### Diagnose at the Responsible Layer

Before adding a permanent check or obligation, determine whether the failure
came from environment setup, API misuse, integration, domain judgment, or a
missing framework guarantee. Fix the responsible layer and state the exact
assurance provided. A hash establishes identity within its declared scope;
mechanical validation does not establish research validity.

Keep study-specific rules, behavioral Measures, and acceptance fixtures in
their owning components. Promote a reusable primitive when concrete cases
demonstrate a common responsibility that existing composition cannot express
cleanly. A new Game, provider, or product should not require the execution
kernel to recognize its name.

### Preserve Facts and the Meaning of Derivations

Records describe execution. Measures compute from identified inputs. Evidence
binds the procedure, inputs, and results. Findings attribute interpretations.
Research remains downstream and optional for callers who only need execution
and observation. Existing Records can support new analysis without new matches.

Preserve exact source and configuration identities within their declared scope,
and expose enough information for downstream products to explain reuse and
differences. Product fork and sharing policy stays downstream. Changing a Game,
Player configuration, or Measure may change comparability; structural
compatibility alone does not establish semantic equivalence or causal support.

Distinguish replay of a Record, reproduction of a derivation, and new execution.
Seeded framework behavior does not promise identical future provider responses.
Historical, local-policy, pilot, and main-study inputs retain their scope.
Reported participant rationale remains a declared response, not proof of
internal cognition. Unknown or inapplicable cost is not fabricated as zero;
provider cost remains separate from downstream prices, margins, and credits.

---

## Contribution Workflow

AgentDeck follows **spec-first development**: **No implementation without
approved specifications. No exceptions.** Specifications are the source of
truth; the codebase is derived from them. Maintainers define and approve the
behavior in specs before delegating implementation.

Before implementing, identify the approved spec covering the behavior. New or
changed behavior outside that coverage requires specification and approval
first. Ambiguities about behavior return to the specification before being
resolved in code.

Maintainers stage development changes in a private integration repository before
public promotion. Publishing a release or updating the public repository requires
separate, explicit authorization.

Code, contracts, branch names, commit subjects and release metadata describe
AgentDeck responsibilities. Consumer branding, product plugins and host-specific
onboarding belong to their owning repositories. Integrations consume AgentDeck's
public interfaces; the engine does not acquire a dependency on the consumer.
The public checkout follows its remote release state while development remains
in the Workbench. Preserve historical Records and release evidence unchanged.

### The Three-Phase Process

Identify specification coverage before starting a change:

| Change | Specification coverage |
| --- | --- |
| New or changed behavior, including an experiment or prototype | An approved spec or amendment covering the outcome, boundaries, and acceptance; small behavior can use a small spec |
| Utility, CRUD wrapper, or pass-through adapter | The approved spec of its owning component; specify and approve any uncovered behavior first |
| Bug fix restoring approved behavior, mechanical refactor, or editorial change | Existing approved contract plus a clear change description and appropriate validation |

Coverage does not require a separate document for every file, function, or
refactor. Existing approval remains valid within its scope. A design note can
support discussion; it does not replace an approved specification.

New or changed specifications follow this workflow before implementation:

```text
Phase A: Specification → Phase B: Implementation → Phase C: Testing & Validation
```

#### Phase A: Specification Work

Define the caller problem and the guarantees before choosing implementation.

1. Draft in `specs/drafts/` using the [guidelines](specs/GUIDELINES.md).
2. Identify responsibilities, inputs/outputs, invariants, failures,
   compatibility, non-goals, and acceptance evidence.
3. Review caller usefulness, technical feasibility, semantic weight, and
   consistency with existing contracts; incorporate the feedback.
4. Obtain maintainer approval before implementing new or changed behavior. Move the
   approved spec into `specs/` and record its approval and version.

Exit when the approved contract is coherent, implementable, and has explicit
success criteria. Reuse existing approval for work that remains in its scope.

#### Phase B: Implementation Work

Implement the approved behavior through existing component boundaries.

- Preserve public signatures and invariants; private implementation choices
  remain open within those guarantees.
- Add meaningful tests alongside the changed behavior and keep exports and
  runnable examples consistent.
- Review the change and resolve findings. If the proposed behavior changes a
  guarantee, resolve that contract decision before implementing it.

Exit when implementation matches the contract, relevant checks pass, and
review is complete. A favorable local result does not silently expand scope.

#### Phase C: Testing & Validation

Verify each affected guarantee at the layer that can establish it.

- Exercise normal operation, integration boundaries, failures, and recovery.
- Use bounded, explicitly authorized live provider calls when the changed
  guarantee needs live evidence; keep them separate from offline tests.
- Compare results with the acceptance criteria and record what was actually
  checked, including skipped checks, unresolved warnings, and limits.

Exit when required checks pass and acceptance evidence supports the claimed
scope. Technical validation and research interpretation remain distinct.

---

## Writing Specifications

Specifications define contracts that both humans and AI agents implement. They are the source of truth for AgentDeck components.

### Specification Coverage

Every implemented behavior needs coverage by an approved specification.
Utilities, CRUD wrappers, and pass-through adapters use the approved spec of
their owning component. Type hints, docstrings, and tests support that contract;
they do not replace it. When the behavior is not covered, amend the appropriate
spec or create one and obtain approval before implementation.

Keep specifications as small as the behavior allows, including experiments.
Retain the responsibilities, invariants, failure modes, and acceptance needed
for the scope. Behavior-restoring fixes and mechanical refactors reuse existing
coverage; they do not need duplicate specs or another approval for that scope.

### Specification Template

Use this structure (see `specs/_template.md`):

```markdown
# SPEC-COMPONENT v1.0.0

## 1. Purpose
[What problem? Who uses it? Why does it exist?]

## 2. Terminology
[Key terms, abbreviations, domain concepts]

## 3. Architecture
[How this fits in the system, dependencies, data flow]

## 4. Data Structures
[Schemas, types, payload formats - omit if not applicable]

## 5. Invariants
[Rules that MUST hold - enumerate as GB1, GB2, etc.]

## 6. Error Handling
[What fails, when, error messages, logging]

## 7. Testing Strategy
[How to validate invariants, test scenarios]

## 8. Examples
[Runnable code demonstrating usage]

## 9. Design Rationale
[Why these decisions? Alternatives considered?]
```

### Writing Principles

#### Abstraction Level: Contracts, Not Implementation

**Core Principle**: Specs define **WHAT** the system must guarantee, not **HOW** the code implements it.

**✅ DO document (behavioral guarantees):**
- "MUST emit SESSION_START before accepting operations"
- "MUST reject empty player lists with ValueError"
- "Match i MUST use seed S+i for reproducibility"
- "MUST NOT mutate input state"
- "Session spectators MUST receive events from all play() calls"

**❌ DON'T document (implementation details):**
- "Call `self.console.event_bus.emit(...)`"
- "For i in range(matches): seed = base_seed + i"
- "Sets self._closed to True before emitting"
- Line-by-line code walkthroughs
- Internal method names (`_cleanup()`, `_prepare()`)

**Red flags you're too low-level:**
- 🚩 Referencing line numbers (`[file.py:123]`)
- 🚩 Describing loop mechanics ("For each match i in range...")
- 🚩 Naming private methods (`self._cleanup()`, `self._prepare()`)
- 🚩 Showing implementation code verbatim
- 🚩 Detailing internal state management

#### Lean Writing

**Core principle**: Capture the smallest coherent semantic contract that solves
the caller's problem. Brevity is useful, but line count is not a quality target.

**Techniques:**
- **Contract bullets**: `seed: Session seed (overrides session.seed)`
- **Arrow data flow**: `Init: Facade → Console (config/seed) → SessionState + SESSION_START`
- **Focused examples**: 3-4 snippets covering distinct workflows, no overlap
- **Minimal rationale**: Record only non-obvious decisions

Review semantic weight instead of length. Remove duplicate authority,
speculative lifecycle, false assurance, and acceptance-case leakage; retain all
invariants needed to make the contract honest and testable.

#### Modal Verbs (RFC 2119 Style)

- **MUST / REQUIRED** - Non-negotiable requirement
- **SHOULD / RECOMMENDED** - Strong preference, exceptions allowed with justification
- **MAY / OPTIONAL** - Truly optional feature
- **MUST NOT / SHALL NOT** - Prohibited behavior

#### Cross-Referencing Standard

- **Other specs**: `SPEC-CONSOLE §4.2`
- **Source files**: `[src/agentdeck/core/console.py](src/agentdeck/core/console.py)`
- **Examples**: `[examples/games/auction.py](examples/games/auction.py)`
- **Philosophy**: `` `SPEC.md` §3.1`` or `` `SPEC.md` §3.2``

#### Voice & Tense

- **Active voice**: "The Console emits events" (not "Events are emitted")
- **Present tense**: "The EventBus routes events" (not "will route")
- **User-facing first**: Start with caller perspective, then implementation
- **Concise**: Prefer bullets over prose, arrows over nested explanations

### Clean Spec Principle

Specs MUST NOT contain review meta-commentary:
- ❌ "Reviewer feedback:", "Product suggested:", "After discussion:"
- ✅ Specs are clean technical documentation, not change logs

Review history belongs in:
- Git commit messages ("Add packaging requirements per review feedback")
- WORKFLOW.md example sections
- PR descriptions / GitHub discussions

### Quality Checklist

Before marking a spec "Final":

**Content & Completeness:**
- [ ] Purpose framed as a caller problem/goal, names primary audience
- [ ] Responsibilities limited to one primary function
- [ ] Public API documented with signatures and return values
- [ ] Invariants explicitly enumerated (GB1-GB6 style)
- [ ] Data flow diagrams/descriptions reference adjacent specs
- [ ] Error handling lists user-facing messages and internal logging
- [ ] Examples demonstrate happy path + edge case, runnable with current codebase
- [ ] Testing strategy maps directly to invariants at behavioral level
- [ ] Design rationale records key decisions and alternatives
- [ ] Cross-links reference SPEC.md §3 principles and related specs

**Abstraction Level:**
- [ ] Describes WHAT system guarantees, not HOW code implements
- [ ] No line numbers, private methods, or loop mechanics
- [ ] Behavioral focus (not mock implementation details)

**Lean Writing:**
- [ ] Parameter descriptions are concise bullets
- [ ] Data flow uses single-line arrow summaries where practical
- [ ] Example count is focused (3-4 snippets, no redundancy)
- [ ] Design rationale lists only non-obvious decisions
- [ ] Length is justified by semantic risk and user-visible guarantees, not by
      a numeric target

**Philosophy Alignment:**
- [ ] Maps to SPEC.md §3 principles explicitly
- [ ] Execution-truth boundary is explicit
- [ ] Supports determinism/reproducibility requirements

**For complete specification guidelines**, see [specs/GUIDELINES.md](specs/GUIDELINES.md).

---

## Writing Code

### General Guidelines

1. **Honor the contract** - Preserve its guarantees; private implementation
   choices remain yours within the authorized scope
2. **Reference SPEC.md §3** - Ensure code aligns with architectural principles
3. **Test as you go** - Write tests alongside implementation
4. **Document your code** - Clear docstrings, type hints
5. **Keep it simple** - Simplest solution that meets requirements

### Adding a Game

Games define rules and win conditions for matches.

**Requirements:**
- Extend an existing game mechanic or create new one
- Implement or inherit `setup`, `get_view`, `update`, and `status`, the
  mechanic's `run` contract, and the required descriptive properties
- Use simple dictionary state (no complex objects)
- Follow the current [Game contract](specs/SPEC-GAME.md), including RNG,
  per-player information filtering, effective configuration, and scoped identity
- Test with `MockPlayer` before LLM players

Use the runnable [examples](examples/README.md) and the component spec for
current signatures. Keep executable examples in their owning files instead of
maintaining a second, incomplete authoring contract in this guide.

### Adding a Player Type

Players represent something or someone making decisions through the common
prompt → raw response → Controller → action lifecycle.

**Requirements:**
- Extend `LLMPlayer` for API-based models; extend `Player` only when the response source is not an LLM provider
- Provider-backed Players preserve actual usage and pricing context, use the
  structured estimator described in [SPEC-PRICING](specs/SPEC-PRICING.md), and
  implement bounded retry policy. A partial estimate retains its known subtotal;
  incomplete or unavailable total cost stays null. The legacy two-number pricing
  helpers do not establish a complete execution cost.
- Provider-free Players MUST omit inapplicable model, provider, token, and pricing metadata rather than fabricating zero values
- Follow the current **SPEC-PLAYER** three-phase lifecycle
- Support handshake, turn, and conclusion phases
- Keep transport and response acquisition behind `Player`; never add human/provider branches to Games or bypass the Controller

**Key methods:**
- `build_handshake_bundle()` / `execute_handshake()` - Pre-match acknowledgment
- `decide()` - Turn-by-turn decisions
- `conclude()` - Post-match reflection
- `get_response()` - Obtain the exact raw response for the current interaction

### Adding a Controller

Controllers parse AI responses into structured results.

**Requirements:**
- Extend the unified `Controller` or an existing Controller subclass
- Provide turn format instructions via `get_format_instructions()` and return
  `ParseResult` from `parse()`; preserve raw responses and explicit failures
- Reuse or override `validate_handshake()` and its matching
  `get_handshake_format_instructions()`; conclusion parsing is optional
- Follow the current [Controller contract](specs/SPEC-CONTROLLER.md)

One Controller handles all three phases. Handshake validation returns
`HandshakeResult`; turn parsing returns `ParseResult`, which the Player converts
to `ActionResult` or surfaces as `ActionParseError`. Parsing an explicit action
and satisfying the requested whole-response format are separate outcomes.

### Adding a Spectator

Spectators observe matches without interfering.

**Requirements:**
- Implement only needed event handlers (duck typing)
- Never affect gameplay (read-only)
- Handle errors gracefully
- Follow the current [Spectator contract](specs/SPEC-SPECTATOR.md)

**Common handlers:**
- `on_match_start()`, `on_match_end()`
- `on_gameplay()` - Unified gameplay events
- `on_player_handshake_complete()`, `on_player_conclusion()`

### Adding a Renderer

Renderers format game state for Player consumption.

**Requirements:**
- Transform state into the declared Player-facing view
- Support different modalities (text/JSON/image)
- NO format instructions (that's Controller's job)
- Follow the current [Renderer contract](specs/SPEC-RENDERER.md); spectator
  presentation and Player-facing information have different responsibilities

### Adding Research Behavior

- Use the current [Study](specs/SPEC-STUDY.md) and
  [Assembly](specs/SPEC-ASSEMBLY.md) contracts to bind intent and composition.
- Implement new deterministic derivation through a
  [Measure](specs/SPEC-MEASURE.md), with declared inputs, parameters, and
  applicability. Domain-specific interpretation stays out of the kernel.
- Bind computed results to identified inputs through
  [Evidence](specs/SPEC-EVIDENCE.md). Attribute interpretation through
  [Findings](specs/SPEC-FINDING.md) and their exact citations.
- Verify retained Records and non-destructive migrations when reproducing
  historical work. Derivations identify their inputs and procedure; reanalysis
  never relabels source Records as new executions.
- Verify what a Measure means when its environment changes. Reusing its name
  or output schema is insufficient evidence of comparability.

### Common Pitfalls to Avoid

1. ❌ **Don't mutate observation snapshots** - Follow each method's contract:
   `get_view` preserves its input; `update` may change state as SPEC-GAME permits
2. ❌ **Don't add game logic to Players** - Keep them separate
3. ❌ **Don't make Spectators affect gameplay** - They are read-only
4. ❌ **Don't skip event emissions** - Replays depend on them
5. ❌ **Don't bypass spec-first** - Identify approved specification coverage
   before implementing; resolve uncovered behavior in the spec first

---

## Testing Requirements

### Test Strategy

**Invariants as Tests:**
All spec invariants (GB1-GB6, etc.) MUST have corresponding unit tests.

**Test naming convention:**
```python
def test_gb1_setup_returns_dict():
    """GB1: setup() MUST return dict"""
    game = FixedDamageGame()
    state = game.setup(["Alice", "Bob"], seed=42)
    assert isinstance(state, dict)
```

### Required Validation

Run tests appropriate to the affected guarantees and dependency boundaries.
Use the full offline CI suite for cross-cutting runtime changes and release
validation. Editorial changes require text, link, and consistency review;
they do not require provider calls or the runtime suite.

Tests must be capable of detecting meaningful contract violations rather than
mirroring implementation details. Cover failure and recovery where those are
part of the guarantee. Run live acceptance separately when recorded examples
or mocks cannot establish the changed provider behavior; obtain authorization
for its exact scope and budget first.

All required checks must pass. Diagnose new warnings and document unresolved
ones; do not silently suppress them or report a warning-bearing run as clean.
Report the exact scope tested, skipped checks, and remaining limits. Technical
conformance does not establish that a downstream UI is understandable or that
a study's hypothesis is supported.

### Local Development Setup

```bash
pip install -e ".[dev]"
```

### Coverage Requirements

Each component should have tests for:
- **Happy path** - Normal operation
- **Error conditions** - How it fails
- **Edge cases** - Boundary conditions
- **Interface contracts** - Signature compliance
- **Invariants** - All spec invariants verified

### Running Tests

```bash
# Run all tests
pytest tests/

# Mirror GitHub Actions locally (format + tests)
./scripts/ci.sh

# Run specific test file
pytest tests/unit/test_game.py

# Run with coverage
pytest --cov=agentdeck tests/
```

### Running Examples

```bash
# Provider-free sanity check (no provider SDKs or API keys required)
python examples/mock_demo.py

# Provider-backed examples (set provider env vars first)
export OPENAI_API_KEY="sk-..."
python examples/minimal_experiment.py
```

See [examples/README.md](examples/README.md) for a curated list of example scripts and what they demonstrate.

### Test Organization

```
tests/
├── unit/           # Component tests
│   ├── test_game.py
│   ├── test_player.py
│   └── ...
├── integration/    # System tests
│   ├── test_match_lifecycle.py
│   └── ...
└── conftest.py     # Shared fixtures
```

---

## Code Review Checklist

Before submitting a PR, verify:

### Architecture & Design
- [ ] Follows **SPEC.md §3** design principles
- [ ] Single responsibility maintained
- [ ] Separation of concerns enforced
- [ ] Behavior honors the governing contract; private choices preserve it
- [ ] Public composition solves a demonstrated caller need without leaking
      product policy or study-specific rules into the kernel

### Implementation Quality
- [ ] State transitions and observation snapshots follow their own mutability contracts
- [ ] Events properly emitted (observability)
- [ ] Deterministic RNG used where needed (reproducibility)
- [ ] Error handling follows spec error contracts
- [ ] No unnecessary complexity added

### Testing
- [ ] Required checks pass; their scope and unresolved warnings are reported
- [ ] All spec invariants tested
- [ ] No regressions introduced
- [ ] Changed guarantees have meaningful acceptance evidence

### Documentation
- [ ] Specs updated if behavior changed
- [ ] Docstrings added/updated with type hints
- [ ] Examples work and are up-to-date
- [ ] Public docs updated if needed

### Process
- [ ] Approved specs cover the behavior; new or changed behavior completed Phase A
- [ ] Code review completed and approved
- [ ] All exit criteria met for current phase

---

## Anti-Patterns (What NOT to Do)

- **Implementation drift:** changing a guarantee while coding and documenting
  it afterward. Resolve the contract decision before introducing the change.
- **Speculative completeness:** adding a framework or lifecycle because a
  future product might need it. Start from a demonstrated caller problem.
- **Acceptance-case leakage:** making the kernel recognize FixedDamage,
  a specific model, or a product journey to satisfy one acceptance fixture.
- **False assurance:** treating schema validation, a hash, or a successful
  replay as proof that a method measures the intended behavior.
- **Process expansion:** requiring new approval for an already approved scope,
  or a duplicate spec for a helper covered by its owning component's contract.
- **Silent promotion:** treating an exploratory draft or working example as a
  supported public contract without the corresponding review and validation.

---

## Quick Reference: Component Checklist

### For Games:
- [ ] Implements or inherits the current Game methods, mechanic, and descriptive properties
- [ ] Uses dictionary state
- [ ] Follows [SPEC-GAME](specs/SPEC-GAME.md)
- [ ] Tested with MockPlayer

### For Players:
- [ ] Extends `LLMPlayer` or `Player`
- [ ] Implements three phases (handshake, decide, conclude)
- [ ] Includes retry logic when provider-backed; does not fabricate provider metadata when provider-free
- [ ] Keeps every raw response on the normal Controller and Record path
- [ ] Follows the current SPEC-PLAYER

### For Controllers:
- [ ] Extends `Controller` or an existing Controller subclass
- [ ] Provides format instructions
- [ ] Returns `ParseResult` for turns and preserves explicit parse failures
- [ ] Keeps handshake validation and format instructions consistent
- [ ] Follows [SPEC-CONTROLLER](specs/SPEC-CONTROLLER.md)

### For Spectators:
- [ ] Implements needed event handlers only
- [ ] Read-only (no gameplay interference)
- [ ] Error handling included
- [ ] Follows [SPEC-SPECTATOR](specs/SPEC-SPECTATOR.md)

---

## Getting Help

- **Documentation**: Read [SPEC.md](specs/SPEC.md) and component specs in `specs/`
- **Examples**: Check `examples/` directory for working code
- **Questions**: Ask in GitHub issues or Discussions when enabled

---

## References

- **[SPEC.md](specs/SPEC.md)** - Master specification and architectural principles
- **[specs/GUIDELINES.md](specs/GUIDELINES.md)** - Complete specification authoring guidelines
- **[specs/](specs/)** - Component specifications
- **[examples/](examples/)** - Working examples and tutorials

---

## ⚠️ About Planning Documents (`docs/planning/`)

**IMPORTANT for Humans and AI:** Planning documents in `docs/planning/` are **TEMPORARY working notes**, NOT authoritative specifications.

### What Planning Docs Are:
- ✅ Design discussions for **active work**
- ✅ Decision logs for **ongoing features**
- ✅ Implementation strategies **being executed**

### What Planning Docs Are NOT:
- ❌ Current system specifications (use `specs/` instead)
- ❌ Reference documentation (use SPEC.md)
- ❌ Permanent contracts (specs are permanent)

### Lifecycle:
1. **Active**: Planning doc guides current work (lives in `docs/planning/`)
2. **Archived**: Work completes → moved to `docs/planning/archive/` (historical reference)
3. **Deleted**: After 6-12 months → deleted from repo (git history preserves)

### For Current Work, Use:
- ✅ **`specs/`** - Component contracts and requirements
- ✅ **`CONTRIBUTING.md`** - Workflow and standards (this file!)

### Why This Matters:
Planning docs are **temporal artifacts** that become outdated. Relying on them for current work leads to:
- Implementing against old/superseded designs
- Confusion about what's actually implemented
- LLM/AI context pollution from stale information

**See [README.md](README.md) for the user-facing overview and Quick Start.**

---

Use approved specifications for all implemented behavior, including experiments.
Reuse existing coverage and keep contracts as small as the caller's complete
outcome allows.
