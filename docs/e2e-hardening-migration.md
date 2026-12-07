# Execution migration for AgentDeck 0.5.0

AgentDeck preserves the full execution cycle while using an installed package
from Game construction through Research. Source publication and PyPI release are
separate steps.

- **Single-player Games:** override `on_action_parse_failure` and choose an
  explicit policy, usually `ParseFailurePolicy.ABORT_MATCH`. The inherited
  FORFEIT policy requires an opponent. The Console rejects this composition
  before acquiring responses.
- **Hangman parse-failure overrides:** use
  `on_action_parse_failure(player_name, error, turn_context)`, matching the Game
  contract. Update direct calls and overrides of the former `(player, error,
  state)` signature.
- **Local policy metadata:** `FixedDamagePolicyBot.model` now defaults to `None`.
  Group local bots by their Player identity/type, or pass an explicit `model`
  label if downstream reports require one. Its actions and damage rules are
  unchanged.
- **Batch errors:** ABORT now stops both serial and parallel batches with the
  original `MatchAbortedError`. Unexpected worker exceptions also propagate
  without a second scheduler wrapper. Already started work drains and keeps its
  Records and costs; pending work is cancelled best-effort. Handle partial
  Assembly/Study receipts rather than interpreting an exception as “nothing ran.”
- **Execution-error Records:** a started Match retains its observed events and
  last observed state, with `outcome: execution_error`, no invented winner, and
  the exception type/message. A response can exist in durable custody before a
  gameplay transition succeeds. Record cost totals and journal-only response
  counts are reconciled independently to avoid counting paid money twice.
- **Usage:** Assembly/Study `cost_usd` is the complete observed total, or `null`
  when any included cost is unavailable. `known_cost_usd` retains the known
  subtotal independently. Read `usage_coverage` to distinguish complete,
  partial and unavailable observations. Player totals accumulate across workers
  and batches. Unknown charges remain unknown.
- **Provider retries:** OpenAI, Anthropic and Google SDK transport retries are
  disabled. `LLMPlayer.max_retries` owns the retry budget, as SPEC-LLM RE1 and
  provider-call custody PC2/PC7 already require. Each HTTP attempt now has its
  own custody entry; `max_retries=0` permits one attempt even on HTTP 503.
- **CLI JSON:** stdout contains one envelope; preparation and Monitor output
  goes to stderr. Resolve artifact paths relative to `data.output_root`.
  `receipt_path`, `finding_path` and `report_path` are now relative; the explicit
  host `output_root` remains absolute. Human-readable CLI output is unchanged.
- **RenderResult:** metadata is a detached, immutable JSON snapshot, including
  nested containers. Construct a new RenderResult to change it. `None` remains
  accepted as empty metadata. Ordinary reads, JSON and deepcopy remain supported.
- **Study loading:** an incomplete receipt can contain the ordered prefix of
  attempted groups. “Complete” requires all selected groups. Duplicate,
  reordered and skipped groups remain invalid.
- **Replay timing:** `ReplayScheduler.max_delay` now defaults to infinity;
  real-time replay preserves recorded pauses instead of truncating each to one
  second. Use `speed=0` for automated analysis, or pass
  `ReplayScheduler(max_delay=1.0)` to retain the previous pause cap.

The [local-first example](../examples/local_first_demo.py) exercises an authored
Game through execution, Records and Research using public APIs. Game source
changes produce new implementation identities; never edit frozen Records or
replace historical pins to make a current execution appear identical.

## Preparation, participants and costs

Use validate_assembly to inspect independent static diagnostics before execution.
Retain blocked reports. A reserved Session can preserve a failure and corrected
preparations; it may be adopted once by one AgentDeck. Prepared execution binds
the selected plan; direct play must not inherit an unrelated earlier preparation.
File-backed templates preserve source bytes. Changed sources create new identities.
See [preparation](../specs/SPEC-PREPARATION-CONFIGURATION.md) and
[composition provenance](../specs/SPEC-COMPOSITION-PROVENANCE.md).

Legacy interaction behavior remains the default. Opt into contract-v1 through
AgentDeckConfig or ChoiceGame for one resolved view/response contract across
presentation, SDK integrity and parsing. Contract-integrity failures abort without
reinference; ordinary parsing failures retain their declared policy. TypeSafe's
static Choice controller requires compatible actions; it does not encode separate
targets or dynamic contract-v1 choices. Preserve Player instructions and close
clients after use.

Read cost_estimate.status, nullable total_usd and known_subtotal_usd together.
Do not present a partial subtotal as a complete cost. Retain native usage,
endpoint/tier and dated catalog provenance. Legacy numeric fallbacks cannot
establish authoritative execution cost.

## Recovery and continuation

A checkpoint resumes only a supported single turn-based Match at an intact
complete-turn boundary. Recreate equivalent components and supply credentials
explicitly. Changed runtime/source/configuration, unresolved provider attempts,
initialization, finalization and completed states prevent new provider work.
Resume writes a continuation Record and preserves prior Records.

Study recovery reads an inactive writer's durable facts without invoking Players.
Study continuation executes only never-attempted original AssemblyRuns in a fresh
output root; absence of a Record does not establish absence of dispatch. Supply
the complete receipt history, preserve original plan/slot/seed identities, and
retain blocked-run diagnostics. It does not retry failed calls or continue the
suffix of an attempted multi-match run.

See [checkpoint](../specs/SPEC-CHECKPOINT.md),
[Study continuation](../specs/SPEC-EXECUTION-CONTINUATION.md) and the
[0.5.0 release notes](releases/0.5.0.md) for supported compositions.
