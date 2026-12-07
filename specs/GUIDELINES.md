# Specification Authoring Guidelines

> Status: Final v1.0.2\
> Last Updated: 2026-12-06\
> Purpose: Align specification writing with AgentDeck product & engineering philosophy  
> References: [`SPEC.md`](./SPEC.md), [`CONTRIBUTING.md`](../CONTRIBUTING.md), [`specs/_template.md`](./_template.md)

---

## 1. Design Philosophy Recap

| Principle | Source | Application in Specs |
|-----------|--------|----------------------|
| **Simplicity is sacred** | `SPEC.md` §3.1 | Specs should describe the simplest solution that meets the user need. Avoid enumerating optional bells & whistles unless they are product-backed requirements. |
| **Single responsibility** | `SPEC.md` §3.2 | Each spec must lock in *one* well-defined component responsibility. If the component does more, split the spec. |
| **Separation of concerns** | `SPEC.md` §3.2 | Capture clear contracts between components. Specs should highlight boundaries, not implementation tricks. |
| **Compose, don't integrate** | `SPEC.md` §3.2 | Document how components plug together (inputs/outputs). Specs are the wiring diagrams for modularity. |
| **Reproducibility & determinism** | `SPEC.md` §2.4 | Whenever randomness or stateful behavior appears, explicitly state determinism expectations & seed flow. |
| **Execution-truth framing** | `SPEC.md` §1.4 | Specs must preserve execution facts without absorbing downstream research meaning. Start from the caller story, then drill into engineering detail. |

### Execution Substrate Focus

AgentDeck is an open execution and Research system for AI agents. Specs must
support:

- **Rapid Execution**: Can callers use this component in <5 lines of code? Are defaults sensible for 80% of use cases?
- **Controlled Reproducibility**: Does the component preserve framework determinism and seed propagation?
- **Flexibility**: Can callers customize the component? Does it support different input formats (text/image/JSON)?
- **Execution Truth**: Does the component emit and retain the facts required to explain what happened?
- **Interoperability**: Does it plug into existing components without custom glue code?

**LLM Integration**: Specs covering the player pipeline (Player, LLM integrations, Controllers) must address:
- Model integration patterns (API calls, message formatting)
- Cost tracking (token usage, pricing calculations)
- Retry logic and error handling
- Response timing and metadata

---

## 2. Spec Writing Workflow

1. **Start with the user flow**
   - What is the caller trying to accomplish when they touch this component?
   - Where are they coming from? Where do they go next?

2. **Align on scope**
   - Use single responsibility to confirm whether functionality belongs in this spec.
   - Call out explicit non-goals if helpful.

3. **Draft using the shared template** (`specs/_template.md`)
   - Fill sections in order; they build context progressively.
   - Keep language user-facing first, engineering second.
   - Populate the header metadata (Status, Version, Last Updated, Implementation, Review State, Audience).
   - Keep the spec header contract-only. Do not add rolling `Changes in v...` blocks inside specs; version history belongs in git/audit notes, not in the source-of-truth contract.
   - In §1 Purpose, name the primary audience (caller, contributor, game author, etc.).
   - Use §4 Data Structures when the component exposes reusable schemas (contexts, payloads, results); omit if not applicable.

4. **Cross-reference philosophy**  
   - Add a short subsection in “Scope & Philosophy Alignment” mapping spec decisions to core principles.  

5. **List invariants before behavior**  
   - Promote explicit guarantees (e.g., “GameStatus is evaluated after every update”) so tests map cleanly.

6. **Define test strategy early**
   - Derive tests from invariants (spec → tests), not line coverage.
   - Keep guidance at the behavioral level unless tests already exist (e.g., “verify replay parity” vs “update test_replay_engine.py”).
   - Map tests directly to invariants and error conditions.

7. **Call out interactions clearly**  
   - In “Data Flow & Interaction”, reference other specs by name/section.  
   - If a component depends on another spec, state which invariants it relies on.

8. **Document error handling**  
   - Explain both the user-facing error (what they see) and internal logging/metrics implications.  
   - Tie back to “Fail noisily & early” as a guiding principle.

9. **Provide runnable examples**  
   - Examples should compile/run with the current codebase.  
   - Use minimal scaffolding; highlight the component’s contract.
 
10. **Review cadence**  
    - Treat specs like code: design review before marking “Final”.  
    - Keep spec + implementation in sync (spec-first workflow).  
    - Approval identifies the revision and scope. Spec approval, implementation,
      and validation are distinct states; none implies the others. Conformance
      evidence identifies the revision it verified.
    - Open decisions affecting behavior within scope prevent approval. Keep
      proposed amendments in a separate draft or an unapproved revision while
      preserving the approved revision as a reference. Out-of-scope future ideas
      may remain as non-normative references.

## 2c. Lean Specification Writing

**Core principle**: capture the smallest coherent semantic contract that solves
the caller's problem. Brevity is useful, but line count is not a quality target.
A longer spec with one authority and clear epistemic boundaries is simpler than
a shorter spec that hides ambiguity or duplicate meaning.

### Lean techniques

- **Contract bullets**: Prefer concise bullet lists over paragraphs for parameters and guarantees.  
  `seed: Session seed (overrides session.seed)` beats multi-line prose explaining the same rule.
- **Arrow data flow**: Summarise interactions in one line (e.g., `Init: Facade → Console (config/seed) → SessionState + SESSION_START`).
- **Focused examples**: 3–4 snippets covering distinct workflows (minimal, common, replay/advanced). Delete overlapping examples.
- **Minimal rationale**: Record only non-obvious decisions (e.g., “Always-present seed”). Skip statements the API already implies (e.g., “Facade pattern”).

### Semantic complexity review

Do not approve or reject a spec based on length. Instead, challenge whether it:

- introduces a second authority for data already owned by another contract;
- couples identities that must evolve independently;
- adds a primitive used only by one acceptance case;
- freezes future policy that the current user journey does not require;
- promises an assurance the implementation cannot mechanically verify;
- mixes execution facts, deterministic derivation, and authored interpretation;
- creates lifecycle state without a distinct user-visible outcome;
- anticipates a framework instead of completing one narrow end-to-end journey.

A lean pass removes duplicated semantics, speculative abstractions, false
assurances, and redundant examples. It does not trim necessary invariants to
meet an arbitrary size target.

---

## 2a. Specification Abstraction Level

**Core Principle**: Specs define **WHAT** the system must guarantee, not **HOW** the code implements it.

Specifications document contracts, invariants, and observable behavior—not internal algorithms, call sequences, or implementation details. Think of specs as **interface contracts** that could have multiple valid implementations.

### Writing at Specification Level

**✅ DO Document (Contracts & Guarantees)**:

- **Behavioral guarantees**: "MUST emit SESSION_START before accepting operations"
- **Input/output contracts**: "MUST reject empty player lists with ValueError"
- **Invariants**: "Session spectators MUST receive events from all play() calls"
- **Determinism guarantees**: "Match i MUST use seed S+i for reproducibility"
- **Error contracts**: "MUST re-raise failures with enriched context (game, players, seed)"
- **Observable outcomes**: "Replay MUST emit identical events to live execution"

**❌ DON'T Document (Implementation Details)**:

- **Internal call sequences**: "Call `self.console.event_bus.emit(EventType.SESSION_START)`"
- **Loop mechanics**: "For i in range(matches): match_seed = base_seed + i"
- **Data structure choices**: "8-character UUID prefix", "timestamp + random suffix"
- **Internal method names**: "`_cleanup()` sets `_closed` flag to True"
- **Merging logic**: "Console combines session + execution spectator lists"
- **Algorithm steps**: "Increment self.total_matches by len(results)"

### Red Flags (You're Too Low-Level If...)

🚩 **Referencing line numbers**: `[agentdeck.py:231-237]` (means you're documenting existing code)
🚩 **Describing loops**: "For each match i in range(matches)..."
🚩 **Showing implementation code**: `session or AgentDeckConfig()`
🚩 **Naming private methods**: `self._cleanup()`, `self._prepare_batch()`
🚩 **Detailing internal state**: "Sets self._closed to True before emitting"
🚩 **Explaining algorithms**: "Create 8-char UUID by taking first 8 characters of uuid.uuid4()"

### Specification-Level Examples (from SPEC-OBSERVABILITY)

✅ **Good** (§5 Spectator Scopes):
> Semantics are **additive**: active spectators = session defaults + execution extras. No implicit override, no dedupe.

✅ **Good** (§3.1 Lifecycle Events):
> `SESSION_START` / `SESSION_END` | Fired when the deck context opens/closes.

✅ **Good** (§6 Emission Responsibilities):
> Console MUST emit lifecycle events, manage RNG orchestration, bind helpers, ensure cleanup.

❌ **Too Low-Level** (if it said):
> AgentDeck.__init__ line 66 calls `self.console.event_bus.emit(EventType.SESSION_START, deck=self)` after initializing the recorder on line 55.

### How to Elevate Implementation Notes to Contracts

| Implementation Detail | Specification Contract |
|----------------------|------------------------|
| "Loop through matches: `for i in range(matches)`" | "MUST execute exactly N matches where N = matches parameter" |
| "Call `self.console.run(game, players, seed)`" | "MUST delegate match execution to Console component" |
| "Create UUID: `str(uuid.uuid4())[:8]`" | "MUST assign unique batch identifier per play() invocation" |
| "`session or AgentDeckConfig()`" | "MUST use session config if provided, otherwise use defaults" |
| "Append to results list then wrap in MatchResults" | "MUST aggregate all match outcomes into MatchResults container" |

### When Implementation Details Are Appropriate

Implementation notes **MAY** appear in:

- **Design Rationale** (§11): Explaining **why** an approach was chosen ("UUID suffix ensures uniqueness across concurrent sessions")
- **Examples** (§9): Showing **how** to use the API in practice (`with AgentDeck(...) as deck:`)
- **Appendices** (optional): Low-level performance notes or migration guides

But even in rationale, focus on **tradeoffs** and **alternatives considered**, not line-by-line code walkthroughs.

---

## 2b. Specification Coverage

Before implementing, identify the approved spec covering the behavior. If a
change introduces or alters behavior outside that coverage, specify it and
obtain approval first. Experiments can use small specs with explicit outcomes,
boundaries, and acceptance.

Utilities, CRUD wrappers, and pass-through adapters are covered by the approved
spec of their owning component. Uncovered behavior requires an amendment or a
new spec before implementation, not a spec for every file or function.

Contract-restoring fixes, behavior-preserving refactors, and editorial changes
use existing authority; they do not require duplicate specs. Ambiguities about
behavior return to the specification before being resolved in code.

---

## 3. Quality Checklist

Before marking a spec "Final", ensure:

**Content & Completeness**:
- [ ] **Metadata**: Status, Review State, Audience fields populated.
- [ ] **Purpose**: Framed as a caller problem/goal, names primary audience.
- [ ] **Responsibilities**: Limited to one primary function.
- [ ] **Public API**: Documented with signatures and returned values.
- [ ] **Invariants**: Explicit guarantees enumerated (determinism, ordering, schema, etc.).
- [ ] **Data flow**: Diagrams or descriptions reference adjacent specs using standard notation (e.g., `SPEC-CONSOLE §4.2`).
- [ ] **Error handling**: Lists user-facing messages and internal logging.
- [ ] **Examples**: Demonstrate happy path + key edge case, runnable with current codebase.
- [ ] **Testing strategy**: Maps directly to invariants at behavioral level (not specific file names unless they exist).
- [ ] **Design rationale**: Records key decisions and alternatives.
- [ ] **Open questions**: No unresolved behavioral decisions within the approved scope; future ideas and draft amendments remain non-normative.
- [ ] **Cross-links**: References relevant philosophy sections (`SPEC.md`, `CONTRIBUTING.md`, other specs).
- [ ] **LLM coverage** (if applicable): Player pipeline specs address model integration, cost tracking, retries, metadata.

**Abstraction Level** (§2a):
- [ ] **Contracts over implementation**: Describes WHAT system guarantees, not HOW code implements.
- [ ] **No line numbers**: Avoids references to specific code lines (e.g., `[file.py:123]`).
- [ ] **No internal methods**: Avoids naming private methods (`_cleanup()`, `_prepare_batch()`).
- [ ] **No loop mechanics**: Describes iteration guarantees, not `for i in range(...)` patterns.
- [ ] **Behavioral focus**: Testing strategy describes observable behavior, not mock implementation details.

**Lean Writing** (§2c):
- [ ] Parameter descriptions are concise bullets (no duplicate prose).
- [ ] Data flow uses single-line arrow summaries where practical.
- [ ] Example count is focused (3–4 snippets, no redundant overlap).
- [ ] Design rationale lists only non-obvious decisions.
- [ ] Every primitive and identity has one responsibility and one authority.
- [ ] No assurance exceeds what can be mechanically verified.
- [ ] Length is justified by semantic risk and user-visible guarantees, not by a
      numeric target.

---

## 4. Writing Conventions

### 4.1 Modal Verbs (RFC 2119 style)
- **MUST / REQUIRED**: Non-negotiable requirement
- **SHOULD / RECOMMENDED**: Strong preference, exceptions allowed with justification
- **MAY / OPTIONAL**: Truly optional feature
- **MUST NOT / SHALL NOT**: Prohibited behavior

### 4.2 Cross-Referencing Standard
- **Other specs**: `SPEC-CONSOLE §4.2` (spec name, section number)
- **Source files**: `[src/agentdeck/core/console.py:142](../src/agentdeck/core/console.py)` (markdown link)
- **Examples**: `[examples/games/auction.py](../examples/games/auction.py)` (markdown link)
- **Philosophy docs**: `` `SPEC.md` §2.4`` or `` `SPEC.md` §3.2`` (inline code with section)

### 4.3 Voice & Tense
- **Active voice**: "The Console emits events" (not "Events are emitted")
- **Present tense**: "The EventBus routes events" (not "will route")
- **User-facing first**: Start with caller perspective, then implementation details
- **Concise**: Prefer bullets over prose and arrow summaries over nested explanations (see §2c).

### 4.4 Public API Documentation Format

**Standard**: All Public API methods MUST use the lean contract format for consistency and scannability.

**Format**:
```markdown
### method_name(param1: Type1, param2: Type2, *, kwarg: Type3 = default) -> ReturnType

Brief one-sentence description of method purpose.

**Contract**:
- Accept: High-level summary of inputs (when parameters need clarification beyond types)
- Perform: What the method does (core behavior)
- Return: What it returns (structure, semantics)
- Emit: Events emitted (if applicable)
- Raise: Exceptions raised (if applicable)
- MUST/MUST NOT: Critical invariants and guarantees
```

**Rationale**:
- **Lean**: Types in signature reduce need for verbose parameter descriptions
- **Contract-focused**: Accept/Perform/Return/Emit/Raise/MUST captures complete semantics
- **Consistent**: Same structure for all methods (simple and complex)
- **Scannable**: Readers can quickly find guarantees and error conditions

**Example (Console constructor)**:
```markdown
### Console(*, config: Optional[SessionConfig] = None, seed: Optional[int] = None, recorder: Optional[Recorder] = None) -> None

Create Console instance and initialize session lifecycle.

**Contract**:
- Accept: Session config (creates default if None), optional seed override (precedence: seed param > config.seed > entropy)
- Perform: Create SessionState, resolve seed precedence, ensure directories exist, subscribe recorder/spectators
- Emit: SESSION_START (synchronously during construction)
- Raise: ValueError if directories cannot be created
- MUST: Create and expose SessionState via console.session (immutable interface)
- MUST: Subscribe recorder/spectators before SESSION_START emission
```

**Not This** (verbose alternative):
```markdown
### Console(*, config=None, seed=None, recorder=None)

**Inputs**:
- `config` (SessionConfig, optional): Session configuration for paths, logging, defaults...
- `seed` (int, optional): Override for session seed. Precedence: seed parameter > config.seed...
- `recorder` (Recorder, optional): Recorder instance for match/event recording...
[etc - duplicates type information, harder to scan, bloats spec]
```

---

## 5. Good vs Bad Patterns (Examples)

| Section | ✅ Lean & Effective | ⚠️ Verbose Anti-pattern |
|---------|-------------------|-------------------------|
| Purpose | “AgentDeck facade ensures deterministic batch execution and spectator scoping for researchers running experiments.” | “This spec describes AgentDeck.” |
| Parameters | `seed: Session seed (overrides session.seed)` | Multi-line prose explaining the same rule in detail |
| Data Flow | `Init: Facade → Console (config/seed) → SessionState + SESSION_START` | Nested sub-bullets with lengthy prose |
| Examples | 3 focused snippets covering minimal, common, replay | 5+ examples with overlapping coverage |
| Testing Strategy | “Replay parity → verify recorded vs replayed streams match” | “Write tests for replay.” |

Use these patterns as litmus tests while drafting.

---

## 6. Maintaining These Guidelines

Follow the approved contribution workflow in
[CONTRIBUTING.md](../CONTRIBUTING.md). Proposed changes to specification policy
remain separate from the current contract until reviewed and approved. Record
review history in commits and review artifacts; keep this document focused on
the active authoring guidance.
