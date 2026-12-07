# TypeSafe structured decision player

> Version: 1.1.0
> Last updated: 2026-12-05
> Status: Approved for the consolidated public release
> Audience: Game authors using native structured decision models

## Scope and authority

TypeSafePlayer is an optional native structured-decision provider, independent of
reference studies. Existing Player, Controller, instructions, context-selection,
provider-call custody, and recording contracts remain authoritative.

## Contract

1. Importing AgentDeck works without the optional `typesafe-sdk>=0.7,<0.8`.
   Construction requires an explicit model and `TYPESAFE_API_KEY` or `api_key=`.
2. Each request uses `system_one(state, questions, model)`. Default state contains
   only player identity, selected provider-neutral messages, and (when supplied)
   Player `instructions`. The compatibility alias `prompt` has the same meaning;
   conflicting aliases are rejected. Controller question instructions remain
   separate from Player instructions. No hidden engine state is added.
3. TypeSafeChoiceController binds 2–255 casefold-unique static actions. Its native
   Choice question preserves every offered action, including permitted no-ops.
   Criteria describe exactly those actions. Games requiring a separate target or
   dynamic `contract-v1` choices are rejected: this static controller cannot encode
   those contracts. It does not claim native text-contract preflight coverage.
4. Parsing validates the original JSON answer type, action, finite normalized
   probability distribution, and confidence. It returns the game's canonical
   action and retains probabilities, confidence, and provider model. Confidence
   never authorizes a fallback, resampling, or a change to the chosen action.
5. Handshake uses a real readiness Choice (`OK`/`NOT_READY`); only valid `OK` is
   accepted. Conclusions record the result without generated text. Generation
   parameters and non-null conclusion templates are unsupported.
6. Request capture precedes SDK dispatch. Native response text, structured answers,
   resolved model, request ID, and usage enter custody before parsing. A returned
   response, projection failure, or custody failure never authorizes reinference.
   SDK transport/decoding failures follow AgentDeck's observable retry policy;
   SDK retries are disabled. Credentials are redacted by the shared boundary.
7. Native token counts retain reported/unknown basis. Missing usage is unknown,
   never a fabricated measured count. Costs use catalogued exact rates when
   available and remain unknown otherwise; estimates are never invoices.
8. Cloning creates an independent client and preserves instructions, controller,
   templates and source evidence, context policy, timeout, and retry settings.
   The caller closes each client after its final use.

## Validation

Use real SDK serialization with an in-memory HTTP transport. Verify filtered
observations, both instruction aliases, cloning, readiness and parsing, provider
retry counts, returned-response/custody failure without reinference, usage gaps,
and record/replay. These checks never require a paid provider request.
