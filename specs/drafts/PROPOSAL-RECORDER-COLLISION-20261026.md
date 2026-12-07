# Proposed amendment: preserve existing Records when opening a recording lifecycle

> Status: Approved for implementation — maintainer delegated remaining audit decisions on 2026-10-26
> Date: 2026-10-26
> Scope: SPEC-RECORDER and SPEC-REPLAY; existing AgentDeck spectator composition

## Caller problem and prior contract

A caller may explicitly register a `Recorder` as a session spectator and later
replay a Record in that Recorder's output directory. SPEC-AGENTDECK S1–S3 require
the same spectator to receive replay events. Its `on_match_start()` currently
replaces the completed input with an initial stub. A completed replay changes
configuration/provenance metadata; an interrupted replay can leave only that
stub. The same filename collision can replace an existing batch summary.

SPEC-RECORDER AW3 establishes deterministic filenames, and PP1–PP3 require
progressive writes. Neither distinguishes a new lifecycle from an already open
one. Section 8 explicitly says: “Concurrent writes: Atomic replacement prevents
corruption (last write wins).” The immutable-snapshot rationale does not override
that express replacement policy. This proposal changes that policy; it is not
an implementation-only interpretation of AW3.

## Proposed contract

1. **Opening a Match:** a Recorder MUST refuse a new recording lifecycle whose
   deterministic target already exists. It MUST preserve the existing bytes
   and must not activate a recording or invoke collectors for the rejected
   lifecycle. A clear `FileExistsError` identifies the collision.
2. **Progressive persistence:** after successfully creating its initial Match
   artifact, the same open lifecycle continues its existing atomic progressive
   and final replacements. Closing it does not authorize reopening that target
   for replacement. No automatic renaming or overwrite option is introduced.
3. **Opening and publishing a batch:** an existing batch target is rejected at
   `on_batch_start()`, before replacing the Recorder's active batch state.
   Because the current batch artifact is first published at `on_batch_end()`,
   publication must also refuse a target that appeared since opening. It must
   not replace it or redirect the batch to an incoming, different batch ID.
4. **Initial publication:** the first publication of a Match or batch MUST NOT
   overwrite an existing target, including a concurrent initial publisher.
   The complete initial JSON is published atomically. A prior `exists()` check
   alone cannot establish this guarantee. Progressive replacement remains
   atomic; this amendment does not introduce a general lock or recovery service.
5. **Rejected lifecycle isolation:** rejection MUST NOT cause subsequent events
   to be appended to another active Record or buffered into the next Match.
   Existing spectator error isolation still applies. A directly invoked handler
   raises; an EventBus logs the handler failure and continues other spectators.
   The same Recorder must remain usable for a later fresh target.
6. **Replay:** before dispatching any events, ReplayEngine MUST preflight the
   built-in Recorders in its effective spectator set. If replay would open an
   already existing target, replay raises `FileExistsError` before callbacks or
   writes. Recorder-side protection remains authoritative for a later race.
   Recorders are not silently removed from session spectators. Re-recording into
   a fresh output directory remains supported as a new recording of the replay
   stream. Replay supplies proxy Games/Players; their configuration, source
   identity and provenance may be incomplete. This result must not be described
   as a complete/fidelity-preserving clone of the input Record, even when every
   recorded event was delivered. Collision protection alone does not restore
   the original metadata.

The supported ownership boundary is one Recorder lifecycle per target. This
does not promise recovery after external deletion/replacement or safe overlapping
lifecycles on one Recorder instance. Those are separate capabilities.

## Smallest specification changes

- SPEC-RECORDER AW1 and §8: replace unconditional “last write wins” with atomic
  first publication without replacement; retain atomic replacement for the
  already open Match lifecycle. Add the collision and batch-ID checks above.
- SPEC-RECORDER §7: describe refusal before starting a colliding Match/batch and
  isolation of rejected events. Keep existing progressive flush timing.
- SPEC-REPLAY §8: document the pre-dispatch Recorder collision error separately
  from SI3's isolation of exceptions during spectator callbacks.
- SPEC-AGENTDECK S1–S3 remain unchanged: the effective spectator set is preserved.

## Acceptance evidence required after approval

- Completed Record → replay with its session Recorder targeting the same path:
  clear failure before callbacks, byte-identical source, no partial replacement.
- Same test with an interrupting spectator: source remains intact because
  collision preflight occurs before that spectator runs.
- Replay into a fresh directory succeeds; normal live progressive/final writes
  still succeed, including inspection of an incomplete artifact after a crash. Reopening that file for execution is not authorized by this contract.
- A direct colliding Match start followed by handshake/end events and then a
  fresh Match cannot carry old events or usage into the fresh artifact.
- A colliding batch start and a target appearing before batch publication both
  preserve the existing summary. A mismatched batch-end ID cannot redirect it.
- Two initial publishers for the same target leave one complete JSON artifact;
  the losing publisher reports a collision and cannot perform later replacement.
- Existing lifecycle, replay, collector, spectator-isolation and atomic-write
  tests continue to pass under the clarified distinction.

## Alternatives considered

The smallest documentation-only option is to require callers to choose a fresh
Recorder directory before replay and retain last-write-wins. That leaves a
single routine replay call able to destroy evidence, so preservation is
recommended. A replay-only preflight narrows this particular exposure but leaves
direct Match and batch collisions unchanged. Removing Recorder from replay
would violate S1–S3. No generalized artifact registry is required.

## Decision recorded

On 2026-10-26 the maintainer authorized the audit agent to choose and implement
remaining corrections and present the change report for review. The preservation
policy above was selected, incorporated in SPEC-RECORDER2.6.0 and SPEC-REPLAY2.2.0,
and implemented with direct regressions, independent review and native Windows
acceptance. The destructive case and inadequate single-handler guard were
reproduced entirely with temporary local Mock artifacts. Historical Records were
not changed.
