# Proposed amendment: provider cost uncertainty and base-rate estimates

> Status: Approved by maintainer 2026-10-26; incorporated into SPEC-LLM v1.7.0 and SPEC-PRICING v1.2.0
> Date: 2026-10-26
> Scope: SPEC-PRICING, SPEC-LLM and their existing accounting consumers

## Problem and conflicting approved language

- SPEC-LLM PI3 requires a warning and a `$0.00` cost when pricing is unavailable.
- SPEC-PRICING §6.1 / §9.3 / R3 preserve the `calculate_cost()` float-returning zero fallback for unknown provider/model pricing. T3 explicitly displays `$0.00` for missing pricing.
- SPEC-LOCAL-SAFETY LS4 states that unknown cost MUST NOT be displayed as zero or as a guaranteed spending cap. LS7 permits counting only known returned usage and leaves uncertain totals unavailable.
- SPEC.md / CONTRIBUTING distinguish unknown cost from a measured or known zero.

The same execution cannot simultaneously report an unavailable rate as both zero and unknown. This amendment clarifies the utility compatibility boundary and the authoritative execution accounting boundary. It does not add a billing service, wallet, invoice reconciler, spending policy or provider pricing fetcher.

## Proposed contract

1. `calculate_cost(provider, model, prompt_tokens, completion_tokens) -> float` retains its compatibility fallback and warnings. That numeric result alone does not establish that a provider price was known. Malformed configured pricing continues to raise a configuration error; it must be detected before dispatch.
2. Authoritative provider-call metadata uses a numeric `cost` only when the required billing quantities and applicable configured rates are available. A known zero remains numeric `0.0`. Missing rates or quantities produce `cost: null`, never a fabricated zero. A separately reported partial usage breakdown is retained.
3. A configured provider `_default` tariff may still produce a **base-rate estimate**, but its provenance must identify the provider-default match. It must not be labeled the exact price of an unknown model. Missing exact and default tariffs leave cost unavailable.
4. Configured catalog rates describe a base-rate estimate in USD, not the provider invoice. The calculation does not silently claim coverage of discounts, cache rates, service tiers, tool charges, taxes or negotiated prices absent from its configured formula. Preserve already returned native usage and service-tier facts for downstream reconciliation; do not enable new provider features to observe them.
5. `usage_info.total_cost`, `LLMPlayer.total_cost` and `get_stats()['total_cost']` become nullable once any included billable call has unknown cost. A separate `known_total_cost` retains the sum of available call estimates. Subsequent known calls do not turn an uncertain aggregate into a complete total. Clone and worker aggregation preserve both fields and the uncertainty flag.
6. Records, receipts, spectators, replay projections and Research aggregations follow the same distinction: unavailable total versus known subtotal. Existing receipt fields such as `known_cost_usd` keep their names. Missing historical cost is not backfilled as zero or inferred from unrelated calls.
7. Do not infer token counts or a reasoning/thinking breakdown solely to make pricing available. Existing explicitly labeled Gemini token estimation remains an estimate, not provider-returned usage.

## Minimal clause amendments

- Replace SPEC-LLM PI3 with: “When required pricing information is unavailable, warn and preserve cost as unavailable in provider-call metadata and aggregate statistics. A known zero is distinct. The legacy pricing utility may retain its documented numeric compatibility fallback, which is not authoritative evidence of zero cost.”
- Clarify SPEC-LLM MA2 and CL1: aggregates and clones preserve total-cost uncertainty and the known subtotal; total tokens remain the sum of available returned/explicitly estimated token quantities.
- Replace SPEC-PRICING T3 with: “Display unavailable total cost as unknown and, when useful, show the known subtotal. Display `$0.00` only for a known zero.”
- Clarify SPEC-PRICING R1/R3/§9.3: missing rates must not stop otherwise authorized execution, but the compatibility fallback cannot be exported as a measured zero in execution artifacts.
- Add the base-rate estimate and provider-default provenance limitation to SPEC-PRICING §7.1.

## Implementation surface after approval

- `utils/pricing.py`: a small internal lookup path reports whether applicable rates exist and whether a provider default was used; preserve existing public float helper signatures.
- Three provider adapters: set nullable `cost` and bounded cost-basis provenance from the existing lookup; retain native SDK usage, without additional inference.
- `LLMPlayer`: nullable total plus known subtotal; per-call metadata, clone, stats and summaries carry both honestly.
- Console/worker metric propagation: aggregate known deltas and uncertainty without numeric operations on `None` or loss of inherited totals.
- Existing Record/receipt, spectator and Research consumers: preserve unknown total and deduplicate known per-call costs as already required by custody.

No new registry, general billing abstraction or provider invoice integration is needed.

## Required acceptance evidence

- Known zero tariff plus returned usage is numeric zero.
- Unknown provider/model with no default yields unavailable call and aggregate cost, with available tokens retained; no additional provider call occurs.
- Explicit provider-default tariff is labeled an estimate and its lookup basis is preserved.
- Known call → unknown call → known call retains a growing known subtotal and an unavailable complete total.
- The same sequence in sequential and parallel execution produces equivalent accounting, including cloned Players that already have prior usage.
- A returned response with absent usage, an uncertain transport attempt and a failed cost lookup remain distinguishable.
- Reopened durable journal/Record, replay, execution receipt and downstream Measure cannot convert unknown cost into zero.
- Existing direct utility callers still receive the documented float fallback and warnings.
- Malformed pricing raises before SDK dispatch and produces no retry or billable attempt.

## Decision needed

The maintainer explicitly approved this amendment on 2026-10-26. Implementation and validation follow the approved SPEC-LLM v1.7.0 and SPEC-PRICING v1.2.0; approval itself does not establish completed validation.
