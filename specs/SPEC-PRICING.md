# AgentDeck Pricing

> Status: Approved for implementation
> Version: 2.1.0
> Date: 2026-12-05
> Authorization: maintainer requested official current OpenAI/Google/Anthropic prices and rules, including token/volume-dependent pricing.

## Purpose and authority

Estimate public API usage costs reproducibly. Provider billing remains authority
for invoices; this module does not grant access, select models, change inference
parameters, apply commercial wallet policy, or execute Batch merely because many
Matches were requested. Pricing data is not a model availability catalog.

## Data and provenance

1. Package the dated price catalog with the library. Each rate has provider,
   billing endpoint, exact model or documented alias, service tier, context band,
   currency, units and official source. Cache price is not a fictitious model ID.
2. OpenAI direct, Anthropic direct, Gemini Developer API and Google Vertex tariffs
   are separate. Google defaults to Vertex for the existing GeminiPlayer.
3. Preserve legacy unverified entries with their old dates, never relabel them as
   newly verified. The strict estimator cannot use unverified legacy or provider
   defaults. Unknown/unpublished prices remain unknown, including unsupported
   dimensions. Published retired models do not imply present availability.
4. Store applicable dates for announced changes. Snapshot observation date is not
   historical effective date. Repricing an older Record requires an explicit
   requested price date/snapshot; it never rewrites the original cost.
5. Every estimate includes catalog identity/hash, selected rules, quantities,
   unit prices, source links, assumptions and known subtotal. Monetary arithmetic
   uses Decimal, without per-call cent rounding. Serialization is deterministic.

## Calculation contract

`estimate_cost(provider, model, usage, **context)` returns a JSON-safe estimate:
`status = known | partial | unknown`, `total_usd` (null unless complete),
`known_subtotal_usd`, line items, unresolved reasons and pricing provenance.
Invalid negative, nonfinite, boolean or inconsistent quantities raise ValueError;
missing provider counters are not fabricated zeros. Unknown price must not abort
an otherwise valid provider interaction.

Usage is normalized into disjoint billable quantities. Input totals used to choose
context bands include cached and cache-write tokens. OpenAI/Google prompt totals
include cached tokens: subtract charged cache quantities before pricing ordinary
input. Anthropic input_tokens excludes cache reads/writes: add them for context
selection, not ordinary-input charges. Output includes reasoning/thinking exactly
once. A breakdown is not an extra charge.

Rules are selected from actual endpoint/tier/modality/region and price date.
Exactly one applicable rule per billed quantity is required. Missing or overlapping
rules are errors/unknown, not last-row-wins or silent standard-tier fallback.
Crossing a whole-request context threshold reprices the whole request when the
provider says so; it is not a marginal volume band. Test exact boundary and +1.

Support explicit pricing dimensions for uncached input, cache reads, cache writes
(including Anthropic 5m/1h), output, modality-specific tokens, cache token-hours,
per-second/per-image/per-request units and documented tool fees. A caller must
provide the actual quantities; text counters cannot estimate audio/video or storage.
No 30% tokenizer surcharge or reasoning-effort multiplier: use actual usage.

Only actual Batch/Flex/Fast/Priority processing receives that tariff. Parallel or
serial ordinary calls remain standard. Use returned service tier when available;
a requested tier alone is not proof of fulfillment when fallback is possible.
Unsupported combinations remain unknown instead of inventing discounts.

Free quotas require explicitly supplied aggregate usage/remaining allowance with
its scope (account/month/day), not a fresh allowance per Match. Negotiated volume
pricing requires an explicit operator-supplied rate agreement and provenance.
Provisioned capacity cannot be divided into token costs without an allocation
policy and measured usage. Promotions paid as later credits remain distinct from
gross metered charges; never assume eligibility. Date-limited direct discounts can
be selected as published, with their expiration preserved.

## Compatibility and integration

The two-number `get_model_pricing` and float `calculate_cost` interfaces remain
legacy conveniences for ordinary standard text estimates. They do not establish
complete prices for complex usage. Their existing missing-price fallback remains
explicitly legacy; new integrations MUST use structured estimates for knownness.
Existing custom provider defaults are legacy only, never exact-price evidence.

Provider adapters capture actual cache counters and pricing context, call the
structured estimator, preserve the resulting `cost_estimate` in call metadata,
usage_info and durable receipts. The execution `cost` is null unless complete;
the separate `known_subtotal_usd` retains any priced portion.
`cost_estimate.status` controls whether an estimate is complete. Downstream
products must not label a partial subtotal as a full known price. Raw usage and
historical metadata remain intact. Explicit legacy helpers may retain their
documented numeric fallback, but cannot establish authoritative execution cost.

Google character fallback remains estimated usage, not measured usage. Missing
usage yields unknown structured cost. Tool/modality activity whose usage is not
accounted for makes the estimate incomplete, never a silently complete text price.

## Acceptance

- Official-source inventory covers all model families listed by the consulted
  pricing pages, with explicit unresolved/specialized rows rather than omissions.
- Numerical tests independently verify cache partitions, mixed cache TTLs,
  whole-request thresholds, output reasoning, published service-tier differences,
  regional modifiers, promotion dates/credits, modality units and quota crossing.
- Unsupported model/tier, absent cache dimensions, malformed quantities and
  ambiguous rules cannot yield a complete numeric total.
- SDK fixtures prove usage normalization and preservation through LLMPlayer;
  no paid participant calls are necessary to validate arithmetic.
- Consumers can distinguish known, partial and unknown estimates from their
  Records; updating the catalog does not rewrite historical results or context.
- Wheel includes the catalog; installed-package smoke exercises an estimate.
- Sources have retrieval date/hash and an update procedure. Updating prices is a
  reviewed data change, never automatic runtime scraping of pricing pages.
