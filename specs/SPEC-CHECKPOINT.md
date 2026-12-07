# SPEC-CHECKPOINT v0.1.0

> Status: Final
> Version: 0.1.0
> Review State: Approved under delegated maintainer authority
> Audience: Callers continuing interrupted local matches; execution maintainers
> Last Updated: 2026-11-17

## 1. Purpose and scope

A caller can persist and resume one partially completed turn-based Match in a
new process, retaining its execution identity, prior dialogue, random state,
provider-call custody, and Record prefix. This is execution continuation under
`SPEC.md` §3, not replay or a new Match with a copied game state.

The first version supports the built-in TurnLoop and Games explicitly declaring
`CHECKPOINT_SUPPORT = "canonical-state-v1"` on their concrete class. This capability
promises that all mutable match state is in the canonical JSON game state, all
configuration is in `describe()`, all randomness uses the supplied RNG, and hooks
have no external effects requiring restoration. Inherited declarations do not
opt subclasses in. FixedDamageGame and VariableDamageGame make
this declaration. Custom Games without the declaration, or overriding the built-in
run mechanic, fail before provider work. Declared source must be fingerprintable;
the declaration is an author contract, not proof that arbitrary code is pure.

Supported Players are exact MockPlayer, OpenAI, Anthropic, and Google concrete
types with built-in action/reasoning controllers and text renderer. A standard
Recorder without custom collectors is required (AgentDeck supplies one by default).
Custom Players/controllers/renderers, prompt callables/providers, simultaneous
mechanics, and parallel execution fail closed. Hosted execution and Research are
out of scope.

## 2. Public contract

### `Console.run_checkpointed(game, players, *, checkpoint, resume=False, seed=None) -> MatchResult`

- Accept: caller-owned checkpoint file path, supported Game and ordered Players;
  a durable provider-call journal when any Player uses a provider.
- Perform: start one Match or resume the persisted Match at its last complete
  turn boundary. Persist the first boundary after successful handshakes, then
  after every fully committed turn. The caller supplies fresh equivalent
  components and credentials on resume; the artifact never instantiates code.
- Return: the usual MatchResult with checkpoint/continuation provenance.
- Emit: normal Match events for new work. Resume does not repeat setup,
  handshakes, completed turns, or prior events to live spectators.
- Raise: `CheckpointError` for unsupported components, corruption, concurrent
  writers, incompatible configuration/version, unavailable custody, unsafe
  recovery windows, or a completed checkpoint. Validation precedes provider work.
- The AgentDeck facade exposes the same operation with the same MatchResult.
- A fresh start refuses an existing checkpoint. Resume refuses a missing one.
- A completed checkpoint is not executable again. This API executes one Match;
  batch scheduling remains under the existing Console/Assembly contracts.

## 3. Persistent data and boundaries

The versioned strict-JSON checkpoint contains the complete game state and next
turn position; Match/Batch/seed and original session identities; RNG state;
player ordering and cost baselines; Player conversation histories, exchange
sequence, last exchanges, Mock action cursor or LLM usage counters; canonical
runtime events and Recorder state; component configuration/source identities;
and provider journal identity plus the included attempt identities and facts.
Every persistence boundary, including initialization and finalization, rejects
known provider credentials before writing; executable state is never silently
redacted or rewritten. An initialization rejection precedes provider dispatch.
Custom Game source identity covers the scope reported by `describe_version()`;
author-declared helper module closures remain the author’s responsibility.
A digest detects accidental corruption; it does not authenticate hostile input.
Game state MUST preserve its meaning through a strict JSON round trip; tuple
values and non-string object keys are rejected instead of silently normalized.
Writes MUST be atomic and durable before continuation starts another turn.
A process-scoped exclusive writer lock prevents concurrent continuation of the
same checkpoint path. Provider Matches additionally hold an exclusive lock keyed
by Match identity in the shared durable custody directory, before validating
resume custody and until the execution exits. Distinct copies of a checkpoint
cannot race provider work. An inactive backup remains usable with its original
journal; newer dispatch facts still reject stale snapshots after the lock releases.
For local Mock-only Matches the writer claim is scoped to the checkpoint path;
copies represent caller-controlled local branches without external inference.

The first supported boundary is after all handshakes complete. An interrupted
initialization is identified and rejected; setup and handshake are not silently
reissued. After a boundary, deterministic local turn work can be discarded and
re-executed from its saved inputs only while no newer provider dispatch exists.

**CP1 Complete restoration:** Resume restores all supported mutable execution
state, including full hidden game state, prompt history, sequence/cursor,
usage/cost counters (including unknown totals and known subtotals without zero
coercion or double counting), RNG state, ordering, and Record prefix. It MUST NOT call
Game.setup or re-run a completed handshake/turn.

**CP2 Custody:** A provider Match requires durable custody. Every attempt already
included in the snapshot MUST still exist with identical facts. A newer
`dispatch_started`, `response_committed`, or dispatched `attempt_failed` entry
for this Match makes resume fail with call identity and custody state. A committed
response remains inspectable in the journal and is NOT retried. This version
does not reconstruct a partially consumed response. Undispatched attempts may
be abandoned without implying that a provider call occurred.

**CP3 Compatibility:** Resume requires the checkpoint schema, AgentDeck/Python
runtime identity, versions of the provider SDKs actually used, Game source identity, execution source-tree content digest (Python source only;
generated/runtime artifacts excluded), concrete component identities, effective
Game/Player/prompt/controller/renderer configuration, and execution policy to
match. Credentials and output locations may change. Unsupported or malformed
state fails before new provider dispatch.

**CP4 Record integrity:** Resume retains Match identity, original event timestamps
and payloads, prior calls and usage exactly once. A continuation Record is written
in the receiving Console's Record directory and links the original Record path,
checkpoint digest, and recovery session. An existing destination is refused;
prior Records, including any failure suffix after the boundary, are never
rewritten or deleted. New events carry the recovery session context, making
process provenance visible. Before new turn work, the receiving Batch durably references the restored
Record prefix as a mutable continuation, without re-emitting `MATCH_START`.
The embedded prefix is the authority for continuation;
a prior Record with extra events remains separate inspectable evidence.

**CP5 Honesty:** Checkpoints with completed or pre-boundary initialization status
cannot resume. Errors after a safe boundary do not invent successful transitions.
Before conclusions begin, the checkpoint enters `finalizing`; interruption in
that window is rejected even for local Players, so a completed Match cannot
become an executable boundary. A final checkpoint is marked complete only after
normal finalization and verified terminal Record/Batch delivery. A known required
Recorder handler failure rejects the next checkpoint boundary before further
turn work; an incomplete terminal delivery leaves the non-resumable `finalizing`
guard and raises `CheckpointError`. Both `finalizing` and `complete` are non-resumable.

## 4. Interaction and errors

Console → supported composition validation → checkpoint writer claim → existing
Match lifecycle → MatchRuntime boundary → durable snapshot. On resume:
checkpoint validation + journal comparison → restore runtime/Player/Recorder →
TurnLoop from saved boundary → normal conclusion and final Record.

`SPEC-MATCH-RUNTIME` owns the boundary hook; `SPEC-GAME-MECHANIC-TURN-BASED` owns
when a turn is complete; `SPEC-PROVIDER-CALL-CUSTODY` owns provider attempt facts;
`SPEC-RECORDER` owns canonical Record shape. The checkpoint does not replace any
of these authorities. Diagnostics identify the incompatible component/field or
unsafe call without exposing credentials. Artifact I/O errors propagate and
halt execution rather than continuing without the requested guarantee.

## 5. Acceptance evidence

- Interrupt a Mock Match after a durable nonterminal boundary, recreate all
  components in a separate process, and compare final state, action sequence,
  RNG behavior, dialogue and preserved event prefix with uninterrupted execution.
- Exercise built-in LLM composition with an offline provider stub: resume from a
  safe boundary with restored history/usage; no prior dispatch is repeated.
- Reject ambiguous dispatch, committed-but-unincorporated response, missing or
  modified included custody, incompatible source/config/runtime/schema, malformed
  state, nonfinite JSON, unsupported components, and concurrent writers before
  another provider dispatch.
- Verify every prior Record remains byte-identical, continuation usage counts
  each call once, no duplicate handshake occurs, and final completion is terminal.
- Verify an interrupted initialization and a missing/existing path fail clearly.

## 6. Example

```python
from agentdeck import AgentDeck
from agentdeck.games.examples.fixed_damage import FixedDamageGame
from agentdeck.players import MockPlayer

# Use a fresh AgentDeck session/output directory when resuming.
with AgentDeck() as deck:
    result = deck.run_checkpointed(
        FixedDamageGame(), [MockPlayer("A"), MockPlayer("B")],
        checkpoint="agentdeck_runs/match-checkpoint.json", seed=42,
    )
# After process interruption, recreate the same composition and pass resume=True.
```

## 7. Rationale

A bounded supported composition makes restoration verifiable. Durable custody
is necessary because a saved game state alone cannot establish whether an
external request ran. Rejecting returned-but-unincorporated responses preserves
custody truth while avoiding an unproven general replay protocol. A new Record
destination preserves both the canonical continued prefix and any observed
post-boundary failure evidence without rewriting historical artifacts.
