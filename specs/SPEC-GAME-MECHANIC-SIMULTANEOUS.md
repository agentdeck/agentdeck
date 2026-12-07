# SPEC-GAME-MECHANIC-SIMULTANEOUS: Simultaneous Decision Phases

> Status: Final
> Version: 0.1.0
> Last Updated: 2026-10-31
> Implementation: Implemented
> Review State: Council-approved under delegated maintainer authority, 2026-10-31
> Audience: Game authors, mechanic contributors, Record and spectator maintainers

## 1. Purpose

Game authors need to collect one decision from each of 1..N selected Players
against individually filtered views of the same committed state, then apply the
complete set in one Game-owned resolution. They must be able to use this
mechanic through public APIs and compose phases inside `Game.run()` without
recreating Player lifecycle, policy handling, evidence capture, or RNG plumbing.

Simultaneity describes information and state semantics. Player calls MAY run
sequentially. It does not promise concurrent requests or equal response times.

## 2. Scope and Responsibilities

- `SimultaneousGame` supplies the stock repeated-phase mechanic. Games own
  participant selection, views, joint rules, terminal status, and domain events.
- `SimultaneousLoop` executes one or repeated phases using `MatchRuntime`.
- Runtime and Console retain infrastructure ownership: Player calls, policy
  handling, event emission, canonical Records, provider-call custody, lifecycle,
  match limits, and failure finalization.
- Spectators distinguish decision collection from committed resolution.
- `SPEC.md` §3.1–3.4 apply: ordinary dictionaries, direct composition, filtered
  Player views, and passive observation. Research remains downstream.
- Non-goals: real-time input, schedulers, asynchronous suspension, a workflow
  language, checkpoint/resume, team or goal models, generic winner taxonomies,
  domain-specific modes, and changes to historical Records.

## 3. Terminology and Invariants

A **phase** is one selected participant set, one frozen source state, a private
collection of decisions, and at most one committed joint resolution. A
**decision slot** belongs to one selected Player in that phase. A **resolution**
is the single validated state transition that applies the collected set.

1. **SM1 Snapshot isolation**: Every selected Player view MUST derive from an
   independent copy of the same phase-start snapshot. All views MUST be
   prepared and independently copied before the first Player call. Neither
   earlier responses nor changes to a view may affect another current-phase
   view, context, prompt, or conversation.
2. **SM2 Private collection**: The Game resolver MUST NOT receive a partial
   collection. Player conversation remains scoped to that Player and match.
   Decisions MAY be observed immediately through privileged execution Records
   and spectators; this does not make them Player-visible information.
3. **SM3 Joint commit**: The resolver runs exactly once after all selected slots
   are accepted or explicitly skipped. Resolution works on a copy; its returned
   or mutated state MUST validate before commit. No partial resolver mutation
   becomes the final or recorded committed state.
4. **SM4 Evidence before continuation**: Each accepted decision MUST be emitted
   and captured before requesting another Player or invoking resolution. Failed
   parsing and unavailable responses retain their existing exact interaction
   and provider-attempt evidence. A later failure MUST NOT erase earlier facts.
5. **SM5 Distinct facts**: N completed decision slots produce N canonical decision
   `GAMEPLAY` facts (accepted actions or explicit skipped-policy markers) and at most one `PHASE_RESOLVED` fact. Decisions alone MUST
   NOT be interpreted as N applied actions, no-op actions, or N transitions.
6. **SM6 Public composition**: Game authors MUST NOT need Console internals,
   EventBus access, private Recorder methods, or a special Player subtype.
7. **SM7 Determinism**: Participant selection and joint resolution use distinct
   labeled RNG streams. Decision RNG identity depends on phase and Player
   identity, not response timing, retry count, or incidental call ordering.
8. **SM8 Lifecycle preservation**: Console performs the existing mandatory
   handshakes and configured conclusions for every Player type. Existing
   provider retry, custody, cost uncertainty, and free-Player provenance remain
   authoritative.
9. **SM9 Failure truth**: An unfinished or rejected phase has no resolution
   fact. Failure finalization uses the last committed state and preserves
   original failure class and context. It MUST NOT invent actions or winners.
10. **SM10 Compatibility**: Untagged `GAMEPLAY` events retain their existing
    combined decision/transition interpretation, including historical events
    whose `mechanic` already says `simultaneous`.

## 4. Public API

`SimultaneousGame`, `SimultaneousLoop`, and the existing `TurnResult` MUST be
available through documented public package exports. The existing `Game`,
`Player`, `ActionResult`, `TurnContext`, and `MatchRuntime` contracts remain the
composition boundaries.

### 4.1 `SimultaneousGame(Game)`

```python
class SimultaneousGame(Game):
    def run(self, runtime: MatchRuntime, players: list[Player]) -> TurnResult: ...

    def get_phase_players(
        self, state: dict, player_names: list[str], *,
        rng: RandomGenerator, match_context: MatchRuntime,
    ) -> list[str]: ...

    def resolve_actions(
        self, state: dict, actions: dict[str, ActionResult | None], *,
        rng: RandomGenerator,
    ) -> dict | None: ...
```

**Contract**:
- Perform: `run()` delegates to `SimultaneousLoop.run()`; normal authors supply
  `setup`, `get_view`, `resolve_actions`, and `status`, plus Game descriptions.
- `get_phase_players()` defaults to the complete supplied roster. It MUST
  return a nonempty unique subset by name, in declared collection order.
- `resolve_actions()` receives every selected name exactly once. Values are
  accepted `ActionResult` objects or `None` for an explicit skip. It returns a
  new state or mutates its working state and returns `None`.
- `update()` is not used by this mechanic; the subclass MUST be constructible
  without implementing an unused single-actor update hook.
- The stock simultaneous parse-failure policy is `ABORT_MATCH`, suitable for
  any roster size. Games MAY override the existing policy hook (§7).
- Repeated phases stop when `Game.status(state).is_over` or the phase limit is
  reached. The helper checks status before beginning another phase.
- State-specific instructions and selective disclosure remain in `get_view()`.
  The mechanic MUST NOT add current-phase collected actions to those views.

### 4.2 `SimultaneousLoop(game: Game, runtime: MatchRuntime, players: list[Player])`

```python
class SimultaneousLoop:
    def run(self) -> TurnResult: ...

    def run_phase(
        self, state: dict, participants: list[str] | None = None, *,
        resolve: Callable[..., dict | None] | None = None,
    ) -> TurnResult: ...
```

**Contract**:
- Accept: The exact match Game, runtime, and ordered Player instances. Reject
  empty rosters, duplicate names, and invalid participant sets before calls.
- Construction identifies the runtime mechanic as `simultaneous` before any
  decisions or status checks, including custom `Game.run()` composition.
  `MatchRuntime.mechanic` is a read-only `str | None` provenance property;
  Console consumes it without inspecting Game subclasses or Game names. This
  requires no registry, public declaration lifecycle, or author-side plumbing.
- `run()` reuses a copy of `runtime.initial_state`; if absent, it performs the
  existing setup handoff using `runtime.fork_rng("setup")`. It validates setup
  and repeatedly executes `run_phase()`.
- `run_phase()` first checks Game status. An already terminal state returns
  unchanged without Player or resolver calls and without truncation. Otherwise
  it executes one phase from a copied `state`. If `participants` is
  absent, it uses `get_phase_players()` when provided, otherwise the full roster.
- `resolve` defaults to `game.resolve_actions`. A custom `Game.run()` MAY supply
  a callable with the same `state, actions, *, rng` contract. Missing or
  non-callable resolution is an authoring error before any Player call.
- Return: `TurnResult(final_state, events, truncated_by_max_turns)`. For one
  phase, `events` contains that phase's emitted structural and domain facts;
  `run()` returns all mechanic facts. Runtime remains the authority for the
  complete match event stream; returning events MUST NOT emit them again.
- A single helper instance owns monotonically increasing zero-based
  `phase_index` for its match. Authors composing one- and multi-Player phases
  MUST reuse that instance. Interleaving independently numbered mechanic
  helpers is outside this contract.
- Before the limit is reached, a requested phase uses one limit unit regardless
  of participant count, policy retries, provider attempts, or skipped slots.
  If already exhausted, return the unchanged state with `truncated_by_max_turns`
  true and make no Player or resolver calls.
- A successfully resolved final-budget phase returns truncation true when
  Game status remains nonterminal. A phase that makes the Game terminal on
  its final permitted resolution completes normally with truncation false.
- A custom run returning a nonterminal state before the phase limit records
  `metadata.outcome="incomplete"`; no winner or draw is inferred.
- Custom `Game.run()` retains ordinary Python control flow and chooses which
  phases to execute. No declarative workflow, registry, or scheduler is needed.
- The helper binds/restores Game event facilities through runtime-supported
  boundaries even when a Player, view, resolver, or validation fails.

### 4.3 Runtime infrastructure additions

```python
# Read-only; None until an executing helper identifies its mechanic.
MatchRuntime.mechanic: str | None

MatchRuntime.get_player_action(
    player_view: dict, player: Player, *,
    turn_context: TurnContext, extras: dict | None = None,
) -> ActionResult

MatchRuntime.record_decision(
    *, player: str, state: dict, action: ActionResult,
    turn_context: TurnContext, decision_id: str,
) -> None

MatchRuntime.record_phase_resolution(
    *, phase_index: int, participants: list[str], decision_ids: list[str],
    skipped_players: list[str], state_before: dict, state_after: dict,
    rng_label: str,
) -> None
```

**Contract**:
- `get_player_action()` owns the existing Player/Controller policy broker for
  the runtime's exact Game in sequential and isolated worker execution. It
  preserves all interaction metadata and original exceptions.
- `record_decision()` uses the canonical gameplay builder and emits the
  simultaneous decision variant in §5. It MUST NOT apply the action.
- `record_phase_resolution()` emits the structural transition in §5, validates
  reference integrity, and establishes its state as the latest committed state
  available to match failure finalization.
- Existing `record_turn()` and sequential payloads retain their signatures and
  behavior. New mechanics MUST use runtime public methods for infrastructure.
- Recording remains subject to `SPEC-RECORDER` persistence guarantees.
  Decisions MUST survive subsequent normal execution errors in the match
  artifact. Isolated workers may buffer events until returning their artifact;
  this mechanic does not promise hard-kill survival, fsync, a fail-closed
  Recorder, durable transactions, or checkpoint guarantees.

## 5. Canonical Execution Facts

### 5.1 Decision `GAMEPLAY`

The existing canonical required fields remain present, with these additions:

```python
{
    "mechanic": "simultaneous",
    "step_kind": "decision",
    "phase_index": 0,
    "decision_id": "<match-local stable identity>",
    "decision_status": "accepted",
    "player": "Alice",
    "state_before": {...},
    "state_after": {...},
    "turn_context": {...},
    "action": {"value": "A", "reasoning": None, "metadata": {}},
    "interaction": {...},
}
```

- `state_before == state_after` describes the unchanged committed snapshot at
  collection. These are NOT before/after application of this Player's action.
- Only a matching `PHASE_RESOLVED` establishes a joint transition. A decision
  without it is collected and unresolved, including when the match fails.
- `decision_id` is unique in the match, stable for that phase/Player slot, and
  independent of call completion order. Policy retries retain the slot identity
  while each actual provider call retains its own authoritative call identity.
- `TurnContext.turn_number = phase_index + 1`; selected Players share that phase
  number. Each context identifies the exact Player and decision RNG label.
  `TurnContext` gains optional `decision_id: str | None = None`, serialized
  only when supplied; sequential contexts stay unchanged. The shared policy
  broker preserves that identifier on parse-failure facts.
- Action and interaction fields retain `SPEC-GAMEPLAY-EVENT-DATA` semantics.
  No full-state or another Player's decision enters the Player-facing context.
- Parse failures remain `PLAYER_ACTION_PARSE_FAILED` events with the same
  `phase_index` and `decision_id` when known. For `SKIP_TURN`, the existing explicit `__SKIP_TURN__` policy marker MUST
  occupy `action.value`, with `decision_status="skipped"` and
  `action.metadata.parser_success=False`. This records the policy result, never
  a successfully parsed Player action. It MUST NOT be supplied to the resolver
  as a Game action; the resolver receives `None`. The original parse-failure
  event remains present. Accepted actions use `decision_status="accepted"`.

### 5.2 `EventType.PHASE_RESOLVED` (`"phase_resolved"`)

```python
{
    "mechanic": "simultaneous",
    "phase_index": 0,
    "participants": ["Alice", "Bob"],
    "decision_ids": ["<Alice's accepted decision>", "<Bob's accepted decision>"],
    "skipped_players": [],
    "state_before": {...},
    "state_after": {...},
    "rng_label": "simultaneous/phase/0/resolve",
}
```

- This is a framework-owned structural event, emitted exactly once after a
  successful joint commit. It is not a Game-specific domain event.
- `participants` preserves declared collection order. `decision_ids` references
  all completed slots for that phase in participant order, including
  explicit skipped-policy markers; `skipped_players` identifies exactly those
  selected slots marked skipped.
- It carries no `player`, `action`, `interaction`, raw response, usage, or cost.
  Those facts remain exclusively with the originating interaction events.
- The `state_before` snapshot equals the decisions' shared snapshot;
  `state_after` is the validated joint result. A successful unchanged resolution
  remains a real resolution fact. Failed resolution emits no such fact.
- Snapshots follow the same private-key sanitization as canonical gameplay.
- Event and context carry the same `phase_index`. Domain events associated
  with the phase retain this index and MUST NOT substitute for resolution.

### 5.3 Counts, limits, and order

- `max_turns` limits phase starts, not Player calls or accepted decisions.
- Existing `decision_count` continues to count recorded `GAMEPLAY` occurrences.
- Existing `turns` continues to count distinct recorded
  `turn_context.turn_number` values. For this mechanic it means phases with at
  least one recorded decision or skipped-policy marker; it is not a completed-resolution count.
- Simultaneous match metadata adds `resolved_phase_count`, the number of
  `PHASE_RESOLVED` facts. An all-skipped resolution still has recorded policy
  markers and one resolved phase. Failed collection can have decisions and
  zero resolved phases. Consumers MUST label these counts accurately.
- Player collection order is recorded as execution order. It MUST NOT be
  presented as a first-move advantage or invented first acting Player.
- Events are emitted in observed call order and replay preserves that order.
  Incidental call order MUST NOT change views, decision RNG identity, or the
  resolver's declared participant ordering. Determinism assumes identical
  Player responses, Game configuration, seed, and participant selection.

## 6. RNG and Data Flow

The labeled streams are:

- `simultaneous/phase/{phase_index}/participants` for participant selection.
- `simultaneous/phase/{phase_index}/decision/{roster_index}` for each decision,
  where `roster_index` is the Player's stable index in this match's roster.
- `simultaneous/phase/{phase_index}/resolve` for joint Game resolution.

Each stream MUST derive from the match seed via runtime labeled forks without
consuming another stream. A retry does not change phase or resolution RNG.
Game-owned randomness within the resolver follows the existing deterministic
Game contract; provider responses remain external inputs.

```text
Console setup + handshakes -> Game.run(runtime, players)
  -> freeze state -> select participants -> prepare isolated views
  -> Player/Controller pipeline per selected slot
     -> accepted decision GAMEPLAY or existing failure evidence
  -> complete actions mapping -> Game resolver -> validate -> commit
  -> PHASE_RESOLVED -> next phase or Console conclusions + MATCH_END
```

## 7. Failure and Policy Behavior

| Condition | Required behavior |
|---|---|
| Invalid participants/resolver | Raise `ValueError` or `TypeError` before any Player call; name the invalid participant or missing resolver and include match/phase context. |
| View preparation fails | Stop before calls; propagate the original exception with match/phase/Player context. No resolution. |
| `SKIP_TURN` | Keep the exact parse-failure event and explicit skipped-policy marker; supply `actions[player] = None` to the joint resolver. Do not call single-actor `update` or invent a default action. Other selected slots proceed. |
| `RETRY_ONCE` | Reinvoke only that Player once with the same filtered snapshot and slot context. Preserve both interactions; a second parse failure forces `ABORT_MATCH` as today. Previously accepted decisions are not called again. |
| `ABORT_MATCH` | Stop collection; emit no resolution; preserve the last committed state and existing aborted match semantics. |
| `FORFEIT` | Supported only when the complete match roster has exactly two Players. Preserve the existing losing Player, sole opponent winner, and Game forfeiture hook. Other roster sizes fail explicitly without selecting an arbitrary winner. |
| Provider response unavailable, reader error, interruption | Preserve existing failure class and attempt/custody evidence. Stop collection; no synthetic decision, retry beyond declared policy, or resolution. |
| Resolver/type/validation failure | Keep every collected decision. Discard working-state mutations; emit no resolution. Preserve the original error with match/phase context. |
| Failure in a later phase | Finalize from the latest committed joint state, never from a stale setup snapshot or a partial working state. |

The helper MUST preserve bindings and annotate errors without replacing their
classes. Existing Console/worker failure envelopes, provider-call journals,
interruption semantics, and unknown-cost handling remain authoritative.
Forfeit hooks MAY enrich the terminal state according to `SPEC-GAME`; this is
terminal lifecycle handling, not a successful joint resolution.

## 8. Record, Replay, and Observation

- Recorder persists decision and resolution payloads verbatim in event order,
  progressively flushing both structural fact types. It retains earlier facts
  and incomplete-match outcomes when a later slot fails.
- Replay re-emits the exact recorded facts; it MUST NOT call Players, execute
  Game resolution, or infer missing transitions from a collection of decisions.
- Match Surface retains one decision frame per recorded decision or skipped-policy marker and a distinct
  resolution entry with source-event provenance, phase link, participant and
  decision references, and one state delta. Decision frames link to their
  resolution when present; unresolved collection remains visibly unresolved.
  Match Surface adds `document.resolutions`, whose entries preserve the
  canonical resolution payload plus `state_delta` and `source_event`.
  Simultaneous decision frames preserve `step_kind`, `decision_id`, and
  `decision_status`; links use `phase_index` and `decision_ids`. Joint deltas
  MUST NOT be copied into individual decision frames.
  Existing Match Surface sinks MUST NOT acquire a new mandatory callback; any
  live resolution callback is optional.
- Debug Viewer preserves ordinary decision navigation and exact prompt,
  response, controller, and provider-call inspection. It presents the shared
  joint resolution through its existing event/evidence inspection, without
  attributing that transition to one individual decision.
- Stats and Reporter distinguish recorded decision slots, observed phases, and
  resolved phases. They MUST NOT count resolution as another Player action,
  provider call, or charge; no-winner completion MUST NOT be labeled a draw
  merely because a simultaneous Game returns `winner=None`.
- Normal simultaneous completion sets existing `metadata.outcome="completed"`;
  max-limit truncation sets `metadata.outcome="truncated"`. A null winner with
  either explicit neutral outcome means no winner declared, not a declared
  draw. Generic consumers use these authoritative fields rather than Game
  state heuristics or mechanic-name checks. Existing failure outcomes and
  historical Records without this explicit neutral outcome retain their
  existing interpretation; `GameStatus` gains no outcome taxonomy.
- Unknown/inapplicable provider activity stays unknown/inapplicable. Record,
  Match Surface, batch summaries, Study receipts, and cost Measures MUST not
  double-count parse-failure retry evidence or joint resolution.
- Untagged historical events retain their existing presentation and accounting.
  New projections MUST branch on `step_kind="decision"`, not the mechanic slug
  alone. This change does not migrate or rewrite existing Records.

## 9. Examples

### Minimal Game

```python
from agentdeck import ActionResult, GameStatus, SimultaneousGame

class SharedChoice(SimultaneousGame):
    instructions = "Choose A or B. Choices are revealed together."
    allowed_actions = ["A", "B"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def setup(self, players, seed):
        return {"choices": {}, "done": False}

    def get_view(self, state, player):
        return {"choices": state["choices"], "player": player}

    def resolve_actions(self, state, actions, *, rng):
        return {"choices": {p: a.action if a is not None else None
                            for p, a in actions.items()}, "done": True}

    def status(self, state):
        return GameStatus(is_over=state["done"])
```

### Ordinary Python phase composition

```python
# Within a Game.run() override; the Game defines these resolver methods.
def run(self, runtime, players):
    loop = SimultaneousLoop(self, runtime, players)
    # Console owns setup and handshake; its initial_state is the handoff.
    state = runtime.initial_state
    proposal = loop.run_phase(state, [players[0].name], resolve=self.propose)
    if proposal.truncated_by_max_turns or self.status(proposal.final_state).is_over:
        return proposal
    return loop.run_phase(proposal.final_state,
                          [p.name for p in players], resolve=self.resolve_actions)
```

A custom phase collection can contain one Player even when the complete match
contains many. The helper preserves the same evidence, privacy, RNG, and commit
semantics for both phases.

### Explicit skip policy

```python
from agentdeck.core.types import ParseFailurePolicy

def on_action_parse_failure(self, player_name, error, turn_context):
    return ParseFailurePolicy.SKIP_TURN

# The resolver decides what a missing choice means for its own Game rules.
# The framework supplies None and retains the exact failed response.
```

Snapshot isolation scopes decision collection. Handshake and Conclusion retain
their existing Player contracts. In particular, a Conclusion template using
`{game_view}` renders the final state rather than reusing `Game.get_view()`.
When final-state information must remain private, configure an outcome-only
Conclusion template or disable Conclusion; do not assume decision-view
filtering controls that separate lifecycle input. A provider-free response
source interrupted before returning does not currently supply the same exact
attempt-input custody as provider-backed calls; preceding recorded decisions
and the failure remain available.

## 10. Testing and Acceptance

| Coverage | Required evidence |
|---|---|
| SM1–SM3 public journey | A Game built only from documented public imports completes 1-Player and N-Player phases; every view is separately filtered from one snapshot and exactly one resolver receives the complete set. |
| SM1 mutation/privacy | Deliberately mutating views and earlier Player implementations cannot leak current choices or secrets to later Players. A later phase may see only what Game rules reveal. |
| SM4–SM5 counts | Three Players over two phases yield six decision facts and two resolution facts, six decision frames, two resolution entries, and two state deltas. |
| SM4, SM9 partial failure | First Player succeeds, later Player fails: first exact prompt/response/call survives in live events, disk Record and replay; no joint resolution or fabricated action; final state remains committed. Repeat after an earlier successful phase. |
| SM3, SM9 resolver failure | Mutating resolver then raising, returning wrong type, or failing validation retains all decisions and the unmodified committed state; no false resolution. |
| SM7 determinism | Same seed/responses yields identical views, labeled RNG results, joint state, and factual payloads apart from identity/timing; changing incidental call order does not change resolution RNG. |
| SM8 policy/lifecycle | Provider-free, Human with injected reader, and stubbed built-in provider adapters use mandatory handshake and configured conclusions. Cover skip, retry success, retry exhaustion, abort, two-Player forfeit, unsupported forfeit, and all-skipped resolution. Skip markers remain explicitly unparsed and do not duplicate authoritative provider usage. |
| Limits/composition | Reuse one helper for one-Player then multi-Player phases; no new calls after max_turns; terminal final permitted phase is not truncated; no implicit split of N participants at a decision budget boundary. |
| Record/replay parity | Live, in-memory replay, disk replay, Match Surface and Debug Viewer preserve per-decision and joint resolution provenance, incomplete-phase meaning, and exact Player interaction fields. |
| Costs | Accepted calls, parse retries and failed provider attempts are counted according to existing call identity/coverage; resolution contributes no call or charge. Study receipt and total-cost Measure agree with authoritative match metadata. |
| SM10 regressions | Existing sequential tests, fixtures and historical Records remain unchanged. Untagged simultaneous fixture remains inspectable. Sequential and isolated worker paths agree. |
| Independent validation | Fresh tests authored from the approved contract by a reviewer who did not implement the mechanic exercise custom Game composition, privacy, errors and consumer output. |

## 11. Design Rationale

- Per-decision `GAMEPLAY` preserves the canonical action/interaction pipeline
  and immediate custody; a separate structural resolution avoids duplicating
  paid responses or pretending several individual actions changed the state.
- Explicit `step_kind` preserves historical meaning without rewriting Records.
- One reusable phase helper supports composition with ordinary Python while
  keeping this capability independent of a scheduler or workflow language.
- `None` for explicit skips gives Games honest missing-decision input without
  imposing domain-specific fallback actions.
- Separate recorded-decision, observed-phase and resolved-phase counts preserve
  existing count contracts while making joint transitions measurable.

## 12. References

- `SPEC-GAME` — Game rules, views, lifecycle hooks, and `run` ownership.
- `SPEC-GAME-MECHANIC-TURN-BASED` — Existing sequential behavior and `TurnResult`.
- `SPEC-MATCH-RUNTIME` — Public infrastructure gateway.
- `SPEC-PLAYER`, `SPEC-CONTROLLER`, `SPEC-PROVIDER-CALL-CUSTODY` — response and attempt truth.
- `SPEC-GAMEPLAY-EVENT-DATA`, `SPEC-OBSERVABILITY` — canonical structural events.
- `SPEC-CONSOLE`, `SPEC-RECORDER`, `SPEC-REPLAY` — finalization, counts, persistence, parity.
- `SPEC-MATCH-SURFACE-PROJECTION`, `SPEC-DEBUG-VIEWER` — consumer semantics.
