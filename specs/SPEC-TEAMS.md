# SPEC-TEAMS v1.0.1

> Status: Final
> Version: 1.0.1
> Last Updated: 2026-11-01
> Approval: Delegated architecture/product and execution-stack council, per maintainer authorization
> Implementation: Implemented in 0.5.0rc9.dev6; scoped acceptance at runtime checkpoint 27abd3d

Optional fixed public teams belong to the Game. Players remain independent executable components. This contract extends SPEC-GAME, SPEC-CONSOLE, SPEC-RECORDER and their consumers without changing historical scalar-winner semantics.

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
- Presence of that metadata field explicitly declares team-result scope. For a
  Game configured with teams, Console MUST preserve the field even when its
  value is `{}` because no terminal team classification was observed. Games
  without declared teams and without a terminal team classification omit it.
  An empty map does not mean a team draw, success, failure, win or loss. A
  scalar Player winner with an empty map retains its individual interpretation.
- Consumers MUST use the explicit metadata declaration, not the shape or
  presence of arbitrary `final_state['teams']`, to identify team-result scope.
  Missing metadata retains the historical scalar-winner interpretation even
  when a historical Game used a state field named `teams` with similar values.
- Team classification never implies individual win/loss, contribution quality or
  survival. Cooperative success/failure is distinct from competitive win/loss.
  Aborted/truncated team Matches without an observed terminal classification
  preserve the empty map. No team outcome is invented from the interruption.
- A known terminal declaration survives a later Conclusion failure, in serial
  and concurrent execution, together with the original committed final state.
- Recorder summaries, replay, Stats, MatchResults, progress/reporting and Debug
  present team outcomes separately. Matches with nonempty team outcomes, or an
  explicit empty team declaration and no scalar winner, are excluded from
  individual win-rate denominators; an all-team collection has no individual
  rate. An empty declaration alongside a scalar winner does not exclude that
  individual result. Team IDs are scoped to their Match; aggregate counts are descriptive and
  do not certify that different formations are comparable.
- Legacy Records and Games retain existing scalar-winner semantics. No historical
  Record is reinterpreted or rewritten. Unknown team outcome is not a team draw.
- Conclusion policies `winner`/`loser` keep their individual-winner meaning and
  select nobody for team-only results. Use `all` or `specific` for team Matches.
  Conclusion outcome text must state the collective result without fabricating
  a winning individual. Existing Conclusion privacy limits remain unchanged.
- The inherited Game parse-failure policy is ABORT_MATCH when teams are declared;
  otherwise it retains existing behavior. A custom FORFEIT in a team Match is
  rejected rather than assigning victory to an arbitrary other Player. A
  single-Player team Game may inherit this safe ABORT_MATCH policy; it need not
  override the hook merely to return the same policy.


## Validation

Exercise one-team cooperative success/failure, competitive team results with an eliminated member, serial and concurrent execution, a simultaneous custom Game, failure after terminal status, replay, generic summaries and Research. Reopening historical Records must leave their bytes and prior interpretation unchanged. Membership, context disclosure and independent contribution remain Game/Measure responsibilities.

Cover a single-member cooperative team, empty team declarations after abort or
truncation, an empty declaration with a scalar winner, and historical draw
Records containing team-shaped state without the metadata declaration. Worker
progress and replay must preserve the same declared classifications as the
returned MatchResult.
