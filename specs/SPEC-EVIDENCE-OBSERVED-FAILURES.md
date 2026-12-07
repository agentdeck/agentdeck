# SPEC-EVIDENCE-OBSERVED-FAILURES v0.1.0

> Status: Final
> Version: 0.1.0
> Last Updated: 2026-11-17
> Review State: approved for implementation
> Audience: Study authors, Measure authors, Research-layer implementers

## 1. Purpose and boundary

Let operational Measures count recorded failures without treating missing
planned observations as data or failed execution as successful performance.
Research remains downstream from immutable Records (`SPEC.md` §3,
`SPEC-EVIDENCE`, `SPEC-MEASURE`). This amendment changes no Game outcome,
Record, execution decision, Finding policy, or scientific confirmation rule.

## 2. Contract

1. **OF1 — Observation completeness.** For newly built RecordCorpus artifacts,
   `complete` means that every selected planned `(Cell, match_index)` has exactly
   one identified Record, with its binding and effective seed validated. Missing
   slots make the corpus incomplete. An observed `aborted`, `unavailable`, or
   `execution_error` Record occupies its assigned slot and remains a failure
   observation. It does not become a missing slot or a successful performance.
2. **OF2 — Preserve execution facts.** Corpus diagnostics retain observed failed
   outcomes and incomplete selected execution runs independently of slot
   completeness.
   A failure outside the selected Cells MUST NOT make their analysis ineligible.
   An incomplete relevant group receipt remains a nonblocking diagnostic when
   its selected attempted runs completed; group closure is not erased and does
   not invalidate those completed observations.
   Evidence retains these diagnostics even when derivation succeeds. No Record
   is filtered, replaced, relabeled, rewritten, or assigned a synthetic score.
3. **OF3 — Authored analysis eligibility.** `MeasureDeclaration` accepts
   `analysis_eligibility: completed_records | observed_records`. Omission means
   `completed_records`, which refuses evaluation when selected Records have
   failed/unavailable outcomes or selected execution runs are incomplete.
   `observed_records` explicitly accepts all assigned observations, including
   failures, for author-defined handling. Both modes refuse incomplete slot
   membership. Eligibility is part of Measure identity and is explicit in new
   Evidence artifacts. It describes input handling, not Finding eligibility.
4. **OF4 — Per-Measure outcome.** On the same complete observed corpus, an
   operational failure-rate Measure opting into `observed_records` can produce
   valid results; a default performance Measure produces unavailable Evidence
   without invoking its implementation. A Measure accepting failures remains
   responsible for result availability and explicit denominators. AgentDeck
   never converts failure into score zero or assumes performance is available.
5. **OF5 — Honest scope.** `derivation_status=complete` means the declared
   deterministic calculation completed, including any unavailable individual
   results. It does not assert successful execution, confirmatory sample
   completion, scientific validity, or absence of interruption. Missing slots
   always produce unavailable Evidence and no Measure invocation.
6. **OF6 — Compatibility and provenance.** New Corpus and Evidence artifacts use
   schema version 2 to distinguish observation completeness from prior behavior.
   Schema-1 Evidence remains loadable and serializes identically with its
   original identity. Existing Measure declarations retain their safe behavior
   and canonical declaration identity when eligibility is omitted/default.
   Opting into observed Records changes Measure identity. Continuation receipts
   compose only through validated continuation membership; each Record retains
   its original producing receipt identity. Originals remain immutable.

## 3. Public surface and failures

The existing `build_record_corpus(...) -> RecordCorpus` and
`derive_evidence(...) -> Evidence` signatures remain unchanged.
`MeasureDeclaration.analysis_eligibility` defaults to `completed_records`;
`evaluate_measure(...)` enforces the same eligibility and raises `ValueError`
when input is ineligible. `derive_evidence(...)` instead returns unavailable
Evidence with exact corpus/eligibility diagnostics, without calling the Measure.

Unknown eligibility values fail declaration validation. Malformed membership,
duplicate slots, changed Record bytes, stale identities, and unsupported
artifacts remain contract errors. No new logging or external writes are added.

```yaml
id: execution-failure-rate
implementation: {entrypoint: measures.py:failure_rate, artifacts: []}
parameters: {}
analysis_eligibility: observed_records
```

The author computes failure count divided by all assigned observations and
records that denominator in result support. A performance Measure that omits
the field keeps the safe default and receives unavailable Evidence for the same
failed observations.

## 4. Acceptance evidence

- OF1/OF5: an actual missing planned slot blocks both eligibility modes before
  Measure invocation; equal counts with wrong slots remain invalid/incomplete.
- OF2/OF4: one failed Record plus one completed Record yields operational
  failure rate `1/2`, retains both identities and failure diagnostics, and keeps
  default performance Evidence unavailable without score-zero substitution.
- OF3: invalid declarations fail; changing eligibility changes Measure identity
  without changing Study or corpus identity; direct evaluation cannot bypass it.
- OF5: interrupted receipt diagnostics survive accepted operational derivation.
- OF6: frozen schema-1 Evidence loads and round-trips unchanged; schema-2
  Evidence validates/round-trips; Record bytes and origin identities are stable;
  continuation corpora preserve producing receipts and reject overlapping slots.

## 5. Rationale and non-goals

Exact observation coverage and a Measure's ability to use those observations
are different facts. One explicit declaration and existing diagnostics express
that distinction without an outcome taxonomy or automatic scientific policy.
Partial-sample aggregation, failure retries, score imputation, universal
performance metrics, and retroactive artifact migration remain out of scope.
