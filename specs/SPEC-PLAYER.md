# SPEC-PLAYER: Three-Phase Player Contract

> Status: Final
> Version: 1.7.0
> Last Updated: 2026-10-31
> Implementation: Implemented
> Audience: Game authors, Player implementers, execution operators

## 1. Purpose
- Provider adapters obey `SPEC-LOCAL-SAFETY` LS1–LS3: credential values are
  excluded from error chains, retry logs and persisted provider captures;
  redacted payloads identify that limitation rather than claiming exact capture.

Selected template/source and bounded component coverage are specified by
[SPEC-COMPOSITION-PROVENANCE](SPEC-COMPOSITION-PROVENANCE.md).
- Define the contract every Player—provider-backed or human-controlled—must satisfy across the three lifecycle phases: **handshake**, **turn decisions**, and **conclusion**.
- Guarantee deterministic prompt assembly, controller parsing, and metadata capture for reproducible experiments.
- Provide a configurable structure so researchers can swap templates, controllers, and renderers without touching console flow.

## 2. Scope & Philosophy Alignment
- Upholds `SPEC.md` §3.2 separation: console orchestrates, games own rules, and Players obtain submissions that Controllers convert into valid actions.
- Supports `SPEC.md` §2.4 reproducibility by capturing prompt blocks, raw responses, applicable usage info, and lifecycle events.
- Lifecycle follows the consensus handshake-first design; handshake is always mandatory (no policy configuration).
- **Clean slate design**: v1.0.0 contract assumes modern three-phase lifecycle with prompt metadata capture—no legacy handshake policy system, no backward compatibility shims.
- Non-goals: provider transport details (`SPEC-LLM.md`), renderer internals (`SPEC-RENDERER.md`), or console orchestration (`SPEC-CONSOLE.md`).

## 3. Responsibilities
- **Handshake phase (two-step)**: Build a deterministic handshake prompt bundle without obtaining a response, then obtain a raw acknowledgement using that exact bundle and return it for console validation while preserving the exchange in history.
- **Turn phase**: Compose deterministic prompts via `PromptBuilder`, obtain a raw response, parse actions with the bound controller, and return `ActionResult` with metadata.
- **Conclusion phase** *(policy-driven)*: Base `Player` implementations MUST record conclusion prompt metadata and MAY return `None`; provider-backed subclasses MAY additionally invoke an LLM and return reflection text while keeping the same metadata contract. Template-driven conclusion prompts MUST hide engine-only bookkeeping keys from default Player-facing views.
- **Component management**: Provide controller, renderer, prompt builder, and (optionally) conversation manager. Controller handles all lifecycle phases (handshake, turn, conclusion) per SPEC-CONTROLLER.
- **Metadata capture**: Attach prompt blocks, raw responses, lifecycle phase, controller metadata, and provider usage/retry metadata only when those concepts apply.

## 4. Public API
- `Player(name, *, controller, renderer=None, handshake_template=None, turn_template=None, conclusion_template=None, model=None, **config)`
  - **v1.3.0 change**: Handshake is split into build + execute steps so Console can emit `PLAYER_HANDSHAKE_START` before response acquisition.
  - **v1.2.0 change**: Single `controller` parameter (required) replaces `handshake_controller` plus a separate turn controller. Controller handles all lifecycle phases per SPEC-CONTROLLER.
  - Defaults: `renderer` defaults to `TextRenderer()`.
  - Builder fallback templates (a Game-authored handshake takes precedence unless the Player selects an explicit template):
    - `handshake_template`: `"You are playing {game_name}.\nYour participant name is {player_name}.\n\n{game_instructions}\n\n{player_instructions}\n\nWhen gameplay begins, use this response format:\n{controller_format}\n\nFor this initial acknowledgement:\n{handshake_controller_format}"` (front-loads all instructions)
    - `turn_template`: `"{game_view}\n\n{controller_format}"` (current state plus the decision protocol)
    - `conclusion_template`: `"=== Match Concluded ===\n\n{outcome}\n\nFinal state:\n{game_view}"` (shows outcome and final view)
  - Template parameters accept:
    - **Literal strings**: Inline template content (e.g., `"You are playing {game_name}..."`)
    - **Path objects**: File path to load (e.g., `Path("prompts/handshake.txt")`)
    - When `Path` provided, player loads file contents (UTF-8) before use
    - Raises `FileNotFoundError` if path doesn't exist, `UnicodeDecodeError` if not valid UTF-8
  - Note: `{player_instructions}` renders empty string when not provided in handshake metadata, so the default template works with or without it.
  - `controller` is required. Controller provides handshake validation (default accepts only `OK`), turn parsing, and optional conclusion parsing.
  - Templates control what appears in each phase—researchers choose which placeholders to include.
- `build_handshake_bundle(context: HandshakeContext) -> PromptBundle`
  - MUST render the handshake template (player override > game default > minimal built-in) and return the exact `PromptBundle` that will be presented to the Player's response source.
  - MUST NOT obtain a response or mutate conversation history.
  - MUST populate `{controller_format}` using `controller.get_format_instructions()` and `{handshake_controller_format}` using `controller.get_handshake_format_instructions()`.
  - Native composition MUST provide `{player_name}` from `HandshakeContext.player_name`, alongside `game_name`, `game_instructions`, and `player_instructions`. It is the participant identifier, not an inferred Game role, seat number or objective.
  - Availability does not require inclusion: the selected template chooses whether the identity appears. Explicit `PromptBuilder.bind()` providers retain precedence; custom composition receives the identity through `PromptContext.extras`.
  - Common instructions are inserted literally. The Player MUST NOT rewrite names or recursively expand placeholders inside those instructions. Arbitrary handshake metadata, opponent rosters, seeds and hidden Game state are not automatically forwarded to template bindings.
- `execute_handshake(bundle: PromptBundle, context: HandshakeContext) -> HandshakeResponse`
  - MUST obtain a response using `bundle.text`, return raw acknowledgement text, and preserve the exchange in history.
  - MUST NOT validate; console calls `controller.validate_handshake(raw_response, context)` per SPEC-CONTROLLER.
- `decide(game_state: dict, *, turn_context: TurnContext) -> ActionResult`
  - MUST keep `game_state` immutable, build prompt via `PromptBuilder`, obtain a raw response, parse it via `controller.parse()`, and return `ActionResult` with metadata.
- `conclude(result: MatchResult, *, match_context: MatchContext) -> Optional[str]`
  - OPTIONAL; default implementation records conclusion prompt metadata (using `match_context.conclusion_prompt` when present, otherwise the default conclusion template) and returns `None`.
  - When using template-driven conclusion composition (`match_context.conclusion_prompt` is absent), players MUST sanitize engine bookkeeping fields from the state rendered into `{game_view}` (at minimum `_turn_count` and `_first_player_idx`).
  - When `match_context.conclusion_prompt` is present, that prompt is treated as explicit caller-owned text and is sent verbatim.
  - When overridden, MUST return a reflection string or `None` and MUST record prompt metadata for conclusion events.
  - Console policy determines whether this method is invoked for a given match.
- `clone() -> Player`
  - Default implementation uses `copy.deepcopy` and clears runtime bindings (`conversation_manager`, `logger`) so the console can rebind them.
  - Players with non-serialisable state (e.g., LLM SDK clients, sockets, thread locks) MUST override this to construct a fresh instance that preserves configuration and aggregate metrics while recreating external resources (see SPEC-PARALLEL §5).
- `get_response(prompt: str) -> str`
  - Abstract hook used by all lifecycle methods; subclasses MUST obtain and return the exact raw response for the current interaction.
- `HumanPlayer(name, *, controller, renderer=None, response_reader=None, **player_config)`
  - Provider-free concrete Player for synchronous, local human control.
  - With no `response_reader`, presents the prompt on the terminal and reads one response from standard input.
  - An injected `response_reader(prompt) -> str` MAY replace terminal I/O for tests or another synchronous local adapter, but MUST NOT bypass the normal prompt, Controller, lifecycle, or Record pipeline.
  - Remote, asynchronous, reconnectable, hybrid, and account-backed human sessions are outside v1.5.0 scope.
- `bind_conversation_manager(manager)` / `reset_conversation()`
  - Integrate with console-injected `ConversationManager` and ensure history resets per match.
- Introspection helpers: base `Player` exposes `describe()` and `get_summary()`. Provider-backed subclasses such as `LLMPlayer` MAY additionally expose `get_stats()` for cumulative usage metrics.

## 5. Invariants & Guarantees
### 5.1 Handshake (HS)
1. **HS1**: Console MUST invoke `build_handshake_bundle` exactly once per match before turn `1`. Handshake is always mandatory.
2. **HS2**: `build_handshake_bundle` MUST be deterministic for identical inputs (same `HandshakeContext` → same `PromptBundle`).
3. **HS3**: Console MUST call `execute_handshake` with the exact `PromptBundle` returned by `build_handshake_bundle` (no re-rendering).
4. **HS4**: Players MUST preserve handshake prompts/responses in conversation history unless researcher explicitly opts out.
5. **HS5**: Players MUST return raw handshake responses in `HandshakeResponse.response_text`; console performs validation via `controller.validate_handshake()` per SPEC-CONTROLLER.
6. **HS6**: Players SHOULD use the default handshake template; controller's default validation accepts only `OK`.
7. **HS7**: A provider-backed Player that exhausts its declared attempts before any response is committed MUST raise `PlayerResponseUnavailableError` with attempt provenance. It MUST NOT return an empty/canned handshake response. Console owns the canonical incomplete Match projection.

### 5.2 Prompt Pipeline (PP)
6. **PP1**: PromptBuilder MUST substitute placeholders deterministically based on template and provided data (same inputs → same prompt).
7. **PP2**: Renderer output MUST remain unmodified other than joining; when renderer returns `RenderResult`, metadata MUST be stored under `renderer_output`.
8. **PP3**: Templates control which content appears in each phase; if a placeholder is in the template, it MUST be rendered; if absent, it MUST NOT appear.

### 5.3 Decision Semantics (DS)
9. **DS1**: Turn controller `parse` MUST be called exactly once per decision; parse failures MUST surface via `ActionParseError` rather than fallback actions.
10. **DS2**: Returned `ActionResult.metadata` MUST include raw prompt, prompt blocks, raw response, retries, attempt durations, usage info (if available), and controller metadata.
11. **DS3**: Players MUST log controller failures via bound logger (if present) and propagate parsing failures without mutating state.
12. **DS4**: LLM players MUST capture `usage_info` in `ActionResult.metadata` with `prompt_tokens` and `completion_tokens` fields for cost calculation (SPEC-PRICING § 7.1 M1-M2).

### 5.4 Conversation & State (CS)
13. **CS1**: Players MUST treat `game_state` arguments as read-only. Copies happen inside PromptBuilder/renderer when required.
14. **CS2**: When `ConversationManager` is bound, players MUST delegate history logging to it for all lifecycle phases; otherwise `_local_history` MUST track alternating user/assistant messages.
15. **CS3**: `reset_conversation()` MUST prepare the player for the next match by clearing local history (while leaving handshake templates intact).
16. **CS4**: Template-driven conclusion prompts MUST NOT expose engine bookkeeping keys in Player-facing text. Implementations MUST sanitize at least `_turn_count` and `_first_player_idx` before rendering `{game_view}`.
17. **CS5**: Replay/research reproducibility MUST remain based on locally recorded conversation history (ConversationManager or `_local_history`). Provider-managed history features MAY be added, but MUST be explicit opt-in and MUST NOT replace local prompt/response recording required by recorder/replay contracts.

### 5.5 Component Integrity (CI)
18. **CI1** (v1.2.0): Controller MUST be pluggable; MUST be deterministic and stateless. Controller handles all lifecycle phases (handshake, turn, conclusion) per SPEC-CONTROLLER.
19. **CI2**: Players MUST expose `describe()` / `get_summary()` including controller name, renderer, and prompt strategy (with truncation for large strings). Model, provider, temperature, token usage, and pricing fields MUST appear only when applicable and authoritative; provider-free Players MUST NOT fabricate them.
20. **CI3**: Players intended for parallel execution MUST supply a `clone()` implementation when default `copy.deepcopy` is insufficient (e.g., presence of LLM clients, sockets, thread locks). Implementations MUST recreate external resources while preserving configuration and aggregate metrics so worker clones behave identically to the original instance (see SPEC-PARALLEL §5).

### 5.6 LLM Provider Integration (LP)
21. **LP1**: Every LLMPlayer subclass MUST define a class-level `PROVIDER` constant identifying the provider (e.g., `"openai"`, `"anthropic"`, `"google"`) for cost calculation (SPEC-PRICING § 7.2 P1).
22. **LP2**: The model identifier MUST be accessible via the `model` attribute (already provided by `Player.__init__`) for pricing lookups.

### 5.7 Context Selection Audit (CTA)

23. **CTA1 Declared Policy**: Every provider-backed Player MUST expose one versioned context policy in `describe()`. The default is `full_history`; bounded and empty-history policies are explicit configuration.
24. **CTA2 Exact Selection**: Before each provider call, the Player MUST retain the ordered provider-neutral messages, a content hash, and identifiers for available, selected, and omitted history. The current turn remains distinguishable from retained history.
25. **CTA3 Isolation**: Selection uses only the current Player's current-match conversation. `reset_conversation()` clears content and provenance identifiers.
26. **CTA4 Additive Compatibility**: Consumers MUST label history reconstructed from older Records as reconstructed, never exact provider input.

### 5.8 Human-Controlled Players (HC)

27. **HC1 Same lifecycle**: `HumanPlayer` MUST use the same handshake, prompt construction, Controller parsing, `ActionResult`, Recorder, and replay path as every other Player. Games and Console orchestration MUST NOT branch on human control.
28. **HC2 Exact submission**: `HumanPlayer.get_response()` MUST return the human response exactly as supplied. It MUST NOT add protocol markers, normalize an action, retry invalid input, or select a fallback action. The Controller remains the only action-normalization authority.
29. **HC3 Honest provenance**: `HumanPlayer` MUST identify itself through its concrete Player type and interaction metadata. It MUST NOT claim a provider, model, provider usage, token counts, pricing, or zero-valued substitutes for absent provider activity.
30. **HC4 Local synchronous scope**: v1.5.0 supports one synchronous response per interaction through terminal input or an injected synchronous reader. Network transport, asynchronous suspension, reconnect, durable request identity, human accounts, and hybrid control are non-goals.
31. **HC5 Serialized execution**: `HumanPlayer` MUST reject cloning for parallel matches with an error directing callers to `concurrency=1`. No generic capability or concurrency taxonomy is introduced.
32. **HC6 Deferred generalization**: `PlayerDriver`, `PlayerKind`, generic request/submission envelopes, and a renamed Participant entity MUST NOT be introduced by this capability without a separately approved requirement and specification.

## 6. Data Structures
- **HandshakeContext**: `match_id`, `player_name`, `opponent_names`, `game_name`, `seed`, `handshake_template_id`, optional metadata. Provided by console so players can tailor handshake prompts.
- **HandshakeResponse** *(returned by `execute_handshake`)*:
  - `response_text` *(str, required)*: Raw acknowledgement (unvalidated).
  - `usage_info` *(dict, optional, provider-backed Players only)*: Tokens/cost metadata (same schema as ActionResult metadata).
  - `retries` *(int, optional)*: Retry count used by provider.
  - `retry_durations` *(list, optional)*: Backoff delays applied between retries.
  - `attempt_durations` *(list, optional)*: Durations for each attempt.
  - `provider_call` *(dict, optional)*: Exact context selection and provider-adapter call provenance for provider-backed Players.
- **PromptBundle** *(from SPEC-PROMPT-BUILDER)*:
  - `text` *(str)*: Fully rendered prompt string presented to the Player's response source.
  - `blocks` *(list)*: Rendered blocks with placeholder metadata for reproducibility.
- **HandshakeResult** *(returned by controller validate)*: `accepted`, `normalized_response`, `raw_response`, optional `reason`, optional `metadata`.
- **MatchContext**: Console-managed structure extended with `handshake_completed: bool` plus RNG info.
- **TurnContext**: Gameplay begins at `turn_number=1`. Optional `decision_id: str | None = None` identifies a simultaneous decision slot and is serialized only when supplied, preserving sequential shape. Multiple Players may share a phase/turn number; each context remains Player-specific. Policy failures retain the supplied decision identity.
- **ActionResult.metadata** *(required fields for pricing integration - SPEC-PRICING § 7)*:
  - `usage_info` *(dict, required for LLM players)*: Token usage information
    - `prompt_tokens` *(int)*: Number of input tokens (prompt, context, instructions)
    - `completion_tokens` *(int)*: Number of output tokens (response)
    - `total_tokens` *(int, optional)*: Sum of prompt + completion tokens
  - `decision_duration` *(float, recommended)*: Time spent on decision in seconds
  - `prompt_blocks` *(list, recommended)*: Structured prompt components for replay/analysis
  - `raw_prompt` / `prompt_text` *(str, required)*: The complete prompt presented for response
  - `raw_response` / `response_text` *(str, required)*: The complete raw response
  - `controller_metadata` *(dict, required)*: Metadata from action controller parsing
  - `renderer_output` *(dict, optional)*: Metadata from renderer when RenderResult returned
  - `retries` *(int, recommended)*: Number of retry attempts made
  - `attempt_durations` *(list, recommended)*: Duration of each attempt in seconds

## 7. Data Flow & Interaction
- **Handshake** (mandatory - v1.3.0): Console → `player.build_handshake_bundle(handshake_context)` → emit `PLAYER_HANDSHAKE_START` with prompt text → `player.execute_handshake(bundle, context)` → console calls `player.controller.validate_handshake(raw, context)` → emits `PLAYER_HANDSHAKE_COMPLETE|ABORT` → recorder stores acknowledgement.
- **Turn execution** (v1.2.0): Console → `player.decide(game_state, turn_context)` → PromptBuilder substitutes template placeholders → response acquisition (`get_response`) → `controller.parse()` parses → `ActionResult` returned → console emits gameplay events.
- **Conclusion** (policy-driven): Console → `player.conclude(result, match_context)` → optional reflection recorded.
- **Conversation logging**: When conversation manager exists, handshake/turn/conclusion prompts/responses MUST be recorded via manager API; otherwise player stores them locally.

## 8. Error Handling & Edge Cases
- MUST raise `NotImplementedError` if `get_response` not overridden.
- MUST surface handshake/controller errors through metadata and logger warnings; do not swallow exceptions.
- MUST propagate exhausted provider attempts as `PlayerResponseUnavailableError`, a `RuntimeError` subtype, so Console can distinguish response unavailability from Controller rejection and unrelated implementation failures.
- `HumanPlayer` MUST propagate reader exceptions unchanged and MUST raise `TypeError` when a reader returns a non-string value.
- Invalid human action text MUST follow the existing Controller parse-failure path; `HumanPlayer` MUST NOT reprompt automatically.
- MUST reset local history between matches (handshake always runs first in each match).
- SHOULD support "virtual handshake" experiments by overriding `execute_handshake()` to return canned responses.

## 9. Examples

```python
# Example 1: Deterministic custom Player with explicit coaching metadata.
from dataclasses import replace
from agentdeck import ActionOnlyController, Player

class AggressiveBot(Player):
    def __init__(self, name: str, *, coaching: str):
        super().__init__(name, controller=ActionOnlyController())
        self.coaching = coaching

    def build_handshake_bundle(self, context):
        metadata = {**(context.metadata or {}), "player_instructions": self.coaching}
        return super().build_handshake_bundle(replace(context, metadata=metadata))

    def get_response(self, prompt: str) -> str:
        return "OK" if getattr(self, "_active_phase", None) == "handshake" else "ACTION: ATTACK"
```

```python
# Example 1b: Built-in provider adapter retains LLM custody and accounting.
from agentdeck import ActionOnlyController, GPTPlayer
from agentdeck.players.llm_player import LLMPlayer

assert issubclass(GPTPlayer, LLMPlayer)
assert GPTPlayer.PROVIDER == "openai"
# Requires the caller's configured OpenAI access; construction makes no inference.
player = GPTPlayer("OpenAI participant", model="gpt-4o-mini",
                   controller=ActionOnlyController(), max_tokens=512)
```

Custom provider integrations implement `_initialize_client()` and
`_make_api_call()` as illustrated in [SPEC-LLM §8](SPEC-LLM.md#8-examples).
Overriding `get_response()` to call an SDK directly bypasses LLMPlayer's custody,
retry and accounting implementation.

```python
# Example 2: Local human-controlled Player.
from agentdeck import ActionOnlyController, HumanPlayer

human = HumanPlayer(name="Diego", controller=ActionOnlyController())
# The normal lifecycle presents prompts on the terminal; entered text passes
# through the Controller and is recorded as the exact response.
```

```python
# Example 3: Spectators receive payload keyword arguments, plus context.
from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame, MockPlayer, Spectator

class PlayerLifecycleTracker(Spectator):
    def on_player_handshake_complete(self, player, accepted, normalized_response=None, **kwargs):
        print("HANDSHAKE", player, accepted, normalized_response)

    def on_player_handshake_abort(self, player, reason=None, **kwargs):
        print("HANDSHAKE ABORT", player, reason)

    def on_gameplay(self, player, action=None, context=None, **kwargs):
        index = context.get("phase_index") if context else None
        print("TURN", index, player, getattr(action, "action", action))

    def on_player_conclusion(self, player, reflection_text=None, **kwargs):
        print("CONCLUSION", player, reflection_text)

config = AgentDeckConfig(run_dir="agentdeck_runs/lifecycle-example", max_turns=2)
with AgentDeck(game=FixedDamageGame(), session=config,
               spectators=[PlayerLifecycleTracker()]) as deck:
    deck.play([MockPlayer("Alice"), MockPlayer("Bob")], matches=1, seed=42)
```

```python
# Load existing UTF-8 template files using explicit Path objects.
from pathlib import Path
from agentdeck import ActionOnlyController, GPTPlayer

player = GPTPlayer(
    name="FileBot", model="gpt-4o-mini", controller=ActionOnlyController(),
    handshake_template=Path("prompts/handshake.txt"),
    turn_template=Path("prompts/turn.md"),
    conclusion_template=Path("prompts/conclusion.txt"),
)
# Missing files raise FileNotFoundError during initialization.
```

## 10. Testing Strategy

| Focus | Invariants | Verification |
|-------|------------|--------------|
| Handshake validation | HS1-HS6 | Ensure build+execute runs before turn 1, raw responses returned, defaults acknowledged, history preserved. |
| Prompt composition | PP1-PP3 | Run multi-turn match with different templates; assert correct placeholders rendered and renderer metadata preserved. |
| Parse failure propagation | DS1-DS3 | Mock controller parsing failure; ensure `ActionParseError` surfaces, metadata is preserved, and logger warnings remain informative. |
| Conversation logging | CS2-CS3 | Bind mock manager, run handshake + turns, ensure history entries recorded/reset. |
| Component defaults | CI1-CI2 | Instantiate without components; assert defaults and describe/get_summary content. |
| Human lifecycle parity | HC1-HC3 | Run human-controlled Games; assert exact prompt/response recording, normal Controller parsing, and absence of fabricated provider metadata. |
| Human serialized execution | HC5 | Prepare without interaction, execute with `concurrency=1`, and assert parallel cloning fails before prompting. |

### Concrete Test Examples

The following examples share these imports and use credential-free Players.

```python
from unittest.mock import patch
from agentdeck import (
    ActionOnlyController, AgentDeck, AgentDeckConfig, FixedDamageGame, MockPlayer,
)
from agentdeck.core.prompt_builder import PromptBuilder
from agentdeck.core.types import (
    HandshakeContext, LifecyclePhase, MatchContext, MatchResult, RenderResult, TurnContext,
)

def handshake_context(name):
    return HandshakeContext(
        match_id="example-match", player_name=name, opponent_names=["Other"],
        game_name="FixedDamageGame", seed=42,
        metadata={"game_instructions": "Available actions are ATTACK and POTION."},
    )
```

**Test 1: Handshake build+execute runs exactly once before first turn (HS1-HS3)**

```python
def test_handshake_runs_once_before_turn_one(tmp_path):
    player = MockPlayer("Alice")
    sequence = []
    original_build = player.build_handshake_bundle
    original_execute = player.execute_handshake
    original_decide = player.decide
    def build(context):
        sequence.append("build")
        return original_build(context)
    def execute(bundle, context):
        sequence.append("execute")
        return original_execute(bundle, context)
    def decide(*args, **kwargs):
        sequence.append("decide")
        return original_decide(*args, **kwargs)
    config = AgentDeckConfig(run_dir=str(tmp_path), max_turns=2, monitors=[])
    with patch.object(player, "build_handshake_bundle", side_effect=build):
        with patch.object(player, "execute_handshake", side_effect=execute):
            with patch.object(player, "decide", side_effect=decide):
                with AgentDeck(game=FixedDamageGame(), session=config) as deck:
                    deck.play([player, MockPlayer("Other")], matches=1, seed=42)
    assert sequence.count("build") == sequence.count("execute") == 1
    assert sequence.index("build") < sequence.index("execute") < sequence.index("decide")
```

**Test 2: Prompt metadata fields appear in ActionResult.metadata (DS2)**

```python
def test_prompt_metadata_captured():
    player = MockPlayer("Bob")
    state = FixedDamageGame().setup(["Bob", "Other"], seed=42)
    context = TurnContext(match_id="example-match", turn_number=1, turn_index=0,
                          player="Bob", started_at=0.0, duration=0.0)
    result = player.decide(state, turn_context=context)
    assert result.metadata["raw_prompt"]
    assert result.metadata["prompt_blocks"]
    assert result.metadata["raw_response"] == "ACTION: ATTACK"
    assert isinstance(result.metadata["controller_metadata"], dict)
    assert isinstance(result.metadata["renderer_output"], dict)
```

**Test 3: Conclusion hook returns reflections when implemented**

```python
def test_conclusion_returns_reflection():
    class ReflectivePlayer(MockPlayer):
        def conclude(self, result, *, match_context):
            reflection = f"I {'won' if result.winner == self.name else 'lost'}. GG!"
            self._record_exchange(f"Match winner: {result.winner or 'draw'}", reflection,
                                  phase="conclusion", prompt_blocks=[])
            return reflection
    player = ReflectivePlayer("Carol")
    result = MatchResult(winner="Carol", final_state={}, events=[], seed=42, metadata={})
    context = MatchContext(match_id="example-match", players=["Carol", "Other"],
                           game_name="FixedDamageGame", seed=42)
    assert player.conclude(result, match_context=context) == "I won. GG!"
```

**Test 4: Default handshake validation accepts "OK" (HS6)**

```python
def test_default_handshake_validation():
    player = MockPlayer("Dave", controller=ActionOnlyController())
    result = player.controller.validate_handshake("OK", context=handshake_context(player.name))
    assert result.accepted is True
```

**Test 5: PromptBuilder deterministic substitution (PP1)**

```python
def test_prompt_builder_deterministic():
    builder = PromptBuilder(handshake_template="Hello {game_name}!", turn_template="{game_view}")
    arguments = dict(phase=LifecyclePhase.HANDSHAKE, render_result=RenderResult(text="", metadata={}),
                     controller_format="", extras={"game_name": "Chess"})
    first = builder.compose(**arguments)
    second = builder.compose(**arguments)
    assert first.text == second.text == "Hello Chess!"
    assert first.blocks == second.blocks
```

**Test 6: Conversation reset prepares for next match (CS3)**

```python
def test_conversation_reset():
    player = MockPlayer("Eve")
    context = handshake_context(player.name)
    bundle = player.build_handshake_bundle(context)
    player.execute_handshake(bundle, context)
    assert len(player._local_history) == 2
    player.reset_conversation()
    assert player._local_history == []
    assert player.build_handshake_bundle(context).text == bundle.text
```

## 11. Design Rationale
- Explicit lifecycle hooks ensure handshake/onboarding is visible, testable, and always-on.
- Template-driven prompt composition keeps researchers in control—what you write is what is presented for response.
- Two-step handshake preserves separation of concerns: Console emits lifecycle events before/after response acquisition; Player owns the interaction; Controller validates.
- `HumanPlayer` deliberately reuses the existing `get_response()` seam. The capability corrects the ontology from "Player equals LLM" to "Player is something that plays" without predicting a generalized driver or transport architecture before product pressure requires one.
- The terminal is a default local adapter, not a new execution authority. Injected synchronous readers remain behind the same Player lifecycle, Controller, Recorder, and replay contracts.
- **Smart defaults (v1.2.0)**:
  - `controller` parameter is required. Controller provides default handshake validation (accepts only `OK`) per SPEC-CONTROLLER.
  - Builder default `handshake_template` includes the supplied common/individual instructions and explicitly separates future gameplay format from the current acknowledgement. Game-authored templates may include a different set of blocks.
    - Includes: `{player_name}`, `{game_name}`, `{game_instructions}`, `{player_instructions}` (optional), `{controller_format}`, `{handshake_controller_format}`.
    - Researchers can pass `player_instructions` via handshake metadata without reconfiguring templates.
    - When `player_instructions` not provided, placeholder renders as empty string (no template change needed).
  - Default `turn_template` includes `{game_view}` plus `{controller_format}`.
    - Game rules remain front-loaded in the handshake for token efficiency.
    - The decision protocol is repeated so memory-policy experiments do not silently
      alter the response contract.
  - Default `conclusion_template` provides closure: shows outcome and final state.
    - Gives players context for post-match reflection (if implemented).
    - Researchers can customize to prompt for specific analysis (e.g., "Reflect on your strategy:", "What would you change?").
    - Can be set to `None` to suppress prompt composition; `conclude()` may still run under policy but return `None`.
- **Template storage**: Templates can be inline strings OR `Path` objects pointing to files.
  - **Recommended practice**: Store templates as files for teams iterating on wording.
  - Files enable version control, copy/paste/tweak workflow, easier review, and reuse across experiments.
  - Example: `handshake_template=Path("prompts/handshake.txt")` loads UTF-8 content during player initialization.
- When `conclusion_template=None` is provided, `describe()` SHOULD report `"conclusion": None` under templates to signal composition is disabled.
- **Format placeholders**: `{handshake_controller_format}` and `{controller_format}` keep templates in sync with controller expectations (both placeholders populated during handshake for backward compatibility).
- Simplicity over configuration: Templates are the single source of truth; no parallel policy system to maintain.

## 12. Open Questions / Future Work

### Multi-Round Handshakes
- Should players support **multi-step handshakes** for complex onboarding (e.g., game rules → acknowledge → quiz → acknowledge)?
- How would multi-round handshakes integrate with conversation history and template system?

### Per-Match Player Overrides
- Should console support **per-match player configuration overrides** (e.g., different temperature or template for match N)?
- How to balance flexibility with reproducibility (overrides must be recorded)?

### Pause/Resume Support
- Should players support **pause/resume** during handshake or turns for interactive debugging?
- How would paused state be serialized for later resumption?

### Richer Conclusion Workflows
- Should `conclude()` support **multiple conclusion prompts** (e.g., strategy reflection → opponent analysis → lessons learned)?
- Could conclusion phase include **LLM-to-LLM dialogue** (players discuss the match)?

### Template Composition
- Should templates support **includes/imports** (e.g., `{include:common_rules.txt}`) for reusable fragments?
- How to handle template dependencies and version control?

### Prompt Metadata Validation
- Should Player enforce **metadata schema validation** before returning ActionResult (catch missing fields early)?
- What's the right balance between defensive validation and trust in PromptBuilder/Controller contracts?

### Conversation Manager Evolution
- Should `ConversationManager` support **branching histories** for A/B testing different prompts mid-match?
- How to support advanced conversation features (instructions, few-shot examples, token budgets)?

## 13. References

### Specifications
- [SPEC.md](./SPEC.md) §2.4 (Reproducibility requirements)
- [SPEC.md](./SPEC.md) §3.2 (Composition and separation of concerns)
- [SPEC-CONSOLE.md](./SPEC-CONSOLE.md) v0.3.0 (Handshake orchestration H1-H5)
- [SPEC-OBSERVABILITY.md](./SPEC-OBSERVABILITY.md) §3.1.1 (Player lifecycle events)
- [SPEC-RECORDER.md](./SPEC-RECORDER.md) v2.0.0 §6.7 (Prompt / interaction metadata capture)
- [SPEC-REPLAY.md](./SPEC-REPLAY.md) v2.0.0 (Event parity using canonical payloads)
- [SPEC-PROMPT-BUILDER.md](./SPEC-PROMPT-BUILDER.md) (Template-driven prompt composition)
- [SPEC-CONTROLLER.md](./SPEC-CONTROLLER.md) (Action and handshake controller contracts)
- [SPEC-RENDERER.md](./SPEC-RENDERER.md) v0.3.0 (Game view rendering)
- [SPEC-LLM.md](./SPEC-LLM.md) (Provider transport and API contracts)
- [SPEC-PRICING.md](./SPEC-PRICING.md) v1.0.0 (Pricing system integration and metadata requirements)
- [SPEC-GAME.md](./SPEC-GAME.md) v0.3.0 (Game rules and state management)

## Template provenance amendment — approved 2026-10-27

Player descriptions preserve origin of each configured phase template: default,
custom or disabled (explicit null conclusion template). Clone preserves these
origins, including eligibility for a Game handshake override. Effective overrides
are separate from the configured Player template. Session conclusion policy and
Game-supplied conclusion prompts remain separate from template availability.
