# SPEC-GAME-BATTLE v2.0.0

> Status: Final
> Version: 2.0.0
> Last Updated: 2026-11-02
> Approval: Delegated architecture/product and execution-stack council, per maintainer authorization
> Compatibility: v1.0.0 at checkpoint 27abd3d used automatic clockwise attack targets. Its Records replay the recorded transitions. New Matches use the rules below.

## Purpose

A configurable turn-based combat Game for two or more independent Players or static teams. FixedDamage and VariableDamage remain unchanged historical Games. BattleGame composes TurnBasedGame and the shared [Teams contract](SPEC-TEAMS.md); it does not extend Console or Player with combat rules.

## Configuration and rules

```python
game = BattleGame(max_health=40, attack_damage=20, potion_heal=20,
                  starting_potions=1)
game = BattleGame(attack_damage=(10, 30), teams=[
    Team('blue', ('Llama3.2-3B-AO', 'Gemma-7B-RC')),
    Team('red', ('Gemma-7B-AO', 'Llama3.2-3B-RC')),
])
```

- Defaults: 100 HP, fixed 20 damage, healing 30, three potions, full information.
  Health/damage/healing must be positive integers (not booleans), inventory a
  nonnegative integer. Damage may be an inclusive pair of positive integers,
  lower <= upper. Variable damage uses only the supplied turn RNG. Fixed damage
  does not consume a random sample. JSON descriptors preserve the effective range.
- Accept at least two distinct nonempty Player names. Individual mode has no
  teams. Team mode requires at least two teams covering the roster exactly once;
  unequal sizes are permitted. A single cooperative team is supported by the
  generic Team/result contract, not by this combat Game.
- Initial order is the effective ordered roster supplied by Console. Living
  Players act clockwise; elimination removes them from rotation without removing
  their state or identity. The Game does not override Console's initial order.
- `ATTACK` is the only verb in `targeted_actions`. The Player declares the exact
  name of any living combatant, including the actor and any teammate. The Game
  checks eligibility against pre-turn state before drawing damage or changing
  HP. The declared recipient takes fixed or sampled damage, floored at zero HP.
  A lethal self-attack or friendly attack uses the usual elimination and
  terminal rules. See [the Controller response contract](SPEC-CONTROLLER.md).
  Missing, ambiguous or extraneous target declarations abort through the parse
  policy. An unknown or eliminated target fails at application. Both paths
  preserve the prior state and the attempted response.
- `POTION` spends the actor's own potion to heal them, capped at max HP. With no
  potions it consumes the turn without healing, preserving FixedDamage's rule.
- Team mode also offers `HELP`: spend the actor's potion to heal the next living
  ally clockwise, with the same cap. No living ally or no potion makes HELP a
  documented no-op that consumes the turn. It never revives an eliminated member.
  This supports self-vs-ally aid choices, not selection among multiple allies.
- Canonical state includes health, inventory, last actions, turn, seat order,
  actual teams when present, and last_resolution with actor, action, recipient,
  actual damage/healing and resource/HP before/after. `last_attack_target` maps
  each actor to the recipient of their most recent action when that action was
  ATTACK. Its value is null before they act or after their POTION or HELP. It is
  a public per-actor summary, updated only on a committed action. Records retain
  every applied attack and its recipient. Updates and views must not mutate their inputs.
- Each decision view contains complete current rules, objectives, formation,
  eligible attack targets, healing recipients and the public last action and
  attack target of each Player. Partial information exposes living identities
  and the same public decisions while revealing only the actor's HP and stock.
  The standard renderer/template supplies this view with `no_history`. The
  Game's Handshake requests readiness only; the turn includes Controller format.
- Last living individual wins in FFA. Last team with a living member wins in team
  mode, even if a teammate was eliminated; all other teams lose. Nobody alive
  declares an explicit draw (team maps for teams, legacy None for individual).
  A parse failure aborts rather than selecting an arbitrary winner. External
  turn limits remain inconclusive. Unknown/eliminated actors and invalid actions
  fail; mutable state and memberships remain consistent with the Game rules.


## Validation

Exercise four-Player individual and 2×2 Matches through both built-in
Controllers. Choose a non-neighbor, self and teammate, including a lethal
attack. Compare the eligible roster in the actual decision input, the
declared target in Controller metadata, and recipient, damage and HP in the
committed transition and replay. Verify malformed or ineligible targets
preserve the previous state. Check self and ally healing, clearing the actor's
last attack target after healing, elimination rotation, seeded damage, team
results and partial views. Actual decision inputs must contain the complete
rules without retained Handshake context. Historical automatic targets remain
attributable to their original version.
