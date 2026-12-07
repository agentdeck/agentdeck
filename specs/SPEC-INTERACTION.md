# SPEC-INTERACTION: resolved participant interaction

Status: Approved for implementation, 2026-09-22.
Version: 1.0.0. Consolidated public contract; deterministic coverage accompanies the implementation.
Authority: maintainer approval of the interaction wave and consolidated public release.
Audience: Game, Controller, Player and integration authors.

## Responsibility and public surface

The opt-in `contract-v1` path removes independent declarations of the current
response format and choice set. It does not establish experimental validity.
Legacy Games and Players retain their existing composition and parsing semantics.

`Choice(action: str, label: str = "")` declares a concrete permitted attempt.
Action identifiers use the existing ACTION token vocabulary; arguments may be
encoded as concrete choices (SEND_2, MOVE_C5_A3_C1). Labels are participant-visible
descriptions, not alternate parsers. Invalid identifiers and case-colliding choices
are rejected. An empty choice set at a requested decision is a local error; the
Game must instead terminate or schedule a participant that can act.

`ChoiceGame(TurnBasedGame)` supplies the standard onboarding template and opts
into this path. Authors implement `get_choices(player_view, player)` in addition
to the ordinary state, rules and filtered view. This declaration replaces global
allowed actions for the standard path. It receives the already filtered view,
not observer state, and must be pure. Static choices are a constant return value.

`Controller.resolve_response_contract(phase, choices=())` returns an immutable
`ResponseContract` or None for unsupported composition. Built-in ActionOnlyController
supports the native acknowledgement and finite choices. Unsupported overrides
must not inherit a claim of verification solely through their base class.

`ResolvedInteraction` preserves occurrence identity, participant, phase, turn,
filtered view and resolved response contract. `as_dict()` returns detached JSON.
Its content is immutable; parsing and presentation receive this same resolution.
`Player.decide(..., interaction=None)` and Console decision brokerage accept it
explicitly. The default None retains legacy signatures/behavior at call sites.

`preflight_assembly(entrypoint, prepared, output_root=..., scenarios=...)` exercises
disposable components using synthetic SDK transport. The caller must enforce
process/network isolation. It returns a source/plan-bound report, not a gameplay
result or permission to spend. Default coverage includes handshakes and the first
reachable decision; directed scenarios can extend coverage. No simulation Record
is represented as observed model behavior.

## Invariants

1. Resolve view and choices once per offered interaction. Consumers do not
   re-query the Game, consume RNG, or reconstruct a past resolution. Controller
   objects do not carry a mutable current-position binding.
2. The response contract generates the mandatory current-phase response block
   and interprets the response. The Player appends that block independently of
   authored template placeholders. Free prose may remain semantically contradictory;
   the guarantee covers structured protocol alignment, not every natural-language claim.
3. The handshake may describe future gameplay syntax. Only the response demanded
   now is subject to the current-phase contract. Past history may contain old blocks.
4. The effective SDK request must preserve the current block and choices in the
   current user message before dispatch. Missing/swapped content fails locally,
   without claiming remote delivery or retrying the provider.
5. Keep raw response, whole-format compliance, resolved action and choice legality
   distinguishable. Preserve native normalization/tolerance and failure policies.
   A parsed action outside the offered set is never applied on the standard path.
6. Permitted attempt is not successful outcome. Hidden-state checks cannot remove
   legitimate unsuccessful attempts. A later resource conflict belongs to the Game,
   not a format retry. No new simultaneous scheduling is introduced.
7. Transport retries retain interaction identity; parsing retries retain the offered
   choices while the position is unchanged. Attempts and any changed prompt remain
   separately recorded. Per-worker copies cannot overwrite another interaction.
8. Preflight assertions cover phase selection, rendered/SDK content, valid and
   invalid response examples, and preserved exchanges. A synthetic OK accepted
   by a validator alone is insufficient. Unsupported, failed, missing and passed
   obligations remain distinguishable. Required missing/failed checks block the
   standard candidate; unsupported custom behavior is not certified.
9. Preflight state, RNG, clients, memory and outputs are separate from execution.
   No library guarantee of OS isolation: products run it without network,
   credentials, provider/human broker or writable authoring sources.
10. Records preserve resolved material and identity, including failure paths.
    Inspection uses those bytes; missing legacy fields remain absent. Protocol,
    Core, sources and configuration identify new experimental conditions.
11. Conclusion is separate and optional; no terminal action/provider call is
    introduced for display. Custom conclusion coverage remains explicit.

## Dependencies, errors and acceptance

This contract amends SPEC-GAME, SPEC-CONTROLLER, SPEC-PLAYER,
SPEC-PROMPT-BUILDER, SPEC-GAME-MECHANIC-TURN-BASED, SPEC-LLM,
SPEC-RECORDER and SPEC-PREPARATION-CONFIGURATION only for `contract-v1`.
It follows SPEC.md separation of Game semantics, mechanical execution truth and
downstream research interpretation. No product-specific policies enter the Core.

`InteractionContractError` is a local non-retryable configuration/integrity error.
Ordinary participant parsing failures keep the existing failure policy. A contract
integrity failure discovered after a response uses the preserved parse-failure
event with `contract_integrity_error=true` and forces abort without retrying the
participant; response, composition and provider evidence remain attached. Unsupported
custom paths expose explicit scope and remain usable through legacy interfaces.

Acceptance includes real serial/worker paths and SDK adapters, deliberately wrong
phase/omitted block, removed SDK block, parser accepting unavailable choices,
single-resolution counters, hidden-state equivalence scenarios, parsing tolerance,
retry identity, preflight/execution isolation, history, terminal behavior, custom
overrides and byte-preserved frozen references. Mutations must fail against the
claimed guarantee, independently from canonical positive examples.

## Completion amendment — approved 2026-09-24

The maintainer approved completing the existing wave after the frozen campaign.
`ReasoningController` participates in the same finite-choice resolution as
`ActionOnlyController`. It requests and preserves a stated rationale; native
parsing tolerance remains unchanged, including resolvable actions with missing
rationale marked noncompliant. A stated rationale does not certify cognition.

`AgentDeckConfig(interaction_protocol="contract-v1")` opts a new composition into
native phase protection independently of its Game mechanic. The default None is
omitted from historical identity and preserves old behavior. `ChoiceGame` remains
an implicit opt-in for compatibility. Resolve controller support independently
for handshake and turn; overrides of one phase do not grant or remove another
phase's guarantees. Unsupported acquisition/dispatch overrides remain explicit.

Console resolves a missing turn interaction at its actual decision boundary,
including custom mechanics using that boundary. A Game's `get_choices` takes the
already filtered view once; otherwise the declared fixed `allowed_actions` is the
vocabulary covered, not a claim of dynamic availability. The report records this
scope. No action-success oracle or new scheduler is introduced.

Preflight reports coverage per exercised player/phase. Native handshake checks
remain mandatory even if turns are unsupported. Directed synthetic responses may
exercise a custom turn without certifying it. Unsupported turn coverage must not
be confused with a broken native phase or inherit a passed label. Records,
SDK block checks and per-phase guards use the actual path, with isolated state.

Completion acceptance: rationale/action switch with identical Game; custom
mechanic with missing authored acknowledgement placeholder; combined rationale,
custom mechanic and late history; overridden phase rejection without loss of
independent native coverage; existing native tolerance/frozen-reference gates.

## Consolidated provider coverage

Native text contracts cover OpenAI, Anthropic, Gemini, and Ollama adapters.
Synthetic preflight replaces their SDK transports and records that no dispatch
occurred. Separate TARGET fields and TypeSafe structured Choice answers are
outside this finite text protocol; phase coverage reports them as unsupported
rather than certifying a different parser. Legacy sessions retain their behavior.
