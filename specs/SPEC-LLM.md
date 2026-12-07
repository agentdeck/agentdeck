# SPEC-LLM: Provider Integration Contract

> Status: Final
> Version: 1.9.0
> Last Updated: 2026-11-01
> Review State: Local Ollama contract incorporated after maintainer direction and review of proposal 97971e3 on 2026-11-01
> Implementation: Validate exact release artifacts and environments with offline provider contracts.
> Audience: LLM integration authors, pricing/ops maintainers, execution operators

## 1. Purpose
- Standardise how AgentDeck players invoke external LLM providers across handshake, turn, and conclusion phases.
- Guarantee retry/backoff semantics, metadata capture (usage, cost, retries), and conversation history management.
- Provide extension hooks for new providers while keeping player/prompt/controller contracts consistent.

## 2. Scope & Philosophy Alignment
- Upholds `SPEC.md` §3.2 separation: LLM players handle API transport; console governs lifecycle; controllers/renderer stay provider-agnostic.
- Reinforces `SPEC.md` §2.4 reproducibility by capturing tokens, costs, latency, retries, and provider identifiers.
- **Clean slate design**: v1.0.0 assumes modern three-phase lifecycle (handshake → turn → conclusion) with prompt metadata capture—no legacy handshake policy system, no backward compatibility shims.
- **Provider transparency**: All LLM calls (handshake, turn, conclusion) MUST capture complete metadata for cost accounting, fairness analysis, and reproducibility studies.
- Non-goals: prompt composition (see `SPEC-PROMPT-BUILDER.md`), controller parsing (`SPEC-CONTROLLER.md`), or game orchestration (`SPEC-CONSOLE.md`).

## 3. Responsibilities
- **Credential & client setup**: Resolve authentication under the provider’s declared transport contract and initialise provider SDK clients in `_initialize_client`.
- **Request execution**: Build provider-specific payloads, invoke models with retry/backoff, and surface errors after exhausting retries for handshake, turn, and conclusion calls.
- **Provider-call custody**: Route every provider attempt through the execution's declared `SPEC-PROVIDER-CALL-CUSTODY` boundary before downstream interpretation.
- **Usage & cost tracking**: Preserve provider billing quantities separately from optional provider-reported reasoning/thinking usage, aggregate per-call metadata (tokens, cost, latency), and maintain running totals for reporting.
- **Metadata injection**: Supply `usage_info`, retry metrics, and provider extras to `HandshakeResult` / `ActionResult` metadata.
- **Conversation management**: Maintain local history when no `ConversationManager` is bound and preserve handshake exchanges in history.
- **Prompt hygiene**: For template-driven conclusion prompts, sanitize engine bookkeeping keys from rendered final-state views before LLM invocation.

## 4. Public API
- `LLMPlayer(name, *, api_key=None, model=None, temperature=1.0, max_tokens=None, instructions=None, prompt=None, controller, renderer=None, handshake_template=None, turn_template=None, conclusion_template=None, max_retries=3, retry_delay=1.0, **kwargs)`
  - **Note**: Single `controller` parameter per SPEC-PLAYER v1.2.0 / SPEC-CONTROLLER v1.3.0.
  - `conclusion_template=None` disables conclusion prompt composition; player SHOULD still record minimal conclusion prompt metadata for observability.
  - `kwargs` contains provider-specific settings (top_p, penalties, etc.).
  - `temperature=None` explicitly leaves temperature unset. Provider adapters
    that support this option MUST omit the native request field rather than
    send JSON `null`; Player configuration and Records preserve the observed
    `None` value. OR6 currently requires this behavior for OpenAI.
  - `instructions` is optional provider-neutral instruction text owned by the
    Player, separate from conversation messages. It MUST be a string or `None`.
    `prompt` remains a compatibility alias for existing callers; different
    non-`None` values supplied to both names MUST fail before client creation.
    Neither name belongs in provider-specific `config`. Descriptions and clones
    MUST preserve `instructions`, including an explicitly empty string.
  - `max_retries` is the number of retries after the initial provider attempt.
    It MUST be a non-negative integer. `max_retries=0` therefore makes exactly
    one provider attempt and performs no retry.
  - Defaults: PromptBuilder handshake/turn defaults and `TextRenderer`. Controller parameter is required.
- Subclass responsibilities:
  - `_initialize_client() -> None`: Setup provider SDK; raise informative errors if missing.
  - `_make_api_call(messages: List[Dict[str, str]]) -> Tuple[str, Dict]`: Perform single API call, returning response text and metadata (tokens, cost, provider model, etc.).
    The hook reads instruction text from `self.instructions`, as it reads
    `self.model` and other Player settings. The base class MUST NOT inject a
    synthetic `system` message or a nonstandard `instructions` role. Custom
    adapters that previously extracted Player instructions from a `system`
    message must instead read `self.instructions`.
- `clone() -> LLMPlayer`
  - MUST construct a fresh instance recreating provider clients instead of copying them.
  - SHOULD preserve configuration (model, temperature, templates, controllers/renderer) and aggregate metrics (total tokens, cost, latency samples) so researchers observe consolidated statistics after parallel execution (SPEC-PARALLEL §5).
  - Example:
    ```python
    def clone(self) -> "GPTPlayer":
        return self.__class__(
            name=self.name,
            model=self.model,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            instructions=self.instructions,
            controller=copy.deepcopy(self.controller),  # v1.2.0: single controller
            renderer=copy.deepcopy(self.renderer) if self.renderer else None,
            handshake_template=getattr(self.prompt_builder, "_handshake_template", None),
            turn_template=getattr(self.prompt_builder, "_turn_template", None),
            conclusion_template=getattr(self.prompt_builder, "_conclusion_template", None),
            max_retries=self.max_retries,
            retry_delay=self.retry_delay,
            **copy.deepcopy(self.config),
        )
    ```
- Provided helpers:
  - `_invoke_model(bundle, turn_context)` handles retry/backoff, logging, and metadata packaging. Phase context is derived from the active lifecycle call.
  - `reset_conversation()`, `_history_source()`, `_append_history()` manage conversation state when no manager bound.
  - `get_stats()`, `get_summary()` expose cumulative usage metrics.

## 5. Invariants & Guarantees
### 5.1 Credentials & Configuration (CC)
1. **CC1**: For authenticated transports, MUST resolve credentials via constructor argument > env var > provider-specific defaults (e.g., Google ADC). Providers supporting Application Default Credentials (ADC) or similar implicit auth MAY skip explicit `api_key` requirement. Env-based credential material MAY include encoded payloads such as `GOOGLE_APPLICATION_CREDENTIALS_B64` when the provider SDK supports direct credential injection. For an authenticated transport, raise `ValueError` when no valid credential path exists. A credential-free local transport must operate without a key, including a placeholder.
2. **CC2**: MUST ensure `model` set (constructor override or class-level `default_model`); raise `ValueError` otherwise.
3. **CC3**: MUST call `_initialize_client` during construction; failures MUST raise actionable `ImportError`/`ValueError`.

### 5.2 Request Execution (RE)
4. **RE1**: `_invoke_model` MUST make one initial provider attempt and then up to `max_retries` additional attempts, applying exponential backoff (`retry_delay * 2**attempt`) before each retry. `max_retries=0` MUST still make the initial attempt.
5. **RE2**: MUST log request/response metadata via logger when attached (phase included).
6. **RE3**: When retries are exhausted without a committed response, MUST raise `PlayerResponseUnavailableError` (a `RuntimeError` subtype) with Player/provider/model/call identity, attempt history, retry timing, and the bounded provider-call payload. It MUST NOT fabricate response text or usage.
6a. **RE4**: A custody failure remains execution-critical and MUST NOT be converted into response unavailability. Other code/configuration failures outside the identified provider-attempt loop propagate normally.

### 5.3 Metadata & Accounting (MA)
7. **MA1**: MUST populate `usage_info` with tokens, prompt/completion tokens (when available), cost, latency_ms, model, and provider identifiers. `completion_tokens` is the provider-specific quantity priced at the output rate; it is not guaranteed to mean visible text tokens.
8. **MA2**: MUST accumulate available `total_tokens`, `known_total_cost`, and latency samples across calls. `total_cost` is nullable: any included dispatched attempt with unknown cost makes the cumulative total unavailable, including a transport failure whose provider outcome is unknown. Later known calls increase the known subtotal without restoring a complete total. Attempts known not to have dispatched do not create billing uncertainty. `get_stats()` MUST expose `total_tokens`, `total_cost`, `known_total_cost`, `avg_response_time`, and `model`. Clone and worker accounting MUST preserve the unknown-cost attempt count so per-Match deltas distinguish new uncertainty from uncertainty inherited from earlier Matches.
9. **MA3**: MUST attach retry counters (`retries`, `retry_durations`, `attempt_durations`) to metadata for recorder.
10. **MA4**: SHOULD flag estimated metrics (`estimated=True`) when providers return approximations.
10a. **MA5 Provider-reported reasoning usage**: When the provider returns a separate reasoning/thinking token count, `usage_info` MUST preserve it as `reasoning_usage = {tokens, kind, source}`. `kind` preserves provider terminology (`reasoning` or `thinking`) and `source` identifies the native SDK field. A returned zero is reported coverage; an absent field remains absent and MUST NOT be inferred.
10b. **MA6 Interpretation boundary**: Reasoning/thinking token counts are provider-specific operational facts. Aggregates MUST disclose call coverage and provider/model grouping; consumers MUST NOT present cross-provider token sums as a behaviorally comparable reasoning measure.
10c. **MA7 Observation does not alter treatment**: Adapters MUST NOT enable reasoning, thinking, summaries, or traces solely to improve observability. Provider-exposed reasoning content is preserved only when returned under the declared request configuration.

### 5.4 Conversation & History (CH)
11. **CH1**: When `ConversationManager` is bound, MUST delegate history logging (handshake, turns, conclusion) to the manager.
12. **CH2**: When manager absent, player lifecycle recording MUST append to `_local_history` (user/assistant pairs) and include handshake exchanges.
13. **CH3**: `reset_conversation()` MUST clear local history between matches regardless of handshake policy.
14. **CH4**: For template-driven conclusion composition (no explicit `match_context.conclusion_prompt` override), LLM players MUST sanitize engine bookkeeping keys from final-state prompt views before invoking the model. At minimum `_turn_count` and `_first_player_idx` MUST be removed.

### 5.5 Pricing Integration (PI)
15. **PI1**: Every LLMPlayer subclass MUST define a class-level `PROVIDER` constant identifying the provider (e.g., `"openai"`, `"anthropic"`, `"google"`) for cost calculation (SPEC-PRICING § 7.2 P1).
16. **PI2**: MUST use the shared pricing lookup and formula to derive a USD base-rate estimate, where adapters have already normalized `prompt_tokens` and `completion_tokens` to the quantities billed at the provider's input and output rates (SPEC-PRICING §7.1). Per-call `cost_basis` MUST identify the configured tariff and whether it matched the requested model or a provider default; it does not establish the provider invoice.
17. **PI3**: When required rates or usage are unavailable, MUST warn and preserve per-call cost as unavailable. Known zero remains numeric zero. The legacy `calculate_cost()` utility retains its documented float fallback, which MUST NOT be exported as authoritative zero cost. `usage_info` carries nullable `cost`/`total_cost` and numeric `known_total_cost`; only per-response `cost`, not a cumulative subtotal, is additive across distinct responses.

### 5.6 Prompt Metadata Capture (PM)
18. **PM1**: `_invoke_model` MUST return metadata dict containing `usage_info` (tokens, cost, latency_ms, model, provider) for Player to include in `ActionResult.metadata` / `HandshakeResult.metadata`.
19. **PM2**: Metadata MUST include `response_text` (raw LLM output before controller parsing) so Recorder can preserve it in lifecycle payloads or gameplay `interaction` payloads (SPEC-RECORDER v2.0 §6.7).
20. **PM3**: MUST capture phase context (`phase: LifecyclePhase`) in metadata to distinguish handshake/turn/conclusion calls in recorder events.
21. **PM4**: All metadata values MUST be JSON-serializable (no lambda functions, no non-serializable SDK objects).

### 5.7 Cloning & Parallel Execution (CL)
22. **CL1**: LLM players MUST override `clone()` to recreate provider SDK clients (new HTTP session, fresh locks) instead of copying them. Clone implementations MUST preserve configuration and aggregate metrics, including nullable total cost, known subtotal and unknown-cost attempt count, while leaving runtime bindings (conversation manager, logger) unset so the console can rebind them (see SPEC-PARALLEL §5). Failure to provide a working clone MUST raise a clear error directing researchers to run with `concurrency=1` or implement cloning.
23. **CL2**: LLM players MUST pass correlation metadata (`call_id`, `match_id`, `turn_number`, `phase`) to `api_request`, `api_response`, and `api_call` logger hooks so debug logs can be deterministically joined per call in concurrent runs.

### 5.8 OpenAI Responses API Contract (OR)
24. **OR1**: OpenAI-backed players MUST invoke `client.responses.create(...)` for model calls and MUST extract reply text from `response.output_text`; when `output_text` is empty, implementations MUST fallback to parsing text blocks under `response.output` and preserve empty text if no text exists. Empty received responses cross custody before Controller validation and never authorize reinference. That failure MUST report bounded actionable status, incompleteness, and token-limit metadata when available, and MUST NOT embed the raw provider response.
25. **OR2**: OpenAI-backed players MUST send nonempty Player `instructions` in the Responses API's top-level `instructions` field on every request; conversation messages go in `input`. They MUST NOT synthesize a `system` message from that text. Missing or empty Player instructions omit the native field, preserving existing request behavior.
26. **OR3**: OpenAI-backed players MUST normalize token-limit aliases (`max_tokens`, `max_completion_tokens`, `max_output_tokens`) to `max_output_tokens` before request dispatch, and MUST reject conflicting alias values with a clear `ValueError`.
27. **OR4**: OpenAI-backed players MUST map usage fields `usage.input_tokens` / `usage.output_tokens` into internal metadata keys `prompt_tokens` / `completion_tokens`. `usage.output_tokens` remains the inclusive priced output quantity. When returned, `usage.output_tokens_details.reasoning_tokens` MUST be preserved as `reasoning_usage` with its native source.
28. **OR5**: Until explicit server-history mode is introduced, OpenAI-backed players MUST send `store=False` on Responses API calls so match reproducibility remains grounded in local conversation history.
29. **OR6**: When an OpenAI-backed Player has `temperature=None`, the adapter MUST omit `temperature` from the Responses API request. This represents a provider-default, not a measured zero. Explicit numeric temperatures remain unchanged.
30. **AR1**: Anthropic-backed players MUST supply `max_tokens` on every request. When callers leave `max_tokens` unset, implementations MUST apply a documented fallback.
31. **AR2**: When an Anthropic-backed Player has `temperature=None`, the adapter MUST omit `temperature` from the native request and provider-call audit. This represents a provider-default, not a measured zero.
32. **AR3**: When an Anthropic-backed Player has an explicit numeric
    `temperature`, the adapter MUST preserve it in the effective provider
    request. SDK generations that expose a native `temperature` parameter MUST
    receive it there. SDK generations that removed the generated parameter but
    still allow older models to receive it MUST carry it through
    `extra_body`. The provider-call audit MUST preserve the exact SDK argument
    shape used. The adapter MUST NOT silently drop the declared value.
32a. **AR4 Anthropic content projection**: Anthropic-backed players MUST derive Controller response text deterministically from returned `text` content blocks in provider order. Thinking blocks MUST NOT be treated as answer text. Returned content-block types and provider-exposed readable thinking content MUST remain available in bounded provider-call metadata; opaque signatures/state are not required unless a declared interaction needs them for faithful continuity.
32b. **AR5 Anthropic usage**: `usage.output_tokens` remains the inclusive priced output quantity. When returned, `usage.output_tokens_details.thinking_tokens` MUST be preserved as `reasoning_usage` with `kind="thinking"` and its native source.
33. **GR1**: Gemini-backed players MAY authenticate via Vertex ADC or `GOOGLE_APPLICATION_CREDENTIALS_B64`. When base64 credentials are supplied, implementations MUST decode the JSON payload, create scoped Google credentials suitable for Vertex (`cloud-platform`), construct the provider client in Vertex mode, and infer `project_id` from the payload when possible.
34. **GR2**: Gemini-backed players MUST preserve multi-turn role structure using the provider's native content model rather than flattening history into a labeled transcript. User messages MUST be sent as user-role content, assistant messages MUST be sent as model-role content, and Player instructions use the provider-native `system_instruction` field. Anthropic uses its native `system` field. These SDK field names are not renamed to AgentDeck terminology.
34a. **GR3 Gemini billing quantity**: When usage metadata is available, Gemini-backed players MUST include both response candidate tokens and thinking tokens in the quantity passed as `completion_tokens` for output-rate pricing. Provider-reported `total_token_count` remains the authoritative overall token count when present.
34b. **GR4 Gemini reasoning usage**: When returned, `usage_metadata.thoughts_token_count` MUST be preserved as `reasoning_usage` with `kind="thinking"` and its native source. Absence remains unknown for observability even when billing can be calculated from other provider counters.

### 5.9 Provider Call Audit (PCA)

35. **PCA1 Adapter Boundary**: Immediately before invoking an official provider SDK, an adapter MUST retain a strict-JSON snapshot of the effective method and arguments. This proves what AgentDeck handed to the SDK; it does not claim to intercept HTTP traffic.
36. **PCA2 Request Transformation**: Provider-neutral composed input and provider-native SDK arguments MUST remain separate so adapter transformations are inspectable. New `composed_input` snapshots MUST preserve `instructions` separately from ordered `messages`; `current_message_index` indexes only that message array. `ordered_messages_sha256` continues to identify just the array. `composed_input_sha256` identifies the strict-JSON object `{"instructions": ..., "messages": ...}` using the existing canonical JSON hashing procedure, after credential redaction, and is the identity used by custody intent. Changing instructions therefore changes full input identity even when messages are identical. Historical snapshots and hashes MUST remain unchanged; readers may encounter the previous representation with `system` messages and only the message-array hash.
37. **PCA3 Attempt History**: Every attempted call MUST retain attempt order, start time, duration, outcome, and SDK request. A successful retry MUST NOT erase failed attempts.
38. **PCA4 Provider Response**: Successful calls MUST retain exact Controller response text plus provider-returned model, response ID, stop reason, completion status, service tier, token usage, optional reasoning/thinking usage, and bounded content-block metadata when exposed by the SDK. The Controller response text is a projection of the provider response, not a claim that the raw SDK object is retained. Missing values remain absent, never inferred.
39. **PCA5 JSON Safety**: Persisted call provenance MUST contain no credentials, SDK clients, live response objects, or other non-JSON values.
40. **PCA6 Attempt custody**: Every SDK attempt MUST receive a stable positive attempt index under its logical `call_id`. Intent and dispatch start MUST cross the declared custody boundary before SDK invocation, and a returned canonical provider-call payload MUST cross it before Controller use.
41. **PCA7 Custody failure**: A durable custody failure MUST propagate immediately as a provider-call custody error. It MUST NOT consume retry budget, fall back to volatile memory, or cause another provider attempt.
42. **PCA8 Exhausted attempt custody**: When every configured attempt fails before a response is committed, the terminal unavailable exception MUST retain the logical call identity and every failed attempt already held by the declared custody journal. Missing response usage and cost remain unavailable, not zero-filled.

### 5.10 Local Ollama text chat

- **OL1 Transport.** `OllamaPlayer` is a public `LLMPlayer` exported from `agentdeck` and `agentdeck.players`. It accepts a caller-supplied model tag, the shared Player options, an HTTP loopback `host` (default `http://127.0.0.1:11434`) and a positive finite `timeout` in seconds (default 120, transport inactivity). Reject off-host endpoints, embedded credentials, explicit API keys and unsupported SDK options before dispatch. Configuration must remain valid if modified after construction. Ambient host, API keys, proxies and redirects cannot change the destination or introduce credentials. The SDK also initializes an unused default client at cold import. A supported ambient SOCKS proxy must allow this initialization without routing the Player through it. Invalid HTTP environment configuration may fail at SDK startup and must be distinguished from a missing SDK without logging credentials. The daemon's internal execution backend is outside this transport boundary.
- **OL2 Request.** Call the official synchronous `ollama.Client.chat` with `stream=False`. Map supplied Player instructions, including an empty string, to the first native system message. When absent, omit that message. SDK 0.6.3 serializes an explicitly empty system message as a role without a content key. The audit retains the actual SDK arguments. Preserve selected messages and the neutral input unchanged. Map temperature and output limit to `options.temperature` and `options.num_predict`. Omit each when `None`, keep explicit zero and retain the shared default temperature of 1.0.
- **OL3 Projection.** Preserve returned model, native `done`, `done_reason`, available usage and bounded content blocks in call custody. Forward the exact nonblank `message.content` when `done` is true or absent. A missing flag remains unknown. A length cutoff is retained alongside the native flag and the Controller may parse the returned text. Explicit `done=False` on this non-streaming transport, or missing/blank content, is a projection failure. Preserve the SDK return exactly within the bounded audit, mark why it could not yield a decision, and do not apply an action or retry inference for that return. Returned thinking stays separate and cannot replace the answer.
- **OL4 Accounting and inspection.** The provider is `ollama` in all phases. Record native `prompt_eval_count` and `eval_count` when exposed. Preserve zero and absence separately. Sum a token total only when both are known. A returned cached prompt count is an input subset when the pinned SDK exposes it. Never derive reasoning tokens from thinking text or price this call using another provider's tariff. Carry the known subtotal and nullable total under SPEC-PRICING. Verify the original Record, receipt, replay, Debug and Research through the shared provider-call contract, including an observed return with no decision.
- **OL5 Boundaries.** Normal construction and clone create an independent client without provider traffic. Assembly preparation, installation, replay and export do not infer, install models or start the server. Missing SDK, connection failure, missing model and returned projection failure are distinguishable. Installation instructions for the optional SDK point to the `ollama` extra.

## 6. Data Flow & Interaction
- Player lifecycle calls `_invoke_model` for each phase:
  1. **Handshake**: Build handshake messages → `_invoke_model(...)` → provider metadata stored in handshake extras.
  2. **Turn**: Build turn messages → `_invoke_model(...)` → action controller parse.
  3. **Conclusion**: Optional reflection messages → `_invoke_model(...)`.
- `_invoke_model` collects metadata, updates totals, and returns `(response_text, metadata)` to the player lifecycle method. Prompt/response history is then recorded by `Player._record_exchange()`.
- Recorder/spectators consume usage metadata from `HandshakeResult` / `ActionResult` extras.

## 7. Error Handling & Edge Cases
- MUST raise informative `ImportError` if provider SDK missing.
- MUST raise `ValueError` for a missing required model or an authenticated transport without a valid credential path. An explicitly credential-free transport follows its own authentication contract.
- MUST catch provider exceptions inside retry loop, log retry attempt, and backoff before retrying.
- MUST surface exhausted provider attempts as typed response unavailability so Console can preserve an incomplete lifecycle outcome without confusing it with Controller rejection or a programming error.
- SHOULD support provider-specific quirks (e.g., OpenAI Responses API instructions/input mapping and max_output_tokens, Anthropic role mapping, Gemini token estimates and structured role mapping) while keeping metadata shape consistent.

## 8. Examples

Provider examples require the caller's configured provider access and authorization.
Model identifiers below are explicit examples, not a provider-availability guarantee.
Templates are literal text unless supplied as supported template files.

```python
from agentdeck import ActionOnlyController, GPTPlayer

player = GPTPlayer(
    name="AggressiveBot",
    model="gpt-4o-mini",
    controller=ActionOnlyController(),
    max_tokens=200,
    temperature=0.2,
)
```

A custom adapter captures the exact call arguments immediately before its SDK
invocation. `CustomSDK` and its response fields below stand for the integration's
own official SDK; they are not AgentDeck APIs. Initialization disables that SDK's
hidden retries when the SDK supports such configuration, leaving attempts visible
to AgentDeck. Adapt these constructor options to the actual SDK.

```python
from agentdeck.players.llm_player import LLMPlayer

class CustomAPIPlayer(LLMPlayer):
    PROVIDER = "custom"
    api_key_env_var = "CUSTOM_API_KEY"

    def _initialize_client(self):
        self.client = CustomSDK(api_key=self.api_key, max_retries=0)

    def _make_api_call(self, messages):
        arguments = {"model": self.model, "messages": messages, **self.config}
        if self.instructions:
            arguments["instructions"] = self.instructions  # Use the SDK's native field.
        if self.temperature is not None:
            arguments["temperature"] = self.temperature
        if self.max_tokens is not None:
            arguments["max_tokens"] = self.max_tokens
        self._capture_sdk_request("custom.generate", arguments)
        response = self.client.generate(**arguments)
        return response.text, {
            "tokens_used": response.tokens,
            "prompt_tokens": response.prompt_tokens,
            "completion_tokens": response.completion_tokens,
            "cost": response.cost,
            "model": self.model,
            "provider_model": response.model_name,
        }
```

### Extended Example: Multi-Provider Tournament

`FixedDamageGame` accepts two participants, so a round robin executes each pair.
The Console owns runtime bindings and lifecycle exchanges.

```python
from itertools import combinations
from agentdeck import (
    ActionOnlyController, AgentDeck, AgentDeckConfig, ClaudePlayer,
    FixedDamageGame, GeminiPlayer, GPTPlayer,
)

players = [
    GPTPlayer(name="OpenAI", model="gpt-4o-mini",
              controller=ActionOnlyController(), temperature=0.7, max_tokens=512),
    ClaudePlayer(name="Anthropic", model="claude-haiku-4-5",
                 controller=ActionOnlyController(), temperature=None, max_tokens=512),
    GeminiPlayer(name="Google", model="gemini-2.5-flash-lite",
                 controller=ActionOnlyController(), temperature=0.7, max_tokens=512),
]
for pair_index, pair in enumerate(combinations(players, 2)):
    config = AgentDeckConfig(run_dir=f"agentdeck_runs/provider-pair-{pair_index}")
    with AgentDeck(game=FixedDamageGame(), session=config) as deck:
        results = deck.play(list(pair), matches=10, seed=42)
        print(pair_index, results.win_rates)
```

### Extended Example: Conversation Manager Integration

The Console normally creates and binds managers. A direct lifecycle integration
can bind its own manager as below. Context-selection policy belongs to LLMPlayer;
ConversationManager retains the exchanges independently of that selection.

```python
from agentdeck import ActionOnlyController, GPTPlayer
from agentdeck.core.conversation import ConversationManager
from agentdeck.core.types import HandshakeContext

player = GPTPlayer(
    name="ReasoningBot", model="gpt-4o-mini", controller=ActionOnlyController(),
    max_tokens=128, context_policy="full_history",
)
manager = ConversationManager(player_name=player.name)
player.bind_conversation_manager(manager)
context = HandshakeContext(
    match_id="example-match", player_name=player.name, opponent_names=["Other"],
    game_name="FixedDamageGame", seed=42,
    metadata={"game_instructions": "Available actions are ATTACK and POTION."},
)
bundle = player.build_handshake_bundle(context)
response = player.execute_handshake(bundle, context)
for message in manager.history():
    print(message["role"], message["content"][:50])
```

## 9. Testing Strategy
| Focus | Invariants | Verification |
|-------|------------|--------------|
| Credential resolution | CC1-CC3 | Instantiate with/without API key; assert env fallback and `_initialize_client` errors.
| Retry logic | RE1-RE3 | Inject failing `_make_api_call`; assert exponential backoff, logger retries, and terminal PlayerResponseUnavailableError.
| Metadata completeness | MA1-MA4 | Stub provider response; ensure usage info/ cost / retries update correctly (handshake + turns).
| Conversation handling | CH1-CH3 | Bind mock conversation manager vs none; ensure history recorded/reset, handshake preserved.
| Pricing integration | PI1-PI3 | Verify PROVIDER constant, known-zero versus unavailable rates/usage, tariff provenance and warnings. The legacy float fallback stays compatible; execution metadata never converts unknown cost to zero.
| Prompt metadata | PM1-PM4 | Verify response_text, usage_info, phase captured in metadata; assert JSON-serializable.
| Optional OpenAI temperature | OR6 | Set `temperature=None`; assert the SDK request and provider-call audit omit the field while Player introspection preserves `None`.
| Optional Anthropic temperature | AR2 | Set `temperature=None`; assert the native request and provider-call audit omit the field while Player introspection preserves `None`.
| Anthropic SDK temperature compatibility | AR3 | Exercise SDK method shapes with and without the generated native parameter; assert explicit temperature remains exact in either `temperature` or `extra_body` and in provider-call audit.

### Concrete Test Examples

These snippets share a deterministic adapter fixture and make no provider calls.
Capturing its synthetic SDK arguments exercises the real custody path; a stub
that skips capture does not model a dispatched attempt.

```python
import json
from unittest.mock import patch
import pytest
from agentdeck import ActionOnlyController, ClaudePlayer, GeminiPlayer, GPTPlayer
from agentdeck.core.conversation import ConversationManager
from agentdeck.core.prompt_builder import PromptBundle
from agentdeck.core.types import HandshakeContext, PlayerResponseUnavailableError
from agentdeck.players.llm_player import LLMPlayer

class FixturePlayer(LLMPlayer):
    PROVIDER = "fixture"
    api_key_env_var = "SPEC_FIXTURE_API_KEY"

    def _initialize_client(self):
        pass

    def _make_api_call(self, messages):
        self._capture_sdk_request("fixture.generate", {"messages": messages, "model": self.model})
        return "OK", {
            "tokens_used": 100, "prompt_tokens": 60, "completion_tokens": 40,
            "cost": 0.002, "model": self.model,
        }

def make_player(**options):
    return FixturePlayer("Test", api_key="inert-fixture-key", model="fixture-model",
                         controller=ActionOnlyController(), **options)
```

#### Test 1: Credential resolution with fallback (CC1)

```python
def test_api_key_resolution(monkeypatch):
    monkeypatch.setenv("SPEC_FIXTURE_API_KEY", "inert-environment-key")
    player = make_player()
    assert player.api_key == "inert-fixture-key"
    player = FixturePlayer("Test", model="fixture-model", controller=ActionOnlyController())
    assert player.api_key == "inert-environment-key"
    monkeypatch.delenv("SPEC_FIXTURE_API_KEY")
    with pytest.raises(ValueError, match="SPEC_FIXTURE_API_KEY"):
        FixturePlayer("Test", model="fixture-model", controller=ActionOnlyController())
```

#### Test 2: Exponential backoff on retries (RE1)

```python
def test_retry_exponential_backoff():
    player = make_player(max_retries=3, retry_delay=0.1)
    def failing_api_call(messages):
        player._capture_sdk_request("fixture.generate", {"messages": messages})
        raise ConnectionError("Synthetic transport failure")
    with patch.object(player, "_make_api_call", side_effect=failing_api_call) as calls:
        with patch("agentdeck.players.llm_player.time.sleep") as sleep:
            with pytest.raises(PlayerResponseUnavailableError):
                player.get_response("Reply OK.")
    assert calls.call_count == 4
    assert [call.args[0] for call in sleep.call_args_list] == [0.1, 0.2, 0.4]
    assert len(player.provider_call_journal.entries()) == 4
```

#### Test 3: Usage metadata accumulation (MA1, MA2)

```python
def test_usage_metadata_accumulation():
    player = make_player()
    player.get_response("First request")
    player.get_response("Second request")
    assert player.last_usage_info["tokens"] == 100
    assert player.last_usage_info["cost"] == 0.002
    stats = player.get_stats()
    assert stats["total_tokens"] == 200
    assert stats["total_cost"] == pytest.approx(0.004)
    assert stats["avg_response_time"] >= 0
```

#### Test 4: Conversation history management with manager (CH1)

```python
def test_conversation_manager_delegation():
    player = make_player()
    manager = ConversationManager(player_name=player.name)
    player.bind_conversation_manager(manager)
    context = HandshakeContext(
        match_id="fixture-match", player_name=player.name, opponent_names=["Other"],
        game_name="FixtureGame", seed=1,
        metadata={"game_instructions": "Choose ATTACK or POTION during gameplay."},
    )
    player.execute_handshake(player.build_handshake_bundle(context), context)
    assert [entry["role"] for entry in manager.history()] == ["user", "assistant"]
    assert manager.history()[-1]["content"] == "OK"
    assert player._local_history == []
```

#### Test 5: Conversation reset between matches (CH3)

```python
def test_conversation_reset():
    player = make_player()
    player._local_history = [{"role": "user", "content": "Earlier turn", "phase": "turn"}]
    player.reset_conversation()
    assert player._local_history == []
```

#### Test 6: Prompt metadata capture (PM1-PM4)

```python
def test_prompt_metadata_capture():
    player = make_player()
    response, metadata = player._invoke_model(PromptBundle(text="Your turn", blocks=[]), None)
    assert metadata["response_text"] == response == "OK"
    assert metadata["phase"] == "unknown"  # Direct invocation did not enter a lifecycle phase.
    assert metadata["usage_info"]["tokens"] == 100
    assert metadata["provider_call"]["sdk_response"]["response_text"] == response
    json.dumps(metadata, allow_nan=False)
```

#### Test 7: PROVIDER constant required (PI1)

```python
def test_provider_constant_defined():
    assert GPTPlayer.PROVIDER == "openai"
    assert ClaudePlayer.PROVIDER == "anthropic"
    assert GeminiPlayer.PROVIDER == "google"
```

## 10. Open Questions / Future Work

### Streaming Response Support
- Should LLM players support **streaming responses** for long-form generation (e.g., conclusion reflections)?
- How to capture metadata (tokens, cost) for partial stream chunks while maintaining determinism?

### Batch API Integration
- How should players integrate with **batch APIs** (e.g., OpenAI Batch API) for cost savings on large tournaments?
- Should console orchestrate batch submission, or should players handle batching internally?

### Multi-Modal Input Support
- Should `_make_api_call` support **images, audio, or video** in messages for multi-modal models?
- How to extend metadata capture for non-text input tokens and costs?

### Provider-Specific Optimizations
- Should players expose **provider-specific features** beyond the usage and response facts already returned by declared calls (e.g., Anthropic prompt caching or provider-managed history)?
- How to balance standardization vs provider-specific performance gains?

### Cost Budget Enforcement
- Should players enforce **per-match or per-tournament cost budgets** to prevent runaway expenses?
- How to gracefully abort matches when budget exhausted?

### Model Fallback Chains
- Should players support **automatic model fallback** (e.g., GPT-4o → GPT-4o-mini on rate limit)?
- How to track which model was actually used for each call in metadata?

### Async LLM Calls
- Should `_invoke_model` support **async/await** for concurrent handshake processing?
- How to maintain conversation ordering with parallel turn execution?

### Provider Authentication Beyond API Keys
- Should players support **OAuth, IAM roles, or service accounts** for enterprise deployments?
- How to handle credential refresh and rotation during long-running tournaments?

## 11. Design Rationale
- Unified `_invoke_model` ensures handshake, turns, and conclusion share identical retry/metadata semantics.
- Defaults (Null templates, AcceptOK handshake) let researchers spin up players quickly while enabling deeper customisation.
- Usage metadata is critical for budgeting and fairness studies; spec enforces consistent capture across phases.

## 12. References

### Specifications
- [SPEC.md](./SPEC.md) §2.4 (Reproducibility via token/cost/retry metadata capture)
- [SPEC.md](./SPEC.md) §3.2 (Separation of concerns: LLM transport vs prompt composition vs parsing)
- [SPEC-PLAYER.md](./SPEC-PLAYER.md) v1.0.0 (Three-phase lifecycle: handshake → turn → conclusion)
- [SPEC-CONTROLLER.md](./SPEC-CONTROLLER.md) v1.0.0 (Controller parsing post-LLM, provider-agnostic validation)
- [SPEC-CONSOLE.md](./SPEC-CONSOLE.md) v0.3.0 (Console orchestration, handshake enforcement)
- [SPEC-PROMPT-BUILDER.md](./SPEC-PROMPT-BUILDER.md) (Template-driven prompt composition, message array construction)
- [SPEC-OBSERVABILITY.md](./SPEC-OBSERVABILITY.md) §3.1.1 (Player lifecycle events with metadata)
- [SPEC-RECORDER.md](./SPEC-RECORDER.md) v1.0.0 §6.7 (Prompt metadata capture: response_text, usage_info, phase)
- [SPEC-REPLAY.md](./SPEC-REPLAY.md) v1.0.0 (Dialogue array replay with LLM metadata preservation)
- [SPEC-PRICING.md](./SPEC-PRICING.md) v1.0.0 (PROVIDER constant requirement § 7.2, cost calculation integration)

### Instruction transport guidance

- [OpenAI text generation](https://developers.openai.com/api/docs/guides/text):
  use separate `instructions` and `input` with Responses. This names the SDK
  boundary; it does not claim to capture HTTP traffic or model internals.

## Instruction configuration hardening — approved 2026-10-28

For built-in provider Players, `instructions` (or compatible `prompt`) is the
single authored instruction input. Native instruction fields in provider options
(including generation_config and extra_body) MUST be rejected before dispatch,
even when equal, empty or null; the error directs callers to `instructions`.
This deliberately replaces silent override behavior. SDK-native field names
remain unchanged. Adapter mapping MUST preserve the exact instruction text,
including whitespace. Validate again before response acquisition so mutated
options cannot bypass this guarantee. Historical custody remains unchanged.

## Consolidated response integrity amendment — 2026-12-05

`ProviderRequestError(message, diagnostic=...)` retains JSON diagnostic facts.
Only literal `retryable: true` permits a further configured attempt; false, null,
missing, and non-boolean values stop immediately. Untyped legacy exceptions
retain their retry policy. Explicit `dispatch: not_started` denotes a local
contract failure and is propagated without claiming provider unavailability.
Once an adapter returns a response, later normalization or telemetry failures
never regenerate it. Custody failures remain fail-closed. Received empty OpenAI
responses preserve status, incompleteness, refusal text, and usage for Controller
validation. They are evidence of a received response, not a successful decision.
