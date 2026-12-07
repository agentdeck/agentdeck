"""Continue only the never-attempted remainder of an immutable Study history."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Sequence

from agentdeck.core._execution_files import (
    execution_digest,
    execution_lock,
    write_execution_artifact,
)
from agentdeck.core.assembly import _recover_assembly_execution

from .execution import (
    StudyExecution,
    StudyGroupExecution,
    _execute_study_selection,
    _load_group_receipt,
    _study_execution,
    _study_group_execution,
    _validate_execution,
    load_study_execution,
    select_study,
)
from .study import PreparedStudy, _validate_prepared_study, prepare_study


@dataclass(frozen=True)
class BlockedStudyRun:
    execution_group_id: str
    assembly_run: str
    unresolved_match_indices: tuple[int, ...]
    reason: str


@dataclass(frozen=True)
class StudyContinuation:
    plan_sha256: str
    execution_group_ids: tuple[str, ...]
    continuation_of: tuple[str, ...]
    run_selection: Mapping[str, tuple[str, ...]]
    blocked_runs: tuple[BlockedStudyRun, ...]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "run_selection",
            MappingProxyType({key: tuple(names) for key, names in self.run_selection.items()}),
        )


def _remaining_runs(
    prepared: PreparedStudy,
    executions: Sequence[StudyExecution],
) -> dict[str, tuple[str, ...]]:
    selected = {group for execution in executions for group in execution.execution_group_ids}
    attempted = {
        (group.execution_group_id, run.assembly_run)
        for execution in executions
        for group in execution.groups
        for run in group.runs
    }
    return {
        group.id: names
        for group in prepared.execution_groups
        if group.id in selected
        if (
            names := tuple(
                run["name"]
                for run in group.prepared_assembly.assembly["runs"]
                if (group.id, run["name"]) not in attempted
            )
        )
    }


def _validate_dispatch_bindings(execution: StudyExecution, prepared: PreparedStudy) -> None:
    """New durable frontiers cannot be contradicted by an empty/short receipt."""
    observed_groups = {group.execution_group_id: group for group in execution.groups}
    for planned in prepared.execution_groups:
        output = execution.execution_root / "execution-groups" / planned.id / "assembly-output"
        pending_path = output / "assembly-pending.json"
        markers = sorted((output / "dispatch").glob("*.json"))
        if not pending_path.exists() and not markers:
            continue  # Legacy terminal receipts had no durable dispatch markers.
        names = execution.run_selection.get(
            planned.id, tuple(run["name"] for run in planned.prepared_assembly.assembly["runs"])
        )
        expected = {
            "schema_version": 1,
            "plan_sha256": planned.prepared_assembly.plan_sha256,
            "run_names": list(names),
        }
        if not pending_path.is_file() or json.loads(pending_path.read_text(encoding="utf-8")) != {
            **expected,
            "pending_sha256": execution_digest(expected),
        }:
            raise ValueError(
                "Study Assembly pending descriptor differs from its execution selection"
            )
        actual = (
            tuple(run.assembly_run for run in observed_groups[planned.id].runs)
            if planned.id in observed_groups
            else ()
        )
        indices = {
            run["name"]: index
            for index, run in enumerate(planned.prepared_assembly.assembly["runs"], start=1)
        }
        for position, path in enumerate(markers):
            marker = json.loads(path.read_text(encoding="utf-8"))
            digest = marker.pop("marker_sha256", None)
            if (
                position >= len(actual)
                or position >= len(names)
                or actual[position] != names[position]
                or marker.get("run_name") != actual[position]
                or marker.get("plan_sha256") != planned.prepared_assembly.plan_sha256
                or marker.get("run_index") != indices[actual[position]]
                or path.name != f"{indices[actual[position]]:04d}.json"
                or execution_digest(marker) != digest
            ):
                raise ValueError("Study receipt contradicts its durable Assembly dispatch frontier")


def validate_study_execution_chain(
    prepared: PreparedStudy,
    executions: Sequence[StudyExecution],
) -> tuple[StudyExecution, ...]:
    """Validate exact prepared scope, ancestry, attempted runs, and Record bytes."""
    _validate_prepared_study(prepared)
    if not executions:
        raise ValueError("Study continuation requires at least one execution receipt")
    by_hash = {execution.execution_sha256: execution for execution in executions}
    if len(by_hash) != len(executions):
        raise ValueError("Study execution chain contains duplicate receipts")
    groups = {group.id: group for group in prepared.execution_groups}
    order = {group.id: index for index, group in enumerate(prepared.execution_groups)}
    phases = {phase.id: phase.kind for phase in prepared.definition.phases}
    cells = {
        (cell.execution_group, cell.assembly_run): cell.id for cell in prepared.definition.cells
    }
    ordered: list[StudyExecution] = []
    pending = dict(by_hash)
    while pending:
        ready = [
            execution
            for execution in pending.values()
            if set(execution.continuation_of).issubset({item.execution_sha256 for item in ordered})
        ]
        if not ready:
            raise ValueError("Study continuation ancestry is missing or cyclic")
        ready.sort(
            key=lambda execution: (
                min(
                    (order.get(group, len(order)) for group in execution.execution_group_ids),
                    default=-1,
                ),
                execution.execution_sha256,
            )
        )
        for execution in ready:
            _validate_execution(execution)
            if (
                execution.plan_sha256 != prepared.plan_sha256
                or execution.study_id != prepared.definition.id
            ):
                raise ValueError("All StudyExecution receipts must share the PreparedStudy plan")
            if execution.execution_group_ids != tuple(
                group.id
                for group in prepared.execution_groups
                if group.id in execution.execution_group_ids
            ):
                raise ValueError(
                    "StudyExecution selected groups are unknown or not in canonical order"
                )
            ancestors = [by_hash[digest] for digest in execution.continuation_of]
            if any(
                not set(parent.continuation_of).issubset(execution.continuation_of)
                for parent in ancestors
            ):
                raise ValueError("Study continuation omits transitive ancestry")
            if ancestors:
                expected = _remaining_runs(prepared, ancestors)
                if (
                    dict(execution.run_selection) != expected
                    or tuple(expected) != execution.execution_group_ids
                ):
                    raise ValueError(
                        "Study continuation run selection does not match the never-attempted remainder"
                    )
            for earlier in ordered:
                overlap = set(earlier.execution_group_ids) & set(execution.execution_group_ids)
                if overlap and earlier.execution_sha256 not in execution.continuation_of:
                    raise ValueError(
                        "StudyExecution receipts overlap in selected ExecutionGroups without continuation ancestry"
                    )
            for group in execution.groups:
                planned = groups[group.execution_group_id]
                if (group.assembly_plan_sha256, group.phase_id, group.phase_kind) != (
                    planned.prepared_assembly.plan_sha256,
                    planned.phase,
                    phases[planned.phase],
                ):
                    raise ValueError(
                        "StudyExecution group does not match its prepared Assembly/Phase"
                    )
                descriptions = {
                    run["name"]: run for run in planned.prepared_assembly.assembly["runs"]
                }
                selected = execution.run_selection.get(planned.id, tuple(descriptions))
                attempted = tuple(run.assembly_run for run in group.runs)
                if attempted != selected[: len(attempted)] or (
                    group.complete and attempted != selected
                ):
                    raise ValueError("StudyExecution runs do not match prepared order/scope")
                for run in group.runs:
                    description = descriptions[run.assembly_run]
                    if (
                        run.expected_matches != description["matches"]
                        or run.cell_id != cells[(planned.id, run.assembly_run)]
                    ):
                        raise ValueError("StudyExecution run does not match prepared Cell/count")
                    seed = description["seed"]
                    if seed is None:
                        seed = description["session"].get("seed")
                    for record in run.records:
                        offset = (
                            record.match_index // 2
                            if description["session"].get("pairing_policy") == "paired_side_swap"
                            else record.match_index
                        )
                        if seed is not None and record.effective_seed != seed + offset:
                            raise ValueError(
                                "StudyExecution effective seed does not match prepared scope"
                            )
                        path = (execution.execution_root / record.relative_path).resolve()
                        if path != record.path.resolve() or not path.is_relative_to(
                            execution.execution_root.resolve()
                        ):
                            raise ValueError("StudyExecution Record path escapes its receipt root")
                        payload = path.read_bytes()
                        if hashlib.sha256(payload).hexdigest() != record.record_sha256:
                            raise ValueError("StudyExecution Record bytes changed after execution")
                        data = json.loads(payload)
                        if (
                            data.get("match_id"),
                            data.get("seed"),
                            data.get("metadata", {}).get("context", {}).get("match_index"),
                        ) != (record.match_id, record.effective_seed, record.match_index):
                            raise ValueError(
                                "StudyExecution Record slot binding differs from its bytes"
                            )
            _validate_dispatch_bindings(execution, prepared)
            ordered.append(execution)
            pending.pop(execution.execution_sha256)
    seen_attempted_runs: set[tuple[str, str]] = set()
    record_hashes: set[str] = set()
    match_ids: set[str] = set()
    for execution in ordered:
        for group in execution.groups:
            for run in group.runs:
                slot = (group.execution_group_id, run.assembly_run)
                if slot in seen_attempted_runs:
                    raise ValueError("Study execution chain overlaps attempted AssemblyRuns")
                seen_attempted_runs.add(slot)
                for record in run.records:
                    if record.record_sha256 in record_hashes or record.match_id in match_ids:
                        raise ValueError("Study execution chain contains duplicate Records")
                    record_hashes.add(record.record_sha256)
                    match_ids.add(record.match_id)
    return tuple(ordered)


def plan_study_continuation(
    prepared: PreparedStudy,
    executions: Sequence[StudyExecution],
) -> StudyContinuation:
    """Describe never-attempted runs and conservatively blocked attempted runs."""
    ordered = validate_study_execution_chain(prepared, executions)
    selected = {group for execution in ordered for group in execution.execution_group_ids}
    blocked = tuple(
        BlockedStudyRun(
            execution_group_id=group.execution_group_id,
            assembly_run=run.assembly_run,
            unresolved_match_indices=tuple(
                index
                for index in range(run.expected_matches)
                if index not in {record.match_index for record in run.records}
            ),
            reason=run.error or "Attempted AssemblyRun is incomplete and cannot be repeated",
        )
        for execution in ordered
        for group in execution.groups
        for run in group.runs
        if not run.complete
    )
    return StudyContinuation(
        plan_sha256=prepared.plan_sha256,
        execution_group_ids=tuple(
            group.id for group in prepared.execution_groups if group.id in selected
        ),
        continuation_of=tuple(execution.execution_sha256 for execution in ordered),
        run_selection=_remaining_runs(prepared, ordered),
        blocked_runs=blocked,
    )


def continue_prepared_study(
    path: str | Path,
    prepared: PreparedStudy,
    executions: Sequence[StudyExecution],
    *,
    output_root: str | Path,
) -> StudyExecution:
    """Claim a history tip and execute its unchanged, never-attempted run remainder."""
    current = prepare_study(path)
    if current.plan_sha256 != prepared.plan_sha256:
        raise ValueError("Prepared Study changed before continuation")
    ordered = validate_study_execution_chain(prepared, executions)
    for execution in ordered:
        persisted = load_study_execution(execution.receipt_path)
        if persisted.as_dict() != execution.as_dict():
            raise ValueError("Study continuation requires the exact persisted terminal receipt")
    plan = plan_study_continuation(prepared, ordered)
    if not plan.run_selection:
        raise ValueError("Study continuation has no never-attempted AssemblyRuns remaining")
    selection = select_study(current, execution_group_ids=tuple(plan.run_selection))
    return _execute_study_selection(
        current,
        selection,
        output_root=output_root,
        continuation_of=plan.continuation_of,
        run_selection=plan.run_selection,
        parents=ordered,
    )


def _recovery_parents(root: Path, pending: StudyExecution) -> list[StudyExecution]:
    parents = []
    if pending.continuation_of:
        locations = json.loads((root / "continuation-parents.json").read_text(encoding="utf-8"))
        for item in locations:
            parent = load_study_execution(item["execution_root"])
            if parent.execution_sha256 != item["execution_sha256"]:
                raise ValueError("Study recovery parent receipt changed")
            parents.append(parent)
        if tuple(parent.execution_sha256 for parent in parents) != pending.continuation_of:
            raise ValueError("Study recovery parent locations differ from ancestry")
        referenced = {digest for parent in parents for digest in parent.continuation_of}
        for parent in parents:
            if parent.execution_sha256 in referenced:
                continue
            claim = json.loads(
                (parent.execution_root / "continuation-claim.json").read_text(encoding="utf-8")
            )
            claimed_root = claim.get("child_execution_root")
            if (
                not isinstance(claimed_root, str)
                or not Path(claimed_root).is_absolute()
                or Path(claimed_root).resolve() != root
                or (
                    claim.get("parent_execution_sha256"),
                    claim.get("pending_sha256"),
                    claim.get("child_execution_id"),
                )
                != (parent.execution_sha256, pending.execution_sha256, pending.execution_id)
            ):
                raise ValueError("Study recovery child has no matching parent admission claim")
    return parents


def recover_study_execution(execution_root: str | Path, prepared: PreparedStudy) -> StudyExecution:
    """Seal local interrupted output after excluding an active writer with its OS lock."""
    _validate_prepared_study(prepared)
    root = Path(execution_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Study recovery output is missing: {root}")
    with execution_lock(root):
        if (root / "execution.json").is_file():
            result = load_study_execution(root)
            if result.plan_sha256 != prepared.plan_sha256:
                raise ValueError("Study recovery prepared identity differs")
            parent_pending = (
                load_study_execution(root / "execution-pending.json")
                if result.continuation_of
                else result
            )
            validate_study_execution_chain(
                prepared, [*_recovery_parents(root, parent_pending), result]
            )
            return result
        pending = load_study_execution(root / "execution-pending.json")
        if (
            pending.plan_sha256 != prepared.plan_sha256
            or pending.study_id != prepared.definition.id
        ):
            raise ValueError("Study pending descriptor differs from the PreparedStudy")
        if (
            json.loads((root / "prepared-study.json").read_text(encoding="utf-8"))
            != prepared.as_dict()
        ):
            raise ValueError("Study recovery prepared descriptor changed")
        selection = select_study(prepared, execution_group_ids=pending.execution_group_ids)
        if json.loads((root / "selection.json").read_text(encoding="utf-8")) != selection.as_dict():
            raise ValueError("Study recovery selection descriptor changed")
        parents = _recovery_parents(root, pending)
        groups: list[StudyGroupExecution] = []
        frontier_closed = False
        for group in prepared.execution_groups:
            if group.id not in pending.execution_group_ids:
                continue
            group_root = root / "execution-groups" / group.id
            if not group_root.exists():
                frontier_closed = True
                continue
            if frontier_closed:
                raise ValueError("Study recovery group dispatch frontier has a gap")
            expected = {
                "schema_version": 1,
                "plan_sha256": prepared.plan_sha256,
                "assembly_plan_sha256": group.prepared_assembly.plan_sha256,
                "execution_group_id": group.id,
            }
            marker = group_root / "dispatch.json"
            if not marker.is_file() or json.loads(marker.read_text(encoding="utf-8")) != expected:
                raise ValueError("Started Study group has missing or mismatched dispatch marker")
            names = pending.run_selection.get(
                group.id, tuple(run["name"] for run in group.prepared_assembly.assembly["runs"])
            )
            assembly = _recover_assembly_execution(
                group_root / "assembly-output", group.prepared_assembly, names
            )
            recovered = _study_group_execution(prepared, group, assembly, root)
            group_receipt = group_root / "execution.json"
            if group_receipt.is_file():
                saved = _load_group_receipt(
                    json.loads(group_receipt.read_text(encoding="utf-8")), root, len(groups)
                )
                if saved.runs != recovered.runs:
                    raise ValueError("Study recovery group receipt differs from Assembly bindings")
                recovered = saved
            else:
                write_execution_artifact(group_receipt, recovered.as_dict())
            groups.append(recovered)
            if not recovered.complete:
                frontier_closed = True
        recovered_execution = _study_execution(
            prepared,
            selection,
            pending.execution_id,
            groups,
            root,
            continuation_of=pending.continuation_of,
            run_selection=pending.run_selection,
        )
        validate_study_execution_chain(prepared, [*parents, recovered_execution])
        write_execution_artifact(root / "execution.json", recovered_execution.as_dict())
        return recovered_execution


__all__ = [
    "BlockedStudyRun",
    "StudyContinuation",
    "plan_study_continuation",
    "continue_prepared_study",
    "recover_study_execution",
    "validate_study_execution_chain",
]
