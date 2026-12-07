"""Approved pricing uncertainty across receipts, recovery, CLI and Research."""

import json
from types import SimpleNamespace

import pytest

from agentdeck import FilesystemProviderCallJournal, inspect_provider_call_custody
from agentdeck.players.llm_player import LLMPlayer
from agentdeck.core.usage import UsageAccumulator, token_counts
from agentdeck.research.measure import MeasureInput, _builtin_total_cost
from test_provider_call_journal import _intent, _provider_call, _request, _usage


def _write_record(root, match, *, events=(), calls=0, tokens=0):
    records = root / "records"
    records.mkdir(exist_ok=True)
    path = records / "match_1.json"
    path.write_text(
        json.dumps(
            {
                "match_id": "match-1",
                "events": list(events),
                "metadata": {"match": match},
                "api_usage_summary": {"total_calls": calls, "total_tokens": tokens},
            }
        )
    )
    return path


@pytest.mark.parametrize("unknown_in_record", [False, True])
def test_reopened_custody_deduplicates_known_subtotal_of_uncertain_player(
    tmp_path, unknown_in_record
):
    journal = FilesystemProviderCallJournal(tmp_path / "provider_calls")
    calls = [("first", 0.002), ("unknown", None), ("last", 0.003)]
    for call_id, cost in calls:
        journal.begin_attempt(call_id=call_id, attempt_index=1, intent=_intent())
        journal.mark_dispatch_started(call_id=call_id, attempt_index=1, sdk_request=_request())
        journal.commit_response(
            call_id=call_id,
            attempt_index=1,
            provider_call=_provider_call(call_id),
            usage_info={
                **_usage(),
                "call_id": call_id,
                "cost": cost,
                # Cumulative fields are never a per-call charge.
                "total_cost": None,
                "known_total_cost": 42.0,
            },
        )
    event_ids = ["first", "unknown"] if unknown_in_record else ["first"]
    path = _write_record(
        tmp_path,
        {
            "cost": None,
            "known_cost_usd": 0.005,
            "player_costs": {"Claude": None},
            "player_known_costs": {"Claude": 0.005},
        },
        events=[{"data": {"provider_call": _provider_call(call_id)}} for call_id in event_ids],
        calls=len(event_ids),
        tokens=12 * len(event_ids),
    )
    original = path.read_bytes()
    first = inspect_provider_call_custody(tmp_path)
    second = inspect_provider_call_custody(tmp_path)
    assert second == first
    assert path.read_bytes() == original
    assert {key: value for key, value in first["usage"].items() if key != "coverage"} == {
        "cost_usd": None,
        "known_cost_usd": pytest.approx(0.005),
        "calls": 3,
        "tokens": 36,
        "by_player": {"Claude": pytest.approx(0.005)},
    }
    assert first["usage"]["coverage"]["cost"]["complete"] is False
    extra = first["known_unincorporated_usage"]
    assert extra["calls"] == 3 - len(event_ids)
    assert extra.get("known_cost_usd", extra["cost_usd"]) == pytest.approx(0.0)


@pytest.mark.parametrize(
    "match,total,known,players",
    [
        ({}, None, 0.0, {}),
        ({"cost": 0.0, "player_costs": {"Claude": 0.0}}, 0.0, 0.0, {"Claude": 0.0}),
        (
            {"cost": None, "known_cost_usd": 0.003, "player_costs": {"Claude": 0.003}},
            None,
            0.003,
            {"Claude": 0.003},
        ),
        (
            {"cost": None, "known_cost_usd": 0.003, "player_known_costs": {"Claude": 0.003}},
            None,
            0.003,
            {"Claude": 0.003},
        ),
    ],
)
def test_recovery_distinguishes_historical_absence_known_zero_and_known_subtotal(
    tmp_path, match, total, known, players
):
    path = _write_record(tmp_path, match)
    original = path.read_bytes()
    usage = inspect_provider_call_custody(tmp_path)["usage"]
    assert usage["cost_usd"] == total
    assert usage.get("known_cost_usd", usage["cost_usd"]) == known
    assert usage["by_player"] == players
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "match,covered,status,value",
    [
        ({}, False, "unavailable", None),
        ({"cost": None, "known_cost_usd": 0.003}, False, "unavailable", None),
        ({"cost": 0.003, "cost_status": "unavailable"}, True, "unavailable", None),
        ({"cost": 0.0}, False, "unavailable", None),
        ({"cost": 0.003}, False, "unavailable", None),
        ({"cost": 0.0}, True, "available", 0.0),
        ({"cost": 0.003}, True, "available", 0.003),
    ],
)
def test_total_cost_measure_never_uses_partial_or_missing_cost_as_available(
    match, covered, status, value
):
    record = SimpleNamespace(cell_id="cell", payload={"metadata": {"match": match}})
    if covered:
        accounting = UsageAccumulator()
        accounting.observe(
            {
                "provider_call": {
                    "call_id": "known-call",
                    "player": "A",
                    "attempts": [{"sdk_request": {}, "outcome": "completed"}],
                },
                "usage_info": {
                    "token_counts": token_counts(1, 1),
                    "cost_estimate": {
                        "status": "known",
                        "known_subtotal_usd": match["cost"],
                        "total_usd": match["cost"],
                    },
                },
            }
        )
        record.payload["api_usage_summary"] = {"coverage": accounting.summary()}
    result = _builtin_total_cost(MeasureInput("a" * 64, (record,), {}))[0]
    assert result["status"] == status
    if status == "available":
        assert result["value"] == value
    else:
        assert "value" not in result
        assert result["diagnostic"]["code"] == "measure.input-missing"


class _MixedCostPlayer(LLMPlayer):
    """Real Player accounting and custody with an entirely offline response source."""

    PROVIDER = "fixture"
    default_model = "fixture"
    api_key_env_var = "UNUSED_FIXTURE_API_KEY"

    def _initialize_client(self):
        self.client = None
        self.turn_calls = 0

    def _make_api_call(self, messages):
        self._capture_sdk_request("fixture.responses.create", {"messages": messages})
        if self._active_phase == "handshake":
            response, cost = "OK", 0.001
        else:
            self.turn_calls += 1
            response = "ACTION: OBSERVE"
            cost = None if self.turn_calls == 1 else 0.003
        return response, {
            "cost": cost,
            "tokens_used": 12,
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "model": self.model,
        }


@pytest.mark.parametrize("later_known_group", [False, True])
def test_cli_study_roundtrip_and_evidence_keep_total_unknown_with_later_known_calls(
    tmp_path, monkeypatch, capsys, later_known_group
):
    from agentdeck import (
        ActionOnlyController,
        build_record_corpus,
        derive_evidence,
        load_study_execution,
        prepare_measure,
        prepare_study,
    )
    from agentdeck.cli import main
    from agentdeck.research.measure import MeasureDeclaration
    from test_study import ASSEMBLY_SOURCE, study_payload, write_study

    source = ASSEMBLY_SOURCE.replace(
        "    Assembly,", "    AgentDeckConfig,\n    Assembly,"
    ).replace(
        "                seed=11,",
        '                seed=11,\n                session=AgentDeckConfig(provider_call_custody="durable", log_level=None, log_file_levels=[]),',
    )
    payload = study_payload()
    if later_known_group:
        payload["execution_groups"].append(
            {"id": "later", "phase": "p1", "entrypoint": "assembly.py"}
        )
        payload["cells"].extend(
            {**cell, "id": f"{cell['id']}-later", "execution_group": "later"}
            for cell in list(payload["cells"])
        )
    manifest = write_study(tmp_path / "study", assembly=source, payload=payload)
    prepared = prepare_study(manifest)
    created = 0

    def create(factory):
        nonlocal created
        created += 1
        player = _MixedCostPlayer(
            name=factory.kwargs["name"],
            controller=ActionOnlyController(),
            api_key="offline-fixture",
            max_retries=0,
            conclusion_template=None,
        )
        if created > 2:
            player.turn_calls = 1  # Every later group response has a known price.
        return player

    monkeypatch.setattr("agentdeck.core.assembly.PlayerFactory.create", create)
    assert (
        main(
            [
                "study",
                "run",
                str(manifest),
                "--all",
                "--approve",
                prepared.plan_sha256,
                "--output-root",
                str(tmp_path / "runs"),
                "--json",
            ]
        )
        == 0
    )
    document = json.loads(capsys.readouterr().out)
    receipt = document["data"]["execution"]
    assert receipt["complete"]
    for usage, known, calls in (
        (receipt["usage"], 0.026 if later_known_group else 0.01, 16 if later_known_group else 8),
        (receipt["groups"][0]["usage"], 0.01, 8),
    ):
        assert usage["cost_usd"] is None
        assert usage["known_cost_usd"] == pytest.approx(known)
        assert usage["by_player"] == {"candidate": pytest.approx(known)}
        assert usage["calls"] == calls
        assert usage["tokens"] == calls * 12
    if later_known_group:
        assert receipt["groups"][1]["usage"]["cost_usd"] == pytest.approx(0.016)
    receipt_path = next((tmp_path / "runs").rglob("execution.json"))
    execution = load_study_execution(receipt_path)
    assert execution.as_dict() == receipt
    assert load_study_execution(receipt_path).as_dict() == receipt
    original_records = {record.path: record.path.read_bytes() for record in execution.records}
    recovered = inspect_provider_call_custody(execution.execution_root)
    recovered_usage = recovered["usage"]
    assert recovered_usage["cost_usd"] is None
    assert recovered_usage["known_cost_usd"] == pytest.approx(receipt["usage"]["known_cost_usd"])
    assert recovered_usage["by_player"] == pytest.approx(receipt["usage"]["by_player"])
    assert recovered_usage["calls"] == receipt["usage"]["calls"]
    assert recovered_usage["tokens"] == receipt["usage"]["tokens"]
    assert recovered["known_unincorporated_usage"]["calls"] == 0
    corpus = build_record_corpus(
        prepared, cell_ids=[cell["id"] for cell in payload["cells"]], study_executions=[execution]
    )
    measure = prepare_measure(
        MeasureDeclaration(
            "total-cost", "builtin", "total-cost", {}, (), (), manifest, manifest.parent
        )
    )
    evidence = derive_evidence(prepared, measure, corpus)
    assert len(evidence.results) == 1
    assert evidence.results[0].status == "unavailable"
    assert "value" not in evidence.results[0].as_dict()
    assert {path: path.read_bytes() for path in original_records} == original_records


def test_partial_historical_record_and_journal_only_response_preserve_known_tokens(tmp_path):
    """AS17 counts each observed token once, including a side with the other unreported."""
    recorded = {
        "provider_call": _provider_call("recorded"),
        "usage_info": {"call_id": "recorded", "prompt_tokens": 7},
    }
    path = _write_record(
        tmp_path,
        {"cost": None},
        calls=2,
        tokens=None,
        events=[
            {"type": "player_handshake_complete", "data": recorded},
            {"type": "player_handshake_abort", "data": recorded},  # Same call.
            {"type": "gameplay", "data": {"interaction": {"usage_info": {"tokens": 4}}}},
        ],
    )
    source = path.read_bytes()
    journal = FilesystemProviderCallJournal(tmp_path / "provider_calls")
    for call_id, counters in (
        ("recorded", {"prompt_tokens": 7}),
        ("extra", {"completion_tokens": 3}),
    ):
        journal.begin_attempt(call_id=call_id, attempt_index=1, intent=_intent())
        journal.mark_dispatch_started(call_id=call_id, attempt_index=1, sdk_request=_request())
        journal.commit_response(
            call_id=call_id,
            attempt_index=1,
            provider_call=_provider_call(call_id),
            usage_info={"call_id": call_id, **counters, "cost": None},
        )
    result = inspect_provider_call_custody(tmp_path)
    assert result["known_unincorporated_usage"]["tokens"] == 3
    assert (result["usage"]["calls"], result["usage"]["tokens"]) == (3, 14)
    assert path.read_bytes() == source


@pytest.mark.parametrize(
    "in_record,credited,extra_cost",
    [(0, None, 0.009), (1, 0.006, 0.003), (1, 0.007, 0.002), (2, 0.009, 0)],
)
def test_recovery_deduplicates_partial_category_costs(tmp_path, in_record, credited, extra_cost):
    from agentdeck.utils.usage import provider_accounting

    journal = FilesystemProviderCallJournal(tmp_path / "provider_calls")
    intent = {**_intent("local"), "provider": "openai", "model": "gpt-4o-mini"}
    request = {**_request(), "sdk": "openai", "arguments": {"model": "gpt-4o-mini"}}
    events = []
    token_counts = [10000, 5000]
    for index, count in enumerate(token_counts):
        call_id = f"partial-{index}"
        result = provider_accounting("openai", "gpt-4o-mini", {"output_tokens": count})
        assert result["cost"] is None
        assert result["cost_breakdown"]["known_subtotal"] == pytest.approx(count * 0.60 / 1_000_000)
        call = {**_provider_call(call_id), "sdk_request": request, "player": "local"}
        usage = {
            "call_id": call_id,
            "cost": None,
            "completion_tokens": count,
            "cost_breakdown": result["cost_breakdown"],
            "known_total_cost": 99.0,
        }
        journal.begin_attempt(call_id=call_id, attempt_index=1, intent=intent)
        journal.mark_dispatch_started(call_id=call_id, attempt_index=1, sdk_request=request)
        journal.commit_response(
            call_id=call_id, attempt_index=1, provider_call=call, usage_info=usage
        )
        if index < in_record:
            events.append(
                {"type": "player_conclusion", "data": {"provider_call": call, "usage_info": usage}}
            )
    journal.begin_attempt(call_id="unconfirmed", attempt_index=1, intent=intent)
    journal.mark_dispatch_started(call_id="unconfirmed", attempt_index=1, sdk_request=request)
    if credited is not None:
        _write_record(
            tmp_path,
            {
                "cost": None,
                "player_costs": {"local": None},
                "known_cost_usd": credited,
                "player_known_costs": {"local": credited},
            },
            events=events,
            calls=in_record,
            tokens=sum(token_counts[:in_record]),
        )
    recovery = inspect_provider_call_custody(tmp_path)
    assert (recovery["attempts"], recovery["response_committed"], recovery["outcome_unknown"]) == (
        3,
        2,
        1,
    )
    extra = recovery["known_unincorporated_usage"]
    assert extra["calls"] == 2 - in_record
    assert extra.get("known_cost_usd", extra["cost_usd"]) == pytest.approx(extra_cost)
    assert {key: value for key, value in recovery["usage"].items() if key != "coverage"} == {
        "calls": 2,
        "tokens": 15000,
        "cost_usd": None,
        "known_cost_usd": pytest.approx(0.009),
        "by_player": {"local": pytest.approx(0.009)},
    }
    assert recovery["usage"]["coverage"]["cost"]["complete"] is False
    assert recovery["usage"]["coverage"]["attempts"]["outcome_unknown"] == 1


def test_interrupted_assembly_receipt_keeps_partially_priced_committed_response(
    tmp_path, monkeypatch
):
    from agentdeck import (
        AssemblyExecutionError,
        PlayerFactory,
        execute_prepared_assembly,
        prepare_assembly,
    )
    from agentdeck.utils.usage import provider_accounting
    from test_assembly import ASSEMBLY_SOURCE, HandshakeCostPlayer, write_assembly

    class PartiallyPriced(HandshakeCostPlayer):
        def _make_api_call(self, messages):
            self._capture_sdk_request("fixture.responses.create", {"messages": messages})
            return "OK", provider_accounting("openai", "gpt-4o-mini", {"output_tokens": 10000})

    def create(factory):
        return PartiallyPriced(
            name=factory.name, controller=factory.kwargs["controller"], api_key="offline"
        )

    commit = FilesystemProviderCallJournal.commit_response

    def interrupt_after_return(self, **kwargs):
        commit(self, **kwargs)
        raise KeyboardInterrupt("after durable return, before Player metrics or event publication")

    entrypoint = write_assembly(
        tmp_path,
        ASSEMBLY_SOURCE.replace(
            "session = AgentDeckConfig(",
            'session = AgentDeckConfig(provider_call_custody="durable",',
        ),
    )
    prepared = prepare_assembly(entrypoint)
    monkeypatch.setattr(PlayerFactory, "create", create)
    monkeypatch.setattr(FilesystemProviderCallJournal, "commit_response", interrupt_after_return)
    output = tmp_path / "output"
    with pytest.raises(AssemblyExecutionError):
        execute_prepared_assembly(entrypoint, prepared, output_root=output)
    receipt = json.loads((output / "assembly-execution.json").read_text())
    assert receipt["complete"] is False
    usage = receipt["usage"]
    assert (usage["calls"], usage["tokens"], usage["cost_usd"]) == (1, 10000, None)
    assert usage["known_cost_usd"] == pytest.approx(0.006)
    recovered = inspect_provider_call_custody(output)
    assert recovered["usage"] == usage
    assert recovered["response_committed"] == 1 and recovered["outcome_unknown"] == 0
