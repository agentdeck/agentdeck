# Recording integrity: coverage, outcomes and delivery

> Version: 1.0.0
> Status: Approved for the consolidated public release

Scope: first block of the reviewed recording wave, 2026-09-12. Complements
SPEC-LLM, SPEC-PRICING, SPEC-RECORDER, SPEC-ASSEMBLY and SPEC-RESEARCH.

## Accounting

New Match Records always include an API usage summary, including zero observed
calls. Its versioned `coverage` describes framework-observed provider calls;
it does not claim observation of arbitrary networking inside custom code or
the cost of a downstream Assistant/product. Capturing no calls in a completed
framework stream is zero in that scope; a legacy Record without coverage is
unverified, not proof of no calls.

Calls, SDK attempts, reported token counters and price coverage are independent.
Call identity includes Match and participant, not just a short call ID. Duplicate
events and journal incorporation MUST NOT duplicate a call. Failed dispatched
attempts without a returned result keep unknown consumption, even if a later
retry succeeds. Unknown usage MUST NOT become reported zero. An explicit zero
is reported. Estimated quantities remain identified as estimates. Partial
dimensions preserve known subtotals and report a total only when complete.

Native adapters preserve nullable `token_counts` with basis; legacy numerical
fields remain arithmetic subtotals for compatibility, never proof of coverage.
Recorder and optional spectators share accounting rules, not lifecycle ownership.
Batch, Assembly, Match Surface and the Research total-cost Measure MUST carry
or consult completeness. A complete public list estimate is not an invoice.
Legacy absence of coverage is exposed; historical files are not rewritten.

Missing telemetry must not retry a received response (SPEC-LLM MA8). A real
durable commit failure still stops without retry (custody PC6); recovering an
uncertain attempt does not re-infer (PC7). These are separate negative tests.

## Outcomes

Operationally resolved slots are not necessarily completed games. Batch
references preserve outcome, truncation and failure qualifiers. Statistics
disclose selection and per-participant denominators: unavailable/aborted and
truncated slots remain counted separately; normal wins, losses and draws are
counted in the completed-game denominator. A forfeit declared by the Game may
be a completed result. Never infer a draw from `winner=None` on an incomplete
slot. Position participation includes draws. Research may choose a different
explicit denominator without losing incomplete Records or their decisions.
With no eligible completed games, a participant's win rate is unavailable
(`null`), not zero percent. A known zero rate requires a nonzero denominator.
An explicitly declared individual winner remains a Game fact when a later
execution phase fails. Such a result remains eligible for individual statistics,
while its operational failure category is retained separately. New summaries
name that denominator explicitly. Game-owned team results never classify their
members as individual winners, losers or draws. A new `completed` result with
`winner=None` is unclassified, not an inferred draw; legacy Records keep their
historical interpretation.

## Delivery

Observer isolation remains in force. Failures of the required Recorder are
retained separately from cosmetic spectator failures. Direct play exposes
recording health (complete/incomplete), counts, affected Match/phase and bounded
diagnostics to its caller, independently of the in-memory Game result. Assembly
delivery completeness also considers that health, not only file count. No
automatic replay, retry or new match repairs a recording failure.

Health describes observed writes and terminal files, not future retention or
power-loss guarantees. A valid file missing required events after an earlier
write/handler failure is not a complete delivery. Session.failed keeps its
existing teardown meaning. Failure to persist a health report cannot itself
be advertised as durable evidence; in-memory status remains explicit.

## Acceptance

Negative tests cross producer and consumers: missing/partial/explicit-zero
usage, unknown/partial pricing, legacy Records, duplicate events, retries,
conclusions and parse failures; returned response vs custody failure; wins,
draws, unavailable and truncated outcomes; Recorder failure in direct play and
Assembly without repeating games. Synthetic transport is sufficient for these
contracts, and is never reported as a model evaluation.
