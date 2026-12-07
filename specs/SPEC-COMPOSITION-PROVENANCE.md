# Composition provenance: selected templates and preserved sources

Version: 1.0.0. Status: Approved for the consolidated public release; original contract 2026-09-12.

Scope: block 2 of the reviewed recording wave. Complements SPEC-PLAYER,
SPEC-LLM, SPEC-PROMPT-BUILDER, SPEC-PREPARATION-CONFIGURATION and SPEC-ASSEMBLY.

## Selection and observation

The Match-start configuration describes values known at that instant, not a
prediction of later interactions. Player-owned defaults, Game handshake defaults
and explicit Player overrides MUST remain distinguishable. The same template
selection rules used for composition supply the description; no second render,
provider call or dynamic placeholder evaluation is permitted for inspection.

Native PromptBuilder preserves the selected template text, its UTF-8 identity,
origin and phase in composition metadata. Custom functions and bound providers
are identified as dynamic, with bounded source identity when available; a default
template is not presented as the effective implementation of a custom function.
Class/function source identity does not certify closures, imports, runtime
monkeypatches or a complete execution environment.

The observed composition travels with the actual interaction through gameplay,
parsing failure, handshake and conclusion where those native paths compose it.
Unavailable/custom paths remain explicit rather than invented. Controller
instructions used to build a prompt are captured from that invocation and reused
for its metadata; a second call to an effectful formatter is not evidence of the
first output. Raw prompt text and ordered SDK input retain their existing roles.

## Configuration scope

Native LLM descriptors include the system instruction and declared token limit,
plus known adapter-introduced effective limits with origin. An omitted request
field is not an unlimited limit or a known provider default. Describe does not
construct a new client or send requests. Values later observed in an SDK request
remain authoritative for that interaction.

Built-in component descriptors expose known configuration and bounded source
identity. Custom components keep their describe contract and an explicit coverage
limit. Equality of descriptors means equality in their recorded scope, not full
behavioral equivalence. Inspection must not serialize arbitrary private state,
credentials or the entire Python object graph.

## File templates and preparation

Public PlayerFactory template arguments accept the same Path inputs as Player.
Preparation records a portable source path, exact UTF-8 file content/byte hash
and the template text actually loaded under the existing newline semantics.
Those declared template sources enter the prepared plan identity without creating
Players. Sources outside the Assembly source root are rejected with a useful
diagnostic rather than silently omitted from a supposedly portable plan.

Execution revalidates the prepared source identities and checks native loaded
template identities before any participant inference. A changed source blocks
execution; an earlier preserved plan still resolves its original template bytes.
Once loaded, the native builder uses the captured text, not a later path read.
Both direct and prepared execution preserve the actual loaded template source.
Native LLM cloning preserves this loaded builder, including its source metadata,
instead of rereading paths or substituting defaults for dynamic composition.

The Match snapshot also projects the producer already captured by its Session.
No new Git discovery is performed per Match, and the producer's original scope,
origin and limitations remain unchanged.

This is bounded template preservation, not automatic discovery of every import,
asset or dependency. Old plans/Records are not backfilled. Session owns preserved
preparation; Match owns its initial configuration and observed interactions.

## Acceptance

Test Game default vs explicit Player override; same alias/model with different
system instructions; adapter-introduced vs omitted limits; Path preparation
without Player construction; source changes before execution; retained bytes of
plan A after correction B; custom composition and bindings without extra
evaluation; and observed identity through Record/replay/inspection. Include
CRLF source bytes, disabled conclusions, failed parsing and unknown custom
coverage. No model inference is needed to establish these contracts.
