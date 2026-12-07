"""Preparation is inspectable and durable without ever starting a Match (PC01-06)."""

import hashlib
import json
from pathlib import Path

import pytest

from agentdeck import (
    AssemblyExecutionError,
    AssemblyPreparationError,
    PlayerFactory,
    PreparedAssembly,
    execute_prepared_assembly,
    prepare_assembly,
    validate_assembly,
)
from agentdeck.core.configuration import canonical_bytes

SOURCE = """
from agentdeck import (Assembly, AssemblyRun, AgentDeckConfig, ConclusionPolicy,
                       FixedDamageGame, MockPlayer, PlayerFactory)

class LocalPlayer(MockPlayer):
    def __init__(self, name):
        super().__init__(name, actions=["ATTACK"])

class LocalGame(FixedDamageGame):
    def get_player_order(self, players, *, rng, match_context):
        return None

def create_assembly():
    return Assembly(runs=[AssemblyRun(
        name="local-check", game=LocalGame(max_health=20, attack_damage=20),
        players=[PlayerFactory(LocalPlayer, {"name": name}) for name in ["A", "B", "C"]],
        session=AgentDeckConfig(seed=42, max_turns=5, log_level=None, log_file_levels=[],
                               conclusion=ConclusionPolicy(enabled=False)),
    )])
"""


def write_source(tmp_path, source=SOURCE):
    entry = tmp_path / "assembly.py"
    entry.write_text(source)
    return entry


def test_durable_report_before_play_idempotence_and_coverage(tmp_path, monkeypatch):
    entry = write_source(tmp_path)
    monkeypatch.setattr(PlayerFactory, "create", lambda _: pytest.fail("Player construction"))
    output = tmp_path / "preparation.json"
    report = validate_assembly(entry, output_path=output)
    assert report.ready
    assert len(list(tmp_path.iterdir())) == 2  # Source and report only; no session/Records.
    saved = json.loads(output.read_bytes())
    assert saved == report.as_dict()
    digest = saved.pop("report_sha256")
    assert digest == hashlib.sha256(canonical_bytes(saved)).hexdigest()
    assert {d.code for d in report.diagnostics if d.check_status == "deferred"} == {
        "runtime_checks",
        "dynamic_player_order",
    }
    assert saved["configuration"]["sessions"][0]["values"]["unavailable_match_policy"] == "continue"
    assert "run_dir" not in saved["configuration"]["sessions"][0]["values"]
    assert "unavailable_match_policy" not in saved["prepared"]["assembly"]["runs"][0]["session"]
    before = output.read_bytes()
    prepared = prepare_assembly(entry, output_path=output)
    assert output.read_bytes() == before
    assert prepared == PreparedAssembly.from_dict(saved["prepared"])
    with pytest.raises(TypeError):
        report.configuration["sessions"][0]["values"]["seed"] = 100
    write_source(tmp_path, SOURCE.replace("max_turns=5", "max_turns=6"))
    with pytest.raises(ValueError, match="already exists with different content"):
        prepare_assembly(entry, output_path=output)
    assert output.read_bytes() == before


def test_multiple_roster_and_constructor_problems_preserved(tmp_path, monkeypatch):
    source = SOURCE.replace(
        "log_level=None,",
        'first_player_policy="fixed", fixed_first_player_index=7, pairing_policy="paired_side_swap", log_level=None,',
    )
    source = source.replace(
        "ConclusionPolicy(enabled=False)", 'ConclusionPolicy(mode="specific", player="Missing")'
    )
    source = source.replace('{"name": name}', '{"name": name, "unsupported": 3}')
    entry = write_source(tmp_path, source)
    monkeypatch.setattr(PlayerFactory, "create", lambda _: pytest.fail("Player construction"))
    output = tmp_path / "blocked.json"
    report = validate_assembly(entry, output_path=output)
    errors = [d for d in report.diagnostics if d.severity == "error"]
    assert len(errors) == 6  # Three cross-component conflicts + each Player signature.
    assert {d.code for d in errors} == {
        "paired_roster_size",
        "fixed_index_out_of_range",
        "unknown_conclusion_player",
        "constructor_arguments",
    }
    assert not report.ready and report.prepared is None
    assert report.configuration is not None
    before = output.read_bytes()
    with pytest.raises(AssemblyPreparationError) as caught:
        prepare_assembly(entry, output_path=output)
    assert caught.value.report.as_dict() == report.as_dict()
    assert output.read_bytes() == before
    assert not list(tmp_path.rglob("match_*.json"))


@pytest.mark.parametrize(
    "body",
    [
        "raise RuntimeError('import rejected')",
        "def create_assembly():\n    raise ValueError('construction rejected')",
    ],
)
def test_failed_load_retains_source_identity_and_not_checked(tmp_path, body):
    entry = write_source(tmp_path, body)
    output = tmp_path / "failed.json"
    with pytest.raises(AssemblyPreparationError) as caught:
        prepare_assembly(entry, output_path=output)
    data = json.loads(output.read_bytes())
    assert data == caught.value.report.as_dict()
    assert data["prepared"] is None
    assert (
        data["inputs"]["artifacts"][0]["sha256"] == hashlib.sha256(entry.read_bytes()).hexdigest()
    )
    assert data["diagnostics"][-1]["check_status"] == "not_checked"


def test_player_construction_failure_has_receipt_and_keeps_preparation(tmp_path):
    entry = write_source(
        tmp_path,
        SOURCE.replace(
            'super().__init__(name, actions=["ATTACK"])',
            'raise RuntimeError("unavailable local prerequisite")',
        ),
    )
    output = tmp_path / "preparation.json"
    prepared = prepare_assembly(entry, output_path=output)
    before = output.read_bytes()
    root = tmp_path / "execution"
    with pytest.raises(AssemblyExecutionError, match="unavailable local prerequisite") as caught:
        execute_prepared_assembly(entry, prepared, output_root=root)
    assert (
        json.loads((root / "assembly-execution.json").read_bytes())
        == caught.value.execution.as_dict()
    )
    assert not caught.value.execution.complete
    assert not list(root.rglob("match_*.json"))
    assert output.read_bytes() == before


def test_persistence_failure_does_not_claim_success(tmp_path, monkeypatch):
    import agentdeck.core.assembly as implementation

    entry = write_source(tmp_path)
    monkeypatch.setattr(
        implementation.os, "link", lambda *_: (_ for _ in ()).throw(OSError("storage unavailable"))
    )
    with pytest.raises(OSError, match="storage unavailable"):
        prepare_assembly(entry, output_path=tmp_path / "report.json")
    assert list(tmp_path.iterdir()) == [entry]


def test_session_constructor_preserves_all_structured_errors(tmp_path):
    entry = write_source(tmp_path, SOURCE.replace("max_turns=5", "max_turns=0, concurrency=0"))
    report = validate_assembly(entry, output_path=tmp_path / "report.json")
    assert not report.ready
    assert {"invalid_max_turns", "invalid_concurrency"} <= {d.code for d in report.diagnostics}
    assert any(d.check_status == "not_checked" for d in report.diagnostics)


def test_changed_source_during_preparation_is_not_sealed(tmp_path):
    source = SOURCE.replace(
        "def create_assembly():",
        """def create_assembly():
    from pathlib import Path
    path = Path(__file__)
    path.write_text(path.read_text() + "\\n# changed during preparation\\n")""",
    )
    entry = write_source(tmp_path, source)
    report = validate_assembly(entry, output_path=tmp_path / "report.json")
    assert not report.ready and report.prepared is None
    assert any("changed during preparation" in d.message for d in report.diagnostics)
