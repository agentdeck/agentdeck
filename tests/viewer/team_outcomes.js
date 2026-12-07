/* Current v2 Debug: scoped collective results, membership, and historical parity. */
const assert = require('assert');
const Loader = require('../../src/agentdeck/debug_viewer/assets/js/record-loader');
const Renderer = require('../../src/agentdeck/debug_viewer/assets/renderers/fixed_damage/debug/renderer');

const teams = [
  { id: 'blue', name: 'Aurora', members: ['Llama-AO', 'Gemma-RC'] },
  { id: 'red', name: 'red', members: ['Gemma-AO', 'Llama-RC'] }
];

function record(teamOutcomes) {
  return {
    schema_version: '2.0', schema_type: 'match', match_id: 'teams', game: 'BattleGame',
    players: teams.flatMap(t => t.members), winner: null, seed: 42,
    final_state: { teams, health: { 'Llama-AO': 0, 'Gemma-RC': 20, 'Gemma-AO': 0, 'Llama-RC': 0 } },
    metadata: { match: { ...(teamOutcomes ? { team_outcomes: teamOutcomes } : {}) } },
    events: [{ type: 'gameplay', timestamp: 1, context: { phase_index: 0 }, data: {
      player: 'Gemma-RC', action: { value: 'ATTACK', metadata: {} },
      interaction: {}, state_before: {}, state_after: {}, turn_context: { turn_number: 1 }
    } }]
  };
}

function renderer() {
  const value = new Renderer();
  value._container = {};
  value._elements = Object.fromEntries([
    'victoryContainer', 'victoryTitle', 'winner', 'finalState', 'outcomeRow',
    'outcome', 'outcomeDetailRow', 'outcomeDetail'
  ].map(k => [k, { style: {}, textContent: '' }]));
  return value;
}

const raw = record({ blue: 'win', red: 'loss' });
const before = JSON.stringify(raw);
const loaded = Loader.load(raw);
assert.deepStrictEqual(loaded.teamOutcomes, { blue: 'win', red: 'loss' });
assert.strictEqual(loaded.winner, null);
assert.strictEqual(loaded.outcome, 'team_result');
assert.deepStrictEqual(loaded.finalState.teams, teams);
assert.strictEqual(JSON.stringify(raw), before, 'loading must leave canonical input unchanged');
loaded.teamOutcomes.blue = 'loss';
assert.strictEqual(raw.metadata.match.team_outcomes.blue, 'win', 'derived result cannot mutate the Record');

const label = Loader.teamOutcomeLabel(raw.metadata.match.team_outcomes, teams);
assert.strictEqual(label, 'Equipes · Aurora [blue]: vitória · red: derrota');
assert(!label.includes('Llama-AO'), 'team result must not claim an individual winner');
const display = renderer();
display.renderVictory(null, raw.final_state, { teamOutcomeLabel: label, teamOutcomes: raw.metadata.match.team_outcomes });
assert.strictEqual(display._elements.winner.textContent, label);
assert(!display._elements.winner.textContent.includes('Draw'));

for (const [classification, translated] of [['success', 'sucesso'], ['failure', 'fracasso'], ['draw', 'empate']]) {
  const single = [{ id: 'crew', name: 'crew', members: ['A', 'B'] }];
  const text = Loader.teamOutcomeLabel({ crew: classification }, single);
  assert.strictEqual(text, `Equipes · crew: ${translated}`);
  assert(!text.includes('vitória'), 'cooperative success is not relabeled competitive victory');
}

const unresolved = Loader.load(record({}));
assert.strictEqual(unresolved.outcome, 'unclassified');
assert.strictEqual(Loader.teamOutcomeLabel(unresolved.teamOutcomes, teams), 'Equipes · resultado não declarado');
display.renderVictory(null, unresolved.finalState, { teamOutcomes: {} });
assert.strictEqual(display._elements.winner.textContent, 'No team outcome declared');

// Explicit scope survives even without a recognizable Game-state shape.
const unknownWithoutFormation = record({});
delete unknownWithoutFormation.final_state.teams;
assert.strictEqual(Loader.load(unknownWithoutFormation).outcome, 'unclassified');
display.renderVictory(null, unknownWithoutFormation.final_state, { teamOutcomes: {} });
assert.strictEqual(display._elements.winner.textContent, 'No team outcome declared');

// An empty declaration does not erase a separately declared individual winner.
const individualWithScope = record({});
individualWithScope.winner = 'Gemma-RC';
const individual = Loader.load(individualWithScope);
assert.strictEqual(individual.outcome, 'victory');
assert.strictEqual(Loader.teamOutcomeLabel(individual.teamOutcomes, teams, individual.winner), null);
display.renderVictory(individual.winner, individual.finalState, { teamOutcomes: individual.teamOutcomes });
assert.strictEqual(display._elements.winner.textContent, 'Gemma-RC');

// A universal execution-limit marker is neutral for every mechanic and scope.
for (const declaration of [undefined, {}]) {
  const partial = record(declaration);
  partial.metadata.match.outcome = 'truncated';
  partial.metadata.match.truncated_by_max_turns = true;
  const truncated = Loader.load(partial);
  assert.strictEqual(truncated.outcome, 'truncated');
  display.renderVictory(null, truncated.finalState, truncated);
  assert.strictEqual(display._elements.victoryTitle.textContent, 'Match Truncated');
  assert.strictEqual(display._elements.winner.textContent, 'No winner declared (limit reached)');
}

const failedAfterResult = record({ blue: 'win', red: 'loss' });
failedAfterResult.metadata.match.outcome = 'execution_error';
const retained = Loader.load(failedAfterResult);
assert.strictEqual(retained.outcome, 'execution_error');
assert.strictEqual(Loader.teamOutcomeLabel(retained.teamOutcomes, retained.finalState.teams), label);

const historical = record();
const historicalBytes = JSON.stringify(historical);
assert.strictEqual(Loader.load(historical).teamOutcomes, undefined, 'absent metadata must stay absent');
assert.strictEqual(Loader.teamOutcomeLabel(Loader.load(historical).teamOutcomes, teams), null);
assert.strictEqual(Loader.load(historical).outcome, 'draw', 'team-shaped historical state cannot change result scope');
display.renderVictory(null, historical.final_state, Loader.load(historical));
assert.strictEqual(display._elements.winner.textContent, 'Draw');
assert.strictEqual(JSON.stringify(historical), historicalBytes);
historical.winner = 'Gemma-RC';
assert.strictEqual(Loader.load(historical).outcome, 'victory');
display.renderVictory(historical.winner, historical.final_state);
assert.strictEqual(display._elements.winner.textContent, 'Gemma-RC');
historical.winner = null;
assert.strictEqual(Loader.load(historical).outcome, 'draw');
display.renderVictory(null, historical.final_state);
assert.strictEqual(display._elements.winner.textContent, 'Draw');
delete historical.final_state.teams;
assert.strictEqual(Loader.load(historical).outcome, 'draw');
display.renderVictory(null, historical.final_state);
assert.strictEqual(display._elements.winner.textContent, 'Draw');

// Labels stay text: the surrounding views escape or use textContent.
const untrusted = '<img src=x onerror="bad()">';
const unsafeLabel = Loader.teamOutcomeLabel({ blue: 'win' }, [{ id: 'blue', name: untrusted }]);
display.renderVictory(null, raw.final_state, { teamOutcomeLabel: unsafeLabel });
assert.strictEqual(display._elements.winner.textContent, `Equipes · ${untrusted} [blue]: vitória`);
assert.strictEqual(display._elements.winner.innerHTML, undefined);
console.log('Team outcome viewer contracts passed.');
