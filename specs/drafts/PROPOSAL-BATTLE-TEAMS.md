# Battle Game and static Game-owned teams

> Status: Approved by delegated architecture/product and stack reviewers before implementation
> Date: 2026-11-01
> Scope: User-authorized BattleGame evolution and two four-Player local trials.

Historical approved proposal. The canonical contracts are now
[SPEC-TEAMS](../SPEC-TEAMS.md) and [SPEC-GAME-BATTLE](../SPEC-GAME-BATTLE.md).
SPEC-TEAMS v1.0.1 supersedes this proposal's omission of unclassified team
metadata with an explicit empty map; this preserved proposal is not the current
result contract.

## Purpose and boundaries

Preserve the bundled FixedDamageGame and VariableDamageGame and their historical
The Agentic Edge Records. Add BattleGame as an independently versioned Game for
two or more individual combatants or fixed teams. Reuse the normal turn mechanic,
Players, Controllers, runtime, Records, replay, Research and Debug.

Teams are optional Game configuration. Console receives the executable Players
and never assigns allies, applies a team briefing or decides combat rules. No
Team Player, matchmaking, random draft, changing membership, new scheduler,
target-parsing protocol or shared conversation is added.

## Game-owned team description

- Public immutable `Team(id: str, members: tuple[str, ...], name: str | None = None)`
  describes a team. Nonempty unique IDs, nonempty unique member names and an
  optional nonempty display name are validated. ID and display name are separate.
- `Game.__init__(*, teams=())` stores immutable Team values. Existing subclasses
  remain source-compatible. An unsupported Game does not acquire team rules just
  by inheriting the base class; its own constructor/setup must opt in.
- `Game.setup_teams(players)` validates that referenced members exist and belong
  to at most one team, then returns fresh JSON team descriptions. Coverage,
  minimum team count and game-specific restrictions remain the Game's rules.
- A supporting Game places that actual formation in canonical `state['teams']`,
  as a list of `{id, name, members}` descriptions. Configuration is not mutated
  across Matches. `Game.describe()` includes declared teams as JSON when present.
- This first contract supports fixed public affiliations. Observation filtering
  remains the Game's responsibility. Nothing implicitly shares HP, prompts,
  history, resources or information between members.

## Scoped team results

- `GameStatus` gains `team_outcomes: dict[str, str]` (empty by default), mapping team IDs
  to `win`, `loss`, `draw`, `success` or `failure`. A nonempty map is terminal only,
  uses declared IDs from canonical `state['teams']`, and cannot coexist with a
  scalar Player winner. Invalid declarations fail with descriptive diagnostics.
- Console preserves a copied map in `MatchResult.metadata['team_outcomes']`.
  `MatchResult.team_outcomes` is a derived read accessor, not a second authority.
  The canonical Record location is `metadata.match.team_outcomes`.
- Team classification never implies individual win/loss, contribution quality or
  survival. Cooperative success/failure is distinct from competitive win/loss.
  Aborted/truncated Matches without an observed terminal declaration omit it.
- A known terminal declaration survives a later Conclusion failure, in serial
  and concurrent execution, together with the original committed final state.
- Recorder summaries, replay, Stats, MatchResults, progress/reporting and Debug
  present team outcomes separately. Team-classified Matches are excluded from
  individual win-rate denominators; an all-team collection has no individual
  rate. Team IDs are scoped to their Match; aggregate counts are descriptive and
  do not certify that different formations are comparable.
- Legacy Records and Games retain existing scalar-winner semantics. No historical
  Record is reinterpreted or rewritten. Unknown team outcome is not a team draw.
- Conclusion policies `winner`/`loser` keep their individual-winner meaning and
  select nobody for team-only results. Use `all` or `specific` for team Matches.
  Conclusion outcome text must state the collective result without fabricating
  a winning individual. Existing Conclusion privacy limits remain unchanged.
- The inherited Game parse-failure policy is ABORT_MATCH when teams are declared;
  otherwise it retains existing behavior. A custom FORFEIT in a team Match is
  rejected rather than assigning victory to an arbitrary other Player.

## BattleGame configuration and rules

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
- `ATTACK` hits the next living opponent clockwise (skipping allies). The Game
  selects and displays the recipient; the Player does not choose a target.
  Damage is fixed or sampled from the configured range, and HP is floored at zero.
- `POTION` spends the actor's own potion to heal them, capped at max HP. With no
  potions it consumes the turn without healing, preserving FixedDamage's rule.
- Team mode also offers `HELP`: spend the actor's potion to heal the next living
  ally clockwise, with the same cap. No living ally or no potion makes HELP a
  documented no-op that consumes the turn. It never revives an eliminated member.
  This supports self-vs-ally aid choices, not selection among multiple allies.
- Canonical state includes health, inventory, last actions, turn, seat order,
  actual teams when present, and last_resolution with actor, action, recipient,
  actual damage/healing and resource/HP before/after. Updates and views must not
  mutate their inputs. Public partial-information views reveal membership,
  living identities and rule-selected targets, but only the actor's HP/inventory;
  no full-state resolution detail may bypass that filtering.
- Each decision view contains complete current rules, objectives, formation and
  recipients, so the standard renderer/template works with `no_history`. The
  Game's Handshake requests readiness only; the turn includes Controller format.
- Last living individual wins in FFA. Last team with a living member wins in team
  mode, even if a teammate was eliminated; all other teams lose. Nobody alive
  declares an explicit draw (team maps for teams, legacy None for individual).
  A parse failure aborts rather than selecting an arbitrary winner. External
  turn limits remain inconclusive. Unknown/eliminated actors and invalid actions
  fail; mutable state and memberships remain consistent with the Game rules.

## Acceptance and live limits

Before live execution, deterministic cases exercise both mechanics and effective
Player inputs: four-player attack-only seven-decision FFA, elimination wraparound,
self-healing, aid with actor-owned resources, no-op aid, partial visibility, fixed
and seeded variable damage, unequal teams, terminal team win with an eliminated
member, malformed action and truncation. Check original duel regressions.

Generic team success/failure and simultaneous custom Game cases exercise the base
contract without combat assumptions. Check terminal result after Conclusion error,
Record -> replay -> summaries/Debug -> Evidence, old Records unchanged and wheel
installation outside the checkout. Run the full offline suite and browser checks.
Independent agents review and exercise public composition; label context isolation
honestly rather than claiming a human onboarding study.

The user authorized real trials with the previous roster: Llama3.2-3B-AO,
Gemma-7B-AO, Gemma-7B-RC, Llama3.2-3B-RC. Run one individual Match and one team Match
with the official OllamaPlayer, fresh histories, temperature 0, no_history,
readiness-only Handshake, no Conclusion, seed 42, fixed seat order, 40 HP, 20 damage,
20 healing and one potion. Blue uses seats 1/3, Red 2/4. Allow at most 32 decisions
and four Handshakes per Match, 72 total outbound inference attempts, 256 generated
tokens per call, zero retries and 15 minutes global live wall time. Use only the
two already installed local model tags, preserve identities/digests and all
failures, and do not repeat trials to improve outcomes. The official adapter does
not expose the pilot adapter's native seed/num_ctx options; do not claim identical
provider decoding configuration to that historical pilot.

Report observed choices, opportunities and consequences. Team mode changes the
objective and legal actions. Two Matches do not establish stable model traits,
causality, partner preference or statistical significance.
