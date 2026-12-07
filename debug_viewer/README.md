# AgentDeck Debug Viewer

Local read-only inspection of recorded Games, participant configurations and
decisions. Contract: [SPEC-DEBUG-VIEWER](../specs/SPEC-DEBUG-VIEWER.md).
Development lives in the private Workbench; public promotion is a separate step.

## Debug v0 checkpoint and visual iteration

The annotated Workbench tag `debug-v0` preserves the accepted implementation and
hardening report at `38b815c` before the report-style UI pass. It is a Debug
milestone, not an AgentDeck package release. The acceptance record is
`acceptance-hardening-20261028.json`; the tested package source is `260b243`.

The active presentation follows the maintainer's Concept 02 (2026-10-28): a
continuous page with five chapters, Game → Players → Execution → Result → Sources.
Large sans-serif headings, whitespace and restrained blue/violet accents replace
the earlier panel composition. The supplied raster symbol is embedded unchanged;
no fonts or assets are downloaded. The report-style checkpoint is preserved at
`0961a32` on `codex/debug-ui-report-style`, alongside the earlier `debug-v0` tag.

A decision ribbon shares canonical source-event identity with one player in the
Execution section. Controls stay in the document flow rather than floating over
other chapters. The selected decision presents the recorded observation, original response,
action and canonical state delta. Technical tabs expose prepared context, SDK
request/response and the original event. Complete inspection, individual attempts,
configuration, lifecycle phases and accounting remain available through details.
An instruction excerpt is labeled; full original instructions remain accessible.
Game descriptions, Player identities and outcomes come from the selected Record.
The reference's example-specific prose, outcome assumptions and cost calculations
are not part of this presentation.

Additional editorial acceptance (ten-Game bundle plus optional three-Player HTML):

```sh
node debug_viewer/check_editorial.cjs build/debug-viewer/games.html build/debug-viewer/three.html
```

## Export and inspect

From an installed AgentDeck package (no checkout required):

```sh
agentdeck debug export path/to/match.json --output debug.html
```

The equivalent Python API is `agentdeck.debug_viewer.export_debug(records, output)`.
The HTML embeds complete Records, including contexts and responses. It is a local
technical artifact; review its contents before sharing.

From a development checkout:

```sh
python debug_viewer/build.py path/to/match.json --output build/debug-viewer/index.html
# Or reproduce the preserved 40-match acceptance corpus:
python debug_viewer/build.py --demo --output build/debug-viewer/index.html
```

Open the resulting HTML directly. Export uses the existing Core projector and replay; viewing requires no Python, server, provider
credentials or external network resources. Multiple Records may be supplied.
Export rejects duplicate match IDs and incomplete/unsupported Records without
replacing an existing output. Original JSON uploads in the browser provide raw
evidence inspection; generating a bundle is required for canonical playback.

The Debug presents communicated Game rules, participant configuration differences,
an event index with search and slowest-turn navigation, original per-call evidence,
mechanical state changes, scoped consumption and recorded final outcome. A Game's
state fields are not interpreted as universal meanings. Missing configuration is
not filled from current defaults. Original Records are embedded byte-for-byte.

The Game summary presents lists and configuration fields in readable form,
without interpreting arbitrary Game-specific names. Missing values, nulls,
empty text/collections, booleans and zero stay distinguishable. The original
configuration and version JSON remain in the existing source detail.

Call context distinguishes Player **Instructions** from conversation messages
and identifies the native instruction field in the recorded SDK arguments.
Older Records retain their original `system` role and position, explained as a
historical internal representation. Viewing never migrates those Records.

Handshake and Conclusion expose the preserved call evidence for their own source
event, including requested SDK model and returned model when present. These do
not replace the Player's recorded configuration. Player summaries omit absent
provider fields when neither configuration nor attributed calls establish their
applicability; an explicit value, including null or empty text, stays visible.
When a provider call exists but its configuration is missing, the configuration
remains unknown. This applies equally to gameplay and lifecycle evidence.

The optional demonstration labels and aggregate study metadata are confined to
the acceptance corpus. Ordinary exports do not inherit its participant labels,
models, rules, results or study design.

## Validation

```sh
python -m unittest discover -s debug_viewer -p 'test_*.py' -v
node debug_viewer/check.cjs build/debug-viewer/index.html
```

The browser acceptance uses the `--demo` export and requires Playwright/Chromium
as development dependencies. `DEBUG_PLAYWRIGHT_MODULE` and `DEBUG_CHROMIUM_PATH`
can select existing local installations. It produces screenshots and
`validation.json` beside the generated HTML (under ignored `build/`). It checks
all 294 decisions and 80 preparations plus navigation, copy/download, missing
data, source binding and desktop/mobile viewport behavior. No LLM calls occur.

For cross-Game regression, export the selected completed Records into one bundle
and run the generic checks plus the controlled presentation fixture:

```sh
python debug_viewer/build.py path/to/game-a.json path/to/game-b.json --output build/debug-generality/games.html
python debug_viewer/validation_fixture.py --output build/debug-generality/controlled.html
node debug_viewer/check_games.cjs build/debug-generality/games.html build/debug-generality/controlled.html
```

`generality-validation.json` records the actual Games, source hashes, compared
fields and coverage. Every gameplay link is reopened to check its event and
participant. Custom events, zero-gameplay outcomes, provider-free observations,
generic final-state fields and expanded mobile details are checked where present.
The controlled fixture covers empty/null/missing text, path separators and
non-contiguous turns; it is explicitly not historical execution evidence.
The 2026-10-27 corpus contains ten Games and includes a shared-turn battle and a
forfeit before gameplay. Its Records remain outside the repository; validation
does not certify untested modalities, live execution or scale.
Installed-export acceptance adds a freshly executed three-Player case.

New evidence links use the source event index. Legacy turn-only links resolve
the recorded turn; if several decisions share it, the viewer indicates that
ambiguity. Missing values are distinct from empty recorded text. Final-state
fields retain their authored names, and state deltas come from the Core projector.

Browser assets originate from the AgentDeck / Agentic Edge Debug viewer preserved
in the baseline. Their upstream revision and individual hashes are retained in
`baseline/sources.tar.gz` (`provenance.json`). Active changes live here; the legacy
`viewer/` tree remains untouched.

## Preserved baseline

`baseline/index.html.gz` decompresses to the exact standalone Debug HTML reviewed
on 2026-10-27, with 40 preserved tic-tac-toe matches. It is compressed to keep the
historical artifact below the repository's single-file size limit. It is not a
new distribution format. `manifest.json` identifies its uncompressed SHA-256.

```sh
mkdir -p build/debug-viewer
gzip -dc debug_viewer/baseline/index.html.gz > build/debug-viewer/baseline.html
```

Open `build/debug-viewer/baseline.html` in a browser. No server or Python is needed
to inspect it. `baseline/sources.tar.gz` preserves the original implementation,
upstream attribution and previous browser validation. Its build paths and checks
are historical machine-local inputs, not portable development commands.

The baseline includes the original Agentic Edge Debug layout. Its Record adapter
is retained only in the historical snapshot. New work uses Core-produced Match
Surface data in this directory; the frozen `viewer/` is unchanged.


## Recorded configuration and category accounting

The existing layout now distinguishes the Game, Players, their Handshake/Turn/
Conclusion templates, the lifecycle/decision sequence, and the full event list
under Sources. New Records preserve resolved execution settings and template
origins. Historical gaps remain unknown. Working-directory Git metadata describes
the execution directory, not the installed Skill or the engine package version.

Per-call details preserve native SDK usage, inclusive/subset token categories,
and disjoint cost lines with the applied tariff and coverage. Scoped totals
expose the category coverage. Reasoning is included in output; cache is included
in normalized input. Category totals must not be added to their inclusive totals.
Unknown attempt outcomes keep the complete cost unknown. The Debug never reprices
historical Records. Its stored decimal precision is retained; display formatting
is separate. These additions require newly recorded executions using this code.

Replay and stepping select the same first decision at 0%, with the last decision
at 100%. A single-decision recording stays at its sole 0% position. Previous/Next
move one decision; the controls never start or stop a Game execution.

Additional regression acceptance:

```sh
node debug_viewer/check_wave.cjs build/debug-viewer/games.html
```

This uses the ten-Game corpus order documented in the generality acceptance.

## Concept 02 fidelity acceptance

The editorial presentation uses the original Concept 02 HTML identified in
SPEC-DEBUG-VIEWER §11.1. The primary reading follows Game → Players → Execution
→ Result → Sources, with local playback controls and initially open technical
tabs. One in-flow player handles playback beside the sequence; the earlier
floating-bar checkpoint remains historical. Full legacy inspection is retained
in disclosures; original Records and the Core projection remain the evidence
source.

With the private corpora generated by the exporter:

```sh
node debug_viewer/check_editorial.cjs build/debug-viewer/games.html build/debug-viewer/three/index.html
node debug_viewer/check_fidelity.cjs build/debug-viewer/games.html
node debug_viewer/capture_fidelity.cjs /private/reference/agentdeck_debug_concept_02.html build/debug-viewer/games.html build/debug-viewer/comparison
```

These scripts use `DEBUG_PLAYWRIGHT_MODULE` and `DEBUG_CHROMIUM_PATH` when supplied.
The capture script verifies the approved reference hash and the same raw Record,
fourth decision, source event and Context tab at 1440/768/390/320 CSS pixels.
It saves full pages, corresponding chapter viewports and computed geometry.
The functional fixtures are isolated presentation tests, not new executions.

Keep the supplied reference and captures private: they include full historical
Records. Report functional regression separately from visual/human acceptance;
matching dimensions or passing browser tests does not constitute design approval.

## Generic presentation regression

The opening associates configured model names with their Players. Provider-free
Players do not acquire a missing-model warning; preserved provider evidence with
an absent model keeps that model unknown. No Player class-name allowlist is used.
Gameplay without an individual actor or a turn number keeps its source-event
identity without fabricated Player/turn labels. A custom prompt without a
separate `game_view` is available as the complete recorded interaction prompt,
including in copied evidence, not relabeled as the isolated Game observation.

These cases can be generated and checked without historical Records or providers:

```sh
python debug_viewer/generality_fixture.py --output build/debug-generality
node debug_viewer/check_generality.cjs build/debug-generality
```

The fixture builder runs four small local cases (including simulated HumanPlayer
input), then constructs an explicitly synthetic simultaneous Record. It exercises
eight Players, long names, custom composition and the optional actor/turn contract.
The browser check also varies model metadata and missing/null/empty prompt fields
in memory, preserves original bytes, and checks 1440/768/390/320 px layouts.
This is bounded regression coverage, not certification of every future Game.

Lifecycle/model regression uses the exported Human/Mock fixture and synthetic
in-memory calls; it does not contact providers or rewrite the source Record:

```sh
python debug_viewer/generality_fixture.py --output build/debug-lifecycle/fixtures
node debug_viewer/check_lifecycle_models.cjs build/debug-lifecycle
```

It checks distinct configured/requested/returned models, repeated phase events,
aborted Handshakes, missing/null/empty fields and provider-free technical summaries.


## Playback in Execution

The player is part of the Execution chapter, in normal page flow on desktop and
mobile. Play/pause/replay, individual steps, first/last jumps, position and speed
share the same existing Timeline and exact evidence selection. It reproduces
preserved decisions; it does not operate an active Game. There is no duplicate
floating control bar.

Manual navigation pauses playback. Position distinguishes decision index from
recorded turn and source event. Empty and single-decision Records have explicit
control states. Form controls keep native keyboard behavior, and playback does
not scroll the reader away from the evidence.

Focused browser acceptance:

```sh
node debug_viewer/check_playback.cjs build/debug-viewer/games.html build/debug-generality
```

The second argument is the fixture directory from `generality_fixture.py` and
adds single-decision and actorless cases. No provider calls are performed.

## Evidence access and outcome summaries

The opening links to the current decision or source event. Following the link
brings that evidence into view and transfers keyboard focus; loading a Record
and playback keep the reader's position. The same access works for Handshake,
Conclusion and failures without gameplay.

Moderately sized observations and fallback prompts are readable in full at their
natural height. Long text has a bounded preview and an explicit expansion control;
this presentation does not interpret or rearrange Game-specific content.
The choice stays in effect while navigating that Record. The original text,
selected event and technical tab remain unchanged; changing Records resets
the presentation preference.

Result separates the Match's winner/termination metadata from the Game's final
fields. Compact fields retain their authored names and values; large structures
remain in the existing full-state detail with coverage indicated. Literal reasons
may summarize a no-winner result, but null, scores and flags never imply a draw
or success. No Game-specific outcome interpretation is added.

Focused offline acceptance (ten-Game and historical corpora plus generality
fixtures exported with current assets):

```sh
node debug_viewer/check_usability.cjs build/debug-usability/games.html build/debug-usability/historical.html build/debug-usability/fixtures
```

The check includes shared-turn and non-gameplay references, exact expanded input,
keyboard/touch, arbitrary outcome fields and distinct missing/null/empty/false/
zero values. It uses preserved Records and isolated presentation fixtures; no
provider calls or new Game execution are required.
