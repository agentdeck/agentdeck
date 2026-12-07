"""Game-owned team results remain scoped through execution and inspection."""

import copy
import json
import re
from types import SimpleNamespace

import pytest

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    GameStatus,
    MatchResult,
    MatchResults,
    MockPlayer,
    Recorder,
    ReplayEngine,
    StatsTracker,
    Team,
    build_record_corpus,
    derive_evidence,
    execute_prepared_study,
    load_measure,
    prepare_measure,
    prepare_study,
    select_study,
)
from agentdeck.core.mechanics.turn_based import TurnBasedGame
from agentdeck.core.types import ParseFailurePolicy
from agentdeck.core.types import MatchAbortedError
from agentdeck.debug_viewer import export_debug
from agentdeck.monitors import ProgressMonitor
from agentdeck.spectators import MatchReporter, ProgressDisplay
from agentdeck.spectators.match_surface import InMemorySink, MatchSurfaceProjector
from agentdeck.utils.outcome import has_team_result_scope, outcome_label


class TeamTask(TurnBasedGame):
    """A cooperative task with no opponent or combat-specific convention."""

    instructions = "Choose WORK. The task ends after one decision."
    allowed_actions = ["WORK"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def __init__(self, outcome="success"):
        super().__init__(teams=(Team("crew", ("A", "B")),))
        self.outcome = outcome

    def setup(self, players, seed):
        return {"teams": self.setup_teams(players), "done": False}

    def get_view(self, game_state, player):
        return copy.deepcopy(game_state)

    def update(self, game_state, player, action, *, rng):
        return {**copy.deepcopy(game_state), "done": True}

    def status(self, game_state):
        return GameStatus(
            is_over=game_state["done"],
            team_outcomes={"crew": self.outcome} if game_state["done"] else {},
        )


def config(root, concurrency=1, **kwargs):
    return AgentDeckConfig(
        run_dir=str(root),
        seed=17,
        concurrency=concurrency,
        first_player_policy="fixed",
        log_level=None,
        log_file_levels=[],
        monitors=[],
        conclusion=ConclusionPolicy(enabled=False),
        **kwargs,
    )


def players(cls=MockPlayer, action="WORK"):
    return [cls(name, actions=[action]) for name in ("A", "B")]


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("outcome", ["success", "failure", "draw"])
def test_cooperative_result_survives_record_replay_and_summaries(tmp_path, concurrency, outcome):
    stats = StatsTracker()
    with AgentDeck(
        game=TeamTask(outcome), session=config(tmp_path, concurrency), spectators=[stats]
    ) as deck:
        results = deck.play(players(), matches=2)
    assert results.win_rates == {}
    assert f"Team crew: {outcome}: 2" in results.summary
    assert all(result.winner is None for result in results.matches)
    assert stats.draws == 0 and stats.team_matches == 2
    assert stats.get_stats()["teams"] == {"crew": {outcome: 2}}
    assert all(stats.get_win_rate(name) is None for name in ("A", "B"))
    assert not any(stats.wins.values()) and not any(stats.losses.values())

    paths = sorted(tmp_path.rglob("match_*.json"))
    assert len(paths) == 2
    for path in paths:
        original = path.read_bytes()
        record = json.loads(original)
        assert record["metadata"]["match"]["team_outcomes"] == {"crew": outcome}
        replay_stats, sink = StatsTracker(), InMemorySink()
        ReplayEngine(Recorder.load_match(path)).replay(
            [replay_stats, MatchSurfaceProjector(sink=sink)], speed=0
        )
        assert sink.document["match"]["metadata"]["team_outcomes"] == {"crew": outcome}
        assert replay_stats.draws == 0
        assert replay_stats.get_stats()["teams"] == {"crew": {outcome: 1}}
        assert path.read_bytes() == original

    batch = json.loads(next(tmp_path.rglob("batch_*.json")).read_text())
    assert all(row["team_outcomes"] == {"crew": outcome} for row in batch["match_refs"])
    assert batch["metadata"]["statistics"]["teams"] == {"crew": {outcome: 2}}
    assert all(
        row["win_rate"] is None and row["individual_matches"] == 0
        for row in batch["metadata"]["statistics"]["players"].values()
    )


@pytest.mark.parametrize("concurrency", [1, 2])
def test_conclusion_error_preserves_terminal_team_result(tmp_path, concurrency):
    class BrokenConclusion(MockPlayer):
        def conclude(self, result, *, match_context):
            result.metadata["team_outcomes"]["crew"] = "failure"
            result.final_state["teams"][0]["id"] = "changed"
            result.final_state["done"] = False
            raise LookupError("reflection failed after collective success")

    cfg = config(tmp_path, concurrency)
    cfg.conclusion = ConclusionPolicy(enabled=True)
    with AgentDeck(game=TeamTask(), session=cfg) as deck:
        with pytest.raises(LookupError, match="reflection failed after collective success"):
            deck.play(players(BrokenConclusion), matches=2)
    records = [json.loads(path.read_text()) for path in tmp_path.rglob("match_*.json")]
    assert records
    for record in records:
        assert record["winner"] is None
        assert record["metadata"]["match"]["team_outcomes"] == {"crew": "success"}
        assert record["metadata"]["match"]["outcome"] == "execution_error"
        assert record["metadata"]["match"]["terminal_game_state_observed"] is True
        assert record["final_state"]["done"] is True
        assert record["final_state"]["teams"][0]["id"] == "crew"
        assert outcome_label(None, record["metadata"]["match"]) == "Team crew: success"


@pytest.mark.parametrize("mode", ["winner", "loser", "all", "specific"])
def test_conclusion_scope_does_not_infer_individual_winners(tmp_path, mode):
    cfg = config(tmp_path)
    cfg.conclusion = ConclusionPolicy(
        enabled=True, mode=mode, player="A" if mode == "specific" else None
    )
    with AgentDeck(game=TeamTask("win"), session=cfg) as deck:
        result = deck.play(players()).single
    conclusions = [event for event in result.events if event.type == "player_conclusion"]
    expected = {"winner": [], "loser": [], "all": ["A", "B"], "specific": ["A"]}[mode]
    assert [event.data["player"] for event in conclusions] == expected
    assert all(event.data["outcome"] == "Team crew: win" for event in conclusions)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_team_forfeit_cannot_award_an_arbitrary_player(tmp_path, concurrency):
    class UnsupportedForfeit(TeamTask):
        def on_action_parse_failure(self, *args):
            return ParseFailurePolicy.FORFEIT

    with AgentDeck(game=UnsupportedForfeit(), session=config(tmp_path, concurrency)) as deck:
        with pytest.raises(ValueError, match="FORFEIT cannot declare an individual winner"):
            deck.play(players(action="INVALID"), matches=2)
    records = [json.loads(path.read_text()) for path in tmp_path.rglob("match_*.json")]
    assert records
    for record in records:
        assert record["winner"] is None
        assert record["metadata"]["match"]["team_outcomes"] == {}
        assert record["final_state"]["done"] is False


@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"is_over": False, "team_outcomes": {"crew": "win"}}, "terminal"),
        ({"is_over": True, "winner": "A", "team_outcomes": {"crew": "win"}}, "coexist"),
        ({"is_over": True, "team_outcomes": {"crew": "maybe"}}, "Invalid outcome"),
        ({"is_over": True, "team_outcomes": {"": "win"}}, "nonempty"),
        ({"is_over": True, "team_outcomes": None}, "mapping"),
    ],
)
def test_ambiguous_team_declarations_fail(kwargs, match):
    with pytest.raises(ValueError, match=match):
        GameStatus(**kwargs)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_unknown_team_result_fails_in_execution(tmp_path, concurrency):
    class UnknownTeam(TeamTask):
        def status(self, state):
            return GameStatus(
                is_over=state["done"], team_outcomes={"unknown": "win"} if state["done"] else {}
            )

    with AgentDeck(game=UnknownTeam(), session=config(tmp_path, concurrency)) as deck:
        with pytest.raises(ValueError, match="undeclared team IDs.*unknown"):
            deck.play(players(), matches=2)


def test_derived_accessor_and_mixed_individual_denominator():
    team = MatchResult(None, {}, [], 1, {"players": ["A", "B"], "team_outcomes": {"crew": "win"}})
    view = team.team_outcomes
    view["crew"] = "loss"
    assert team.metadata["team_outcomes"] == {"crew": "win"}
    individual = MatchResult("A", {}, [], 1, {"players": ["A", "B"]})
    results = MatchResults([team, individual])
    assert results.win_rates == {"A": 1.0, "B": 0.0}
    assert "A: 1/1 (100.0%)" in results.summary
    assert "Team crew: win: 1" in results.summary


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("finish", ["abort", "truncate"])
def test_unknown_team_result_is_not_an_individual_loss_or_team_draw(tmp_path, concurrency, finish):
    class NeverFinishes(TeamTask):
        def status(self, state):
            return GameStatus(is_over=False)

    stats = StatsTracker()
    game = TeamTask() if finish == "abort" else NeverFinishes()
    with AgentDeck(
        game=game, session=config(tmp_path, concurrency, max_turns=1), spectators=[stats]
    ) as deck:
        if finish == "abort":
            with pytest.raises(MatchAbortedError):
                deck.play(players(action="INVALID"), matches=2)
        else:
            results = deck.play(players(), matches=2)
            assert results.win_rates == {}
            assert "0.0%" not in results.summary
    paths = list(tmp_path.rglob("match_*.json"))
    assert paths
    for path in paths:
        original = path.read_bytes()
        record = json.loads(original)
        assert record["winner"] is None
        assert record["metadata"]["match"]["team_outcomes"] == {}
        assert record["final_state"]["teams"][0]["id"] == "crew"
        result = MatchResult(
            None, record["final_state"], [], record["seed"], record["metadata"]["match"]
        )
        assert MatchResults([result]).win_rates == {}
        replay_stats, sink = StatsTracker(), InMemorySink()
        ReplayEngine(Recorder.load_match(path)).replay(
            [replay_stats, MatchSurfaceProjector(sink=sink)], speed=0
        )
        assert sink.document["match"]["metadata"]["team_outcomes"] == {}
        assert replay_stats.draws == 0 and replay_stats.team_matches == 1
        assert replay_stats.get_stats()["teams"] == {}
        assert all(replay_stats.get_win_rate(name) is None for name in ("A", "B"))
        assert path.read_bytes() == original
    if finish == "truncate":
        batch = json.loads(next(tmp_path.rglob("batch_*.json")).read_text())
        assert all(row["team_outcomes"] == {} for row in batch["match_refs"])
    assert stats.draws == 0
    assert stats.team_outcome_counts == {}
    assert all(stats.get_win_rate(name) is None for name in ("A", "B"))
    assert not any(stats.wins.values()) and not any(stats.losses.values())


def test_scalar_winner_keeps_individual_scope_despite_team_formation():
    state = {"teams": [{"id": "crew", "name": "Crew", "members": ["A", "B"]}]}
    result = MatchResult("A", state, [], 1, {"players": ["A", "B"]})
    assert MatchResults([result]).win_rates == {"A": 1.0, "B": 0.0}
    stats = StatsTracker()
    stats.current_players = ["A", "B"]
    stats.on_match_end(result)
    assert stats.wins["A"] == 1 and stats.losses["B"] == 1


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("action", ["WORK", "INVALID"])
def test_one_member_team_uses_inherited_abort_policy(tmp_path, concurrency, action):
    class SoloTask(TeamTask):
        def __init__(self):
            TurnBasedGame.__init__(self, teams=(Team("crew", ("A",)),))
            self.outcome = "success"

    game = SoloTask()
    assert game.on_action_parse_failure("A", None, None) == ParseFailurePolicy.ABORT_MATCH
    with AgentDeck(game=game, session=config(tmp_path, concurrency)) as deck:
        if action == "INVALID":
            with pytest.raises(MatchAbortedError):
                deck.play([MockPlayer("A", actions=[action])], matches=2)
        else:
            results = deck.play([MockPlayer("A", actions=[action])], matches=2)
            assert all(result.team_outcomes == {"crew": "success"} for result in results.matches)
    records = [json.loads(path.read_text()) for path in tmp_path.rglob("match_*.json")]
    assert records
    for record in records:
        assert record["winner"] is None
        expected = {} if action == "INVALID" else {"crew": "success"}
        assert record["metadata"]["match"]["team_outcomes"] == expected
        if action == "INVALID":
            assert record["metadata"]["match"]["outcome"] == "aborted"


def test_historical_team_shaped_state_does_not_change_draw_interpretation(tmp_path):
    path = tmp_path / "historical.json"
    payload = {
        "schema_version": "2.0",
        "winner": None,
        "seed": 7,
        "events": [],
        "final_state": {"teams": [{"id": "crew", "name": "Crew", "members": ["A", "B"]}]},
        "metadata": {"players": ["A", "B"], "match": {"players": ["A", "B"]}},
    }
    path.write_text(json.dumps(payload))
    original = path.read_bytes()
    result = MatchResult(None, payload["final_state"], [], 7, payload["metadata"]["match"])
    assert not has_team_result_scope(result)
    assert outcome_label(result.winner, result.metadata) == "Draw"
    assert MatchResults([result]).win_rates == {"A": 0.0, "B": 0.0}
    stats = StatsTracker()
    ReplayEngine(json.loads(path.read_bytes())).replay([stats], speed=0)
    assert stats.draws == 1 and stats.team_matches == 0
    assert all(stats.get_win_rate(name) == 0.0 for name in ("A", "B"))
    assert path.read_bytes() == original


@pytest.mark.parametrize("outcome", [None, "completed", "truncated", "aborted"])
def test_empty_team_marker_is_unknown_even_without_execution_outcome(outcome):
    metadata = {"players": ["A", "B"], "team_outcomes": {}}
    if outcome:
        metadata["outcome"] = outcome
    result = MatchResult(None, {}, [], 1, metadata)
    assert has_team_result_scope(result)
    assert outcome_label(None, metadata) != "Draw"
    assert MatchResults([result]).win_rates == {}
    messages = []
    for spectator in (MatchReporter, ProgressDisplay):
        spectator(logger=SimpleNamespace(info=messages.append)).on_match_end(result)
    assert "Team outcomes:" in "\n".join(messages)
    assert "Draw" not in "\n".join(messages)
    if outcome in {"truncated", "aborted"}:
        assert outcome in "\n".join(messages)
    individual = MatchResult("A", {}, [], 1, metadata)
    assert not has_team_result_scope(individual)
    assert outcome_label("A", metadata) == "A"
    assert MatchResults([individual]).win_rates == {"A": 1.0, "B": 0.0}


@pytest.mark.parametrize("terminal", [False, True])
def test_worker_progress_carries_known_and_unknown_team_result(tmp_path, capsys, terminal):
    class ProgressTask(TeamTask):
        def status(self, state):
            return super().status(state) if terminal else GameStatus(is_over=False)

    class CaptureProgress(ProgressMonitor):
        def __init__(self):
            super().__init__(mode="verbose")
            self.completions = []

        def on_console_worker_complete(self, event):
            self.completions.append(copy.deepcopy(event.data))
            super().on_console_worker_complete(event)
            event.data["team_outcomes"]["crew"] = "failure"

    monitor = CaptureProgress()
    cfg = config(tmp_path, concurrency=2, max_turns=1)
    cfg.monitors = [monitor]
    with AgentDeck(game=ProgressTask(), session=cfg) as deck:
        results = deck.play(players(), matches=2)
    expected = {"crew": "success"} if terminal else {}
    assert len(monitor.completions) == 2
    assert all(data["team_outcomes"] == expected for data in monitor.completions)
    output = capsys.readouterr().out
    assert "Team outcomes:" in output and "Draw" not in output
    assert ("Team crew: success" if terminal else "limit reached") in output
    assert all(result.team_outcomes == expected for result in results.matches)


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("finish", ["truncated", "win", "draw"])
def test_sequential_limit_does_not_invent_draw_or_erase_terminal_result(
    tmp_path, concurrency, finish
):
    class IndividualTask(TeamTask):
        def __init__(self):
            TurnBasedGame.__init__(self)

        def setup(self, players, seed):
            return {"done": False}

        def status(self, state):
            terminal = state["done"] and finish != "truncated"
            return GameStatus(
                is_over=terminal, winner="A" if terminal and finish == "win" else None
            )

    stats = StatsTracker()
    with AgentDeck(
        game=IndividualTask(),
        session=config(tmp_path, concurrency, max_turns=1),
        spectators=[stats],
    ) as deck:
        results = deck.play(players(), matches=2)
    assert stats.draws == (2 if finish == "draw" else 0)
    for result in results.matches:
        assert "team_outcomes" not in result.metadata
        assert result.metadata["truncated_by_max_turns"] is (finish == "truncated")
        if finish == "truncated":
            assert result.metadata["outcome"] == "truncated"
            assert (
                outcome_label(result.winner, result.metadata)
                == "No winner declared (limit reached)"
            )
        else:
            assert outcome_label(result.winner, result.metadata) == (
                "A" if finish == "win" else "Draw"
            )
    for path in tmp_path.rglob("match_*.json"):
        replay_stats = StatsTracker()
        ReplayEngine(Recorder.load_match(path)).replay([replay_stats], speed=0)
        assert replay_stats.draws == (1 if finish == "draw" else 0)
        assert replay_stats.wins["A"] == (1 if finish == "win" else 0)


STUDY_ASSEMBLY = """
from agentdeck import (AgentDeckConfig, Assembly, AssemblyRun, ConclusionPolicy,
    GameStatus, MockPlayer, PlayerFactory, SimultaneousGame, Team)

class JointTask(SimultaneousGame):
    instructions = "Each member chooses WORK privately. Together this completes the task."
    allowed_actions = ["WORK"]
    default_handshake_template = "{game_instructions}\\n{handshake_controller_format}"
    def __init__(self):
        super().__init__(teams=(Team("crew", ("A", "B")),))
    def setup(self, players, seed):
        return {"teams": self.setup_teams(players), "done": False}
    def get_view(self, state, player):
        return state
    def resolve_actions(self, state, actions, *, rng):
        assert set(actions) == {"A", "B"}
        return {**state, "done": True}
    def status(self, state):
        return GameStatus(is_over=state["done"],
            team_outcomes={"crew": "success"} if state["done"] else {})

def create_assembly():
    return Assembly(runs=(AssemblyRun(name="joint", game=JointTask(), seed=9, matches=1,
        players=tuple(PlayerFactory(MockPlayer, {"name": name, "actions": ["WORK"]})
                      for name in ("A", "B")),
        session=AgentDeckConfig(first_player_policy="fixed", monitors=[], log_level=None,
            log_file_levels=[], conclusion=ConclusionPolicy(enabled=False))),))
"""


def test_simultaneous_team_result_supports_research_and_debug(tmp_path):
    study_dir = tmp_path / "study"
    study_dir.mkdir()
    (study_dir / "assembly.py").write_text(STUDY_ASSEMBLY)
    manifest = study_dir / "study.yaml"
    manifest.write_text("""schema_version: 1
study:
  id: team-task
  title: Team result preservation
  question: Can collective success remain inspectable?
  intent: exploratory
phases: [{id: offline, kind: preflight}]
execution_groups: [{id: main, phase: offline, entrypoint: assembly.py}]
cells: [{id: joint, execution_group: main, assembly_run: joint}]
""")
    (study_dir / "measures.py").write_text("""
def outcome(measure_input):
    record = measure_input.records[0]
    value = record.payload["metadata"]["match"]["team_outcomes"]["crew"]
    return [{"metric": "team-outcome", "dimensions": {"team": "crew"},
        "status": "available", "value": value, "unit": "classification",
        "support": {"count": 1, "unit": "records"},
        "sources": [{"record_sha256": record.record_sha256,
                     "pointer": "/metadata/match/team_outcomes/crew"}]}]
""")
    (study_dir / "measures.yaml").write_text("""schema_version: 1
measures:
  - id: team-outcome
    implementation: {entrypoint: 'measures.py:outcome', artifacts: []}
""")
    prepared = prepare_study(manifest)
    execution = execute_prepared_study(
        manifest, prepared, select_study(prepared, all_groups=True), output_root=tmp_path / "runs"
    )
    assert execution.complete
    record_path = execution.records[0].path
    original = record_path.read_bytes()
    record = json.loads(original)
    assert len([event for event in record["events"] if event["type"] == "gameplay"]) == 2
    assert len([event for event in record["events"] if event["type"] == "phase_resolved"]) == 1
    corpus = build_record_corpus(prepared, cell_ids=["joint"], study_executions=[execution])
    evidence = derive_evidence(
        prepared, prepare_measure(load_measure(study_dir, "team-outcome")), corpus
    )
    assert evidence.results[0].value == "success"
    html_path = tmp_path / "team-debug.html"
    export_debug([record_path], html_path)
    html = html_path.read_text(encoding="utf-8")
    embedded = re.search(
        r'<script id="debug-surfaces" type="application/json">(.*?)</script>', html, re.S
    )
    surfaces = json.loads(embedded[1])
    surface = next(iter(surfaces.values()))["surface"]
    assert surface["match"]["metadata"]["team_outcomes"] == {"crew": "success"}
    assert record_path.read_bytes() == original
