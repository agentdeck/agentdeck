# Player-declared attack targets in BattleGame

Proposed on 2026-11-02 for the four-Player free-for-all and team encounters.

A Player acting in BattleGame can choose a living recipient when attacking.
With four living members, this exposes four choices in both modes. The actor,
each teammate, and each opponent are eligible. Clockwise seating remains the
turn order. Choosing an attack victim must be observable separately from the
decision to attack.

The decision view supplies the eligible identities and rules even with
`no_history`. The requested response appends one explicit field to an attack:

```text
ACTION: ATTACK
TARGET: GPT-5.4-nano-RC
```

The rationale treatment also requests a preceding `REASONING` field. The
Controller extracts the declared fields. The Game verifies that the exact
recipient exists and is alive before taking a random sample or committing
damage. Unresolved or ineligible declarations end the Match through the
existing parsing or application failure path, preserving the original response
and last committed state. No target is inferred from rationale, seating or HP.
POTION and HELP keep their respective self and rule-selected ally recipients.

The Record distinguishes the response, the declared target and the actual
transition. Historical Records preserve their original rule-selected targets.
Validation exercises non-neighbor attacks, self-elimination, friendly fire,
invalid declarations, replay, partial views, and both response treatments.

## Delegated architecture, product and Controller review

Approved 2026-11-02 before implementation under the maintainer's delegated
review authority. The canonical contracts are [Battle v2.0.0](../SPEC-GAME-BATTLE.md),
[Game v0.12.0](../SPEC-GAME.md) and [Controller v1.6.0](../SPEC-CONTROLLER.md).
The standard controllers bind to the Game's optional targeted verbs. Rule
validation remains with the Game. Each combatant sees the most recent action
and attack recipient per actor, also under partial information. The new Battle
default replaces automatic targeting. Exact re-execution of the previous Game
uses its historical revision. No historical Record is reinterpreted.
