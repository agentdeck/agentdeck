# SPEC-DEBUG-VIEWER: Local Execution Inspection

> Status: Approved
> Version: 0.7.0
> Last Updated: 2026-11-01
> Implementation: Implemented
> Review State: Maintainer-approved scope, 2026-10-30
> Audience: Game authors, researchers and AgentDeck contributors

## 1. Purpose

Let a caller understand a recorded Game, compare participant configurations,
locate an interaction and inspect its context, response and state transition
without reconstructing those relationships from whole JSON documents.

## 2. Scope and Responsibilities

This is a local, read-only AgentDeck debugging resource. It consumes the
Core-owned Match Surface projection for gameplay presentation and original
Records as supplementary exact evidence. It follows `SPEC.md` §3,
`SPEC-MATCH-SURFACE-PROJECTION`, `SPEC-RECORDER` and
`SPEC-PROVIDER-CALL-CUSTODY`. The legacy `viewer/` and `SPEC-VIEWER` remain frozen.

The historical standalone baseline is preserved byte-for-byte for comparison;
its ad-hoc Record adapter is historical, not a new canonical projection.

No execution controls, provider calls, runtime changes, product integration,
host-specific installation, publishing or new observation capture are required.
Preserved completed Records are the initial supported export input. Unsupported
or incomplete inputs must be reported explicitly, never relabeled complete.

## 3. Information Contract

- Game: instructions as communicated, mechanics, action vocabulary, recorded
  configuration and scoped implementation identity. Instructions are distinct
  from proof of implementation. Empty configuration does not imply no rules.
  The summary presents values by type: readable scalars, lists and nested
  field/value groups, with original JSON available in the existing detail.
  Preserve authored field names, text, list order and duplicates. Distinguish
  missing, null, empty text, empty collections, false and zero. A null declared
  version may read "Não declarada"; a missing field remains "Não registrado".
- Participants: compare recorded Player, provider, model, Controller, Renderer,
  templates, history and retry policies. Highlight differing fields. Requested
  settings remain distinct from arguments and models recorded per call.
- Call context: present Player instructions separately from conversation
  messages when the Record provides that distinction. Older `system` entries
  may be explained as historically recorded instructions, but their original
  role, position and content remain visible. Do not imply that an internal role
  was sent as that role to the SDK; show the recorded native instruction field
  (`instructions`, `system` or `system_instruction`) when available. Never
  rewrite source Records or infer missing instructions from Game rules.
- Sequence: expose each original event in recorded order; distinguish event
  index, turn, phase, preparation and logs. Selecting gameplay identifies its
  projected frame. Show timing and occurrence counts with their units and scope.
- Interaction: connect before-state, preserved observation, composed context,
  original response, Controller interpretation and recorded transition.
  Keep individual attempt requests separate. Expose the exact source event.
- Outcome: show recorded final state/reason separately from historical selection.
  Distinguish provider completion, format validation and Game effects.
- Accounting: label per-call versus cumulative values, preparation versus turns,
  participant and match totals. Unknown cost is not zero; partial known cost
  remains identifiable. Do not assign call-level usage to each retry.
- Provenance: distinguish recorded evidence, mechanical viewer calculations,
  external files and unavailable evidence. Source code found later does not
  prove historical execution configuration. Display hash assurance/scope.

## 4. Invariants

- D1: Inspection and export MUST NOT execute a Game, invoke a provider, mutate
  Records or modify historical evidence. HTML text and untrusted data MUST be
  escaped; exploration works offline without Python or external assets.
- D2: Gameplay MUST consume Core-produced Match Surface frames. Supplementary
  evidence MUST bind to the correct original event; mismatched frames/Records
  fail export rather than silently associating unrelated evidence.
- D3: Prompt, messages, response, request and source downloads MUST preserve the
  original content. No structured observation may be fabricated from state.
- D4: Controller validation MUST NOT imply Game legality or strategic quality.
  State deltas are mechanical calculations, not inferred causes or analysis.
- D5: Event selection, stepping and evidence links MUST refer to the same source
  and remain stable while inspecting details. An uploaded file MUST NOT inherit
  another file's identity, study labels or statistics merely by sharing an ID.
  Remembered selections MUST be scoped to the exported corpus; opening another
  export on the same browser origin MUST NOT reuse an unrelated match selection.
- D6: Missing settings and evidence MUST be explicit. A parameter absent from a
  Record MUST NOT be filled from current library defaults or local source code.
- D7: Cost and timing MUST retain their declared scope. Zero, unknown, partial
  known subtotal and not-applicable are distinct; retries are not provider calls.
- D8: The UI MUST keep the Debug information coverage, readable at desktop and
  mobile widths, with keyboard-accessible event selection and progressive
  technical details. A custom Game presentation or new navigation framework is
  not required to inspect a Record.
  Playback controls belong to the Execution section, identify their scope as
  recorded decisions and evidence, and remain in normal document flow. No
  page-wide floating or sticky player obscures other chapters or focused content.

## 5. Errors and Compatibility

Export reports unsupported schemas, duplicate identities and projection/source
mismatches before replacing an existing output. New artifacts are written
atomically. Non-gameplay events remain accessible even without projected frames.
Browser uploads of original Record JSON retain exact evidence inspection; new
playback uses a generated bundle with a canonical projection. The UI explains
unsupported playback rather than guessing a projection in JavaScript.

## 6. Acceptance

Verify D1–D3 with unchanged source hashes, offline browser requests and exact
comparison of all included frames, contexts and downloadable Records. Verify
D4/D6/D7 using recorded and deliberately incomplete evidence fixtures: missing
settings, unknown costs, retries and Controller/Game outcomes must not acquire
unsupported assurances. Verify D5/D8 by opening a linked turn, navigating events,
inspecting details and returning on desktop/mobile with stable selection.

The preserved tic-tac-toe experiment is an acceptance corpus, not a hardcoded
engine contract. A caller must find the communicated invalid-action rule,
participant differences, slowest recorded turn, exact context, applied state
transition and recorded terminal reason without reading the entire Record.

Cross-Game acceptance also covers score-based outcomes without a winner,
provider-free observations, multiple decisions sharing a turn, custom events,
and ended Records with no gameplay. Evidence links must reopen the same decision
and participant. State-field names and contents must remain unambiguous, including
empty text, absent values, arrays and keys containing path separators. Long
participant names and expanded payloads must fit the mobile viewport.

## 7. Rationale

Keep execution truth in the engine and use its existing projection; the viewer
owns information presentation. Preserve the current reference before evolving
it. Broader product behavior and runtime distribution remain separate decisions.

## 8. Inspection clarity amendment — approved 2026-10-27

- Primary navigation presents Handshake, decisions and Conclusion. Group lifecycle
  records only by recorded identity, preserving source indices. Failures and Game
  events remain discoverable. A collapsed complete event table belongs to sources.
- Player cards distinguish phase policy, template, recorded origin and observed
  execution. Missing historical policy/origin remains unknown. A template is a
  component of input, not the complete provider context.
- Dates include timezone; durations include units; booleans and collections have
  readable values. Players use comma-separated names. Known mechanic fields are
  technical details, separate from Game-owned final state. Never infer Game meaning.
- Game configuration and environment each have one principal detail. The identity
  card includes session, batch and recorded AgentDeck version; IDs stay copyable.
- Accounting exposes recorded categories and cost lines, their rates and coverage.
  Reasoning/cache subsets are not added twice; historical estimates are not repriced.
- Replay immediately selects the first decision and starts playback. Position is
  zero at the first decision, 100% at the last; one-decision sequences stay at zero.
  Empty sequences disable controls. Previous/next mean one decision, with matching
  labels. Bar, selection, source link and evidence update together.

## 9. Installed export amendment — approved 2026-10-28

The maintainer authorized installed packaging and release hardening.
`agentdeck debug export RECORD... --output FILE.html` and
`agentdeck.debug_viewer.export_debug(records, output)` MUST work from an installed
wheel, outside a checkout, without provider SDKs, Game imports or network access.
Assets and their licenses ship in wheel and sdist; historical acceptance Records
and development tools do not. The existing UI, projection and evidence contracts
remain unchanged. Export returns counts and artifact identity; CLI errors return
a nonzero exit code without replacing a previous output. Output MUST NOT alias
an input Record, including symlinks. The artifact embeds complete supplied Records;
it is a technical export, not a redacted/public sharing mode.

Acceptance includes wheel/sdist asset parity, isolated installed export, a newly
executed three-Player Game, exact original evidence, offline desktop/mobile
navigation, and the existing historical corpora. Public repository promotion and
installation into a consumer plugin remain separate decisions.

## 10. Visual presentation amendment — approved 2026-10-28

The Debug uses a restrained report-style presentation: system sans-serif type,
readable hierarchy, flat dark surfaces, subtle borders, and a consistent cool
accent. Monospace is reserved for original payloads and technical text. Pixel
typography, game-themed decoration and ornamental gradients are not part of the
active Debug presentation. The supplied AgentDeck brand image is embedded in
exports; restrained blue-to-violet accents may identify the brand, active
selection and primary playback control. They do not decorate content surfaces.
Confirmed success, recorded failure and unavailable evidence use distinct,
restrained semantic accents alongside their existing text. These accents MUST
NOT infer success/failure from Game-owned outcomes or arbitrary field values.
Viewing remains offline without downloaded fonts or brand assets.

The report-style checkpoint preserves component order, information, interactions, evidence links,
progressive details and playback semantics. Active control placement follows §12.
Technical changes to
Records, execution, pricing or navigation architecture are outside its scope.
Acceptance compares the same corpus against the `debug-v0` checkpoint, verifies
source/projection identity and checks desktop/mobile readability, focus, detail
expansion and playback. The checkpoint remains available for comparison.

## 11. Editorial presentation — approved 2026-10-28

The maintainer selected Concept 02 as the reference for a new presentation:
a continuous page with a Game-led opening, generous typography and five chapters
in the order Game, Players, Execution, Result and Sources. The prior report-style
export remains available for comparison. No new domain entity or execution
capability is introduced.

The execution chapter presents decisions through the preserved observation,
original response, interpreted action and canonical state delta. A compact
decision selector and technical tabs share the existing event identity, replay
and evidence references. Original detailed inspection remains accessible through
progressive disclosure; presentation summaries MUST NOT replace or truncate the
original evidence. Playback retains its existing semantics; control placement
follows §12.

Game descriptions and Player identities come from the opened Record, not the
reference prototype's example text. Any instruction excerpt is labeled as such.
Null winners do not imply a draw. Multiple Players, provider-free events,
repeated turn numbers and zero-decision Records retain their existing semantics.
Selection and tab navigation must work with keyboard and touch without changing
the selected decision unexpectedly. The same historical corpora, exact evidence,
source links, offline export and desktop/mobile checks apply.

### 11.1. Concept 02 fidelity

The original Concept 02 HTML is the presentation reference (SHA-256
`7c50201d8109076adf4c5af30dacfd6d9675bf7e95c6a46cdd2c47837453be36`).
The first reading
uses a factual execution lead; decisions/calls/duration/outcome; separate rules
and implementation disclosures; compact Player comparison with Controller as
subtitle; and an editorial result and provenance table. Full inspection remains
available without repeating the earlier configuration panels in the main reading.
Original titles, geometry, typography, plus/minus disclosures and the distinct
observation/response/technical-payload treatments follow this reference.

Previous/next, play/pause, reset and position controls share the existing
Timeline beside the decision sequence. The consolidated player follows §12;
there is no duplicate fixed bottom bar. Technical tabs remain initially visible.

Descriptions use preserved descriptors or deterministic configuration summaries;
instruction excerpts are word-bounded and scoped when variants exist. An action
is described as recorded unless application is explicitly established. Controller
validation is separate. Canonical deltas may have labeled, reversible previews;
neither the PoC's local diff nor its pricing/outcome assumptions are adopted.
Unknown, null, empty, zero and not-applicable values remain distinguishable.

Visual acceptance compares identical original Record bytes, source event and tab.
Capture opening, Game, Players, selection, inspector, Result and Sources at
1440/768/390/320 CSS px, with full desktop/mobile captures and computed geometry.
Report functional integrity separately from visual fidelity and human review.


## 12. Playback within Execution — approved 2026-10-29

A single player belongs to the Execution section, beside the recorded decision
sequence and its evidence. It stays in normal page flow on desktop and mobile;
controls do not float over other chapters or remain sticky during scrolling.
This placement supersedes the former viewport-wide playback bar.

- Reproduce, pause and replay operate only on preserved history. They never
  control an active Game execution. Playback state, position, selected decision,
  source event, response, action and state evidence remain synchronized.
- Previous/next move one decision. First/last jump to the corresponding boundary
  and have distinct labels/icons. Manual selection and scrubbing pause playback;
  replay selects the first decision immediately, including an immediate pause.
- A continuous position control identifies the selected decision and total,
  preserving the existing first/last percentage semantics. Recorded turn and
  event identities remain distinct; missing turn/actor data is not fabricated.
- Playback speed is directly selectable and changes progression without changing
  the selected evidence. Disabled/empty states explain their scope. Zero-decision
  Records disable navigation/reproduction; one-decision Records have no traversal.
- Controls provide accessible names, visible keyboard focus and usable touch
  targets. Playback shortcuts apply only with focus inside Execution. Keyboard
  input in a field, select, slider or technical tab retains its native meaning.
  Playback does not move the user's vertical reading position.

Acceptance exercises the single player in desktop/mobile document flow, first/
last versus previous/next, scrubbing, speed changes, replay then immediate pause,
keyboard/touch, empty/single/shared-turn/actorless cases and match switching.
Original Records, canonical projections and deep-link identity remain unchanged.

## 13. Evidence access and outcome clarity — approved 2026-10-30

Preserve the editorial composition and the player within Execution. The opening
provides a visible, keyboard-accessible route to the currently selected evidence,
identified by its source event and decision when applicable. This route also
works for lifecycle/failure events without a gameplay frame. Following it brings
the evidence into view and transfers focus without changing its identity. Loading
and playback do not automatically move the reader down the page.

The initial observation preview gives moderately sized text enough room for
complete reading, while bounding long content independently of Game or wording.
It grows only to the height needed; content is neither summarized nor reordered.
An observation or fallback prompt can be expanded and collapsed without changing
its original content, selected event, or active evidence tab. Its expansion choice
persists while navigating the opened Record. Collapsed overflow is discoverable;
expanded text remains readable at mobile widths. Missing observations are not
reconstructed to fill this presentation.

The outcome summary distinguishes the recorded Match result from the Game's
final state, independently of the historical selection. Recorded reasons and
compact final fields are readable without opening the complete JSON. Field names
and values retain their source and meaning; the summary uses data structure,
not Game-specific rules. A missing/null winner, a score or a terminal flag MUST
NOT imply a draw, victory or success. Large structures retain access through the
existing full-state detail; a partial preview states its coverage. Missing, null,
empty, false and zero remain distinct. Mechanical fields keep their technical
scope rather than becoming Game outcomes.

Acceptance covers exact-event and legacy turn references, shared-turn and
non-gameplay selections, expanding/collapsing observations across decisions,
keyboard/touch access, desktop/mobile layout, and final states with score,
agreement, recorded draw, simultaneous resolution and forfeit. Include arbitrary
field names and absent/null/empty/false/zero fixtures. Original Record bytes,
canonical projections and replay behavior remain unchanged.

## Simultaneous decision and resolution inspection

Decision navigation preserves one frame per simultaneous decision or explicit
skipped-policy marker. The existing evidence/event inspection presents the
linked shared resolution from Match Surface `resolutions`, with exact source
links and one joint state delta. A collected decision without resolution is
shown as unresolved; equal collection snapshots MUST NOT be described as a
no-effect action. Joint deltas MUST NOT be attributed to an individual Player.

Inspectors retain exact prompt, response, Controller and provider-call evidence
for every slot and failure. Explicit neutral completed/truncated outcomes with
null winner mean no winner declared, never an inferred draw. New behavior keys
on step_kind="decision"; untagged historical events keep their interpretation.
The existing visual language and information hierarchy remain intact.


## Static teams and scoped results

The additive [SPEC-TEAMS](SPEC-TEAMS.md) contract governs Game-owned fixed teams, `GameStatus.team_outcomes`, and canonical `metadata.match.team_outcomes`. Team results remain separate from scalar Player winners. Consumers must preserve the declared scope through failure, replay and presentation, and must not infer individual wins/losses or a draw from team-only results. Historical Records without this declaration retain their existing behavior.
