# SPEC-MATCH-SURFACE-PLAYER-STACK: Player Stack Projection Amendment

> Status: Draft
> Version: 0.1.0
> Last Updated: 2026-09-05
> Implementation: Not assessed in this documentation revision
> Review State: draft
> Audience: Core contributors, spectator authors, artifact pipeline maintainers

This is a proposed amendment to [Match Surface v0.4.0](../SPEC-MATCH-SURFACE-PROJECTION.md).
It is not part of the approved contract and does not authorize implementation.
Requirement IDs MSP14–MSP19 retain their existing identities for review.

## 1. Purpose

The AgentDeck Layer in downstream viewer surfaces needs to show agent identity
without depending on game stages, display-name conventions, or editorial
curation. The current baseline `players[]` shape is intentionally lightweight,
but public product/viewer surfaces need a stable way to present facts such as
model, controller, renderer, and finalized per-player cost when those facts are
already present in Core-derived metadata.

This amendment is specification-only. It does not implement projector
enrichment, sidecar parsing for `curation.agents`, public redaction policy, or
viewer UI changes. It also does not by itself change Recorder persistence; static
replay exports can only project fields that the record has preserved.

## 2. Non-Goals

- Do not add `role_label`, `tier_label`, "cheap stack", "premium model",
  "risk-aware", or "upset" labels to Core player summaries.
- Do not parse provider/model/controller/tier from player display names.
- Do not require all historical records to gain stack fields.
- Do not require the Core projector to compute behavioral findings.
- Do not implement UI, claims negotiation, AI commentary, or public report
  behavior in this Core amendment.

## 3. Proposed Contract

- `players[]` MAY include the `stack` and `economics` nested objects defined in
  §4.
- `stack` MUST be sourced from record-derived player summaries, player
  configuration snapshots, or canonical live player metadata.
- `economics` MUST be sourced from finalized match metadata, record-derived
  summaries, or mechanically accumulated usage/cost data.
- `curation.agents` MAY provide role/tier/product labels with source
  provenance.
- Views MAY compose record-derived `players[]` and editorial `curation.agents`
  visually, but MUST preserve their different provenance in the artifact and in
  inspectable disclosures.

## 4. Player Stack Projection

Match Surface `players[]` MAY include a redacted, record-derived agent stack
subset so universal AgentDeck layers can present agent identity without parsing
display names or importing editorial labels.

```python
MatchSurfacePlayer = {
    "name": "FlashLite-RC-RISK",
    "type": "GeminiPlayer",
    "stack": {
        "provider": "google",
        "model": "gemini-2.5-flash-lite",
        "controller": "ReasoningController",
        "renderer": "TextRenderer",
        "temperature": 0.2,
    },
    "economics": {
        "total_cost": 0.00358,
    },
}
```

`stack` fields describe the configured agent. `economics` fields describe the
execution of this match. Projectors MUST keep these meanings separate.
`frame.economics` remains per-decision. `players[].economics` is a per-player
aggregate for the completed match. The document-level `economics` object is a
match-level aggregate across players/frames.

Field source rules:

- `name` and `type` come from record/player metadata.
- `stack.model`, `stack.controller`, `stack.renderer`, and `stack.temperature`
  MAY be projected when present in record-derived player summaries, player
  configuration snapshots, or canonical live player metadata.
- `stack.provider` MAY be projected when present as canonical player metadata
  such as an explicit provider field or provider-backed player constant. It
  MUST NOT be inferred from `player.name`.
- Additional configuration fields such as `stack.max_tokens` MAY be projected
  only when they are explicitly captured by Recorder/player metadata and allowed
  by the active redaction policy. They are not part of the minimal stack shape.
- `economics.total_cost` MAY be projected when present in finalized per-player
  match cost metadata or record-derived player summaries.
- Any `stack` or `economics` field MAY be omitted by source absence or redaction.

Views MUST handle omitted fields as absence. Views and projectors MUST NOT infer
provider, model, controller, renderer, tier, role, cost, or latency from
`player.name`.

Editorial agent labels belong under `curation.agents`, not `players[]`:

```python
MatchSurfaceCuration = {
    "version": 1,
    "subtitle": "Short replay subtitle",
    "synopsis": "Replay synopsis for viewer selection and context.",
    "agents": {
        "FlashLite-RC-RISK": {
            "role_label": "risk-grounded reasoning stack",
            "tier_label": "lower-cost challenger",
            "source": {
                "type": "curation_sidecar",
                "artifact": "match_123.meta.json",
            },
        },
    },
    "source": {
        "type": "curation_sidecar",
        "artifact": "match_123.meta.json",
    },
}
```

`curation.agents` MAY be composed with `players[]` on screen, but MUST remain
separate in the artifact. Agent identity is evidence when record-derived. Agent
meaning is editorial when curated. The two MUST NOT be flattened into one source.

## 5. Proposed Invariants

14. **MSP14 Agent Stack Projection**: When record-derived player metadata is available, `players[]` SHOULD include a redacted `stack` subset suitable for viewer-facing display.
15. **MSP15 Editorial Separation**: `players[]` MUST contain only record-derived or redacted projection fields. Editorial labels MUST NOT be embedded into `players[]`.
16. **MSP16 No Name Parsing**: Projectors and views MUST NOT infer provider, model, controller, renderer, tier, role, economics, or latency from `player.name`.
17. **MSP17 Redaction Safety**: Redactors MAY remove any player `stack` or `economics` field before public export. Views MUST handle missing fields as absence.
18. **MSP18 Curation Agents**: Static export MAY import `curation.agents` from a sidecar. These labels MUST carry source provenance and MUST remain separate from record-derived player fields.
19. **MSP19 Live/Replay Shape**: Given equivalent source metadata and redaction policy, live and replay projection MUST emit equivalent `players[]` shape.

## 6. Testing Strategy

If approved, validate the proposed contract with:

- Recorder persistence of replay-safe stack fields required for static export
- stack/economics projection from record-derived `player_summaries` and live player metadata
- absence behavior when stack fields are missing or redacted
- no-name-parsing guard using display names that look meaningful but lack source metadata
- `curation.agents` import and provenance preservation
- live/replay `players[]` shape equivalence given equivalent source metadata and redaction policy

## 7. Design Rationale

- This proposal keeps agent configuration (`stack`) separate from match execution metrics (`economics`) so identity and outcome evidence do not collapse into a flat display object.
- Editorial labels such as "lower-cost challenger", "premium model", "risk-aware", or "action-only baseline" live in curation/report layers because they are product interpretation, not Core facts.

## 8. Open Questions / Future Work

Resolve decisions affecting the proposed scope before approval and implementation.
Explicitly defer out-of-scope ideas without making them requirements.

- Should `SPEC-RECORDER` and its implementation be tightened so replay records
  persist the same replay-safe stack subset that live projection can see from
  player objects, including `temperature` from player summaries/config and
  `provider` from provider-backed player metadata?
- Should `max_tokens` remain an optional Recorder/player configuration field, or
  should a separate `SPEC-PLAYER` amendment promote it into the mandatory player
  summary contract?
- Should `curation.agents` be keyed only by `player.name`, or should future
  records expose stable player IDs to avoid ambiguity in unusual duplicate-name
  scenarios?
- Which public redaction profiles should hide model/provider/controller details
  while preserving enough identity for public viewer surfaces?

## 9. References

- [Approved Match Surface contract](../SPEC-MATCH-SURFACE-PROJECTION.md)
- [Recorder](../SPEC-RECORDER.md)
- [Player](../SPEC-PLAYER.md)
- [Specification authoring guidelines](../GUIDELINES.md)
