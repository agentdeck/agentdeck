"""Bounded synthetic composition probes. Run in a dedicated network-isolated process."""

from __future__ import annotations

import copy
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import importlib.metadata
import json
from pathlib import Path
import time
from types import SimpleNamespace as NS
from unittest.mock import patch

from .interaction import (
    PROTOCOL,
    InteractionContractError,
    canonical,
    check_prompt,
    require_native_lifecycle,
    phase_protocol,
    Choice,
    sdk_current_text,
)


def preflight_identity():
    """Conservative dependency identity; do not infer equivalence from a Game name."""
    package = Path(__file__).resolve().parent.parent
    sources = {
        str(p.relative_to(package)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(package.rglob("*.py"))
    }
    versions = {}
    for name in ("agentdeck-ai", "openai", "anthropic", "google-genai", "ollama", "typesafe-sdk"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return {
        "core_sources_sha256": hashlib.sha256(canonical(sources).encode()).hexdigest(),
        "versions": versions,
    }


def _examples(contract):
    examples = []
    if contract.phase == "handshake":
        for response, expected in (("OK", True), (" ok!!! ", True), ("ACTION: __INVALID__", False)):
            accepted = contract.validate_handshake(response).accepted
            examples.append({"response": response, "accepted": accepted, "expected": expected})
            if accepted != expected:
                raise InteractionContractError("Acknowledgement example differs from its contract")
        return "OK", examples
    prefix = (
        "REASONING: Synthetic declared rationale.\n"
        if contract.response_treatment == "native_reasoning_v1"
        else ""
    )
    cases = [(prefix + "ACTION: " + c.action, c.action, True) for c in contract.choices]
    chosen = prefix + "ACTION: " + contract.choices[0].action
    cases.append(("Explanation\n" + chosen + "\nMore text", contract.choices[0].action, False))
    if prefix:
        cases.append(("ACTION: " + contract.choices[0].action, contract.choices[0].action, False))
    invalid = "PREFLIGHT_INVALID"
    while invalid in {c.action for c in contract.choices}:
        invalid += "_X"
    cases.extend([("ACTION: " + invalid, None, True), ("", None, False)])
    for response, expected, whole_format in cases:
        parsed = contract.parse(response)
        actual_format = parsed.metadata.get("contract_satisfied", False)
        examples.append(
            {
                "response": response,
                "accepted": parsed.success,
                "action": parsed.action,
                "expected_action": expected,
                "contract_satisfied": actual_format,
                "stated_rationale": parsed.reasoning,
            }
        )
        if parsed.success != (expected is not None) or parsed.action != expected:
            raise InteractionContractError("Response example was not interpreted faithfully")
        # Native rejected examples may omit compliance metadata; retain that limit.
        if parsed.success and actual_format != whole_format:
            raise InteractionContractError("Tolerated response lost its compliance distinction")
    return chosen, examples


def preflight_assembly(entrypoint, prepared, *, output_root, scenarios=None, human_transport=None):
    """Probe exact prepared sources with real adapters and synthetic SDK replies.

    This function never grants execution authority or provides OS isolation itself.
    Its caller must use a fresh process without network, credentials or brokers.
    Scenarios optionally select run, turn count, match count and response sequences
    keyed by participant. Counts constrain the disposable probe only.
    """
    from .assembly import _inspect_assembly
    from .agentdeck import AgentDeck
    from .recorder import Recorder
    from .session import ConclusionPolicy
    from ..players import GPTPlayer, ClaudePlayer, GeminiPlayer, HumanPlayer, OllamaPlayer

    started = time.monotonic()
    cpu_started = time.process_time()
    root = Path(output_root).resolve()
    root.mkdir(parents=True, exist_ok=False)
    source = Path(entrypoint).resolve().parent
    report, assembly = _inspect_assembly(
        entrypoint, artifacts=[source / a.path for a in prepared.artifacts]
    )
    if not report.ready or report.prepared.plan_sha256 != prepared.plan_sha256:
        raise InteractionContractError("Preflight source/plan identity mismatch")
    # Directed coverage is additive; it cannot remove mandatory coverage of a run.
    scenarios = [{"name": "initial", "turns": 1, "matches": 1}] + list(scenarios or [])
    for scenario in scenarios:
        if set(scenario) - {"name", "run", "turns", "matches", "responses"}:
            raise ValueError("Unsupported preflight scenario field")
        for field in ("turns", "matches"):
            value = scenario.get(field, 1)
            if type(value) is not int or value < 1:
                raise ValueError(f"Preflight {field} must be a positive integer")
        if scenario.get("run") and scenario["run"] not in {r.name for r in assembly.runs}:
            raise ValueError("Preflight scenario references an absent run")

    result = {
        "schema_version": "1",
        "verifier": "contract-preflight-v2",
        "plan_sha256": prepared.plan_sha256,
        "nature": "synthetic_composition_probe",
        "isolation": "caller_must_enforce_process_and_network_boundary",
        "limits": [
            "free_prose_semantics_not_certified",
            "provider_not_contacted",
            "game_design_not_certified",
            "unvisited_positions_not_exercised",
        ],
        "scenarios": [],
    }
    result["implementation"] = preflight_identity()

    for run_index, run in enumerate(assembly.runs):
        strict = getattr(run.game, "interaction_protocol", None) == PROTOCOL
        standard = strict or getattr(run.session, "interaction_protocol", None) == PROTOCOL
        for scenario_index, scenario in enumerate(scenarios):
            if scenario.get("run") not in (None, run.name):
                continue
            row = {
                "run": run.name,
                "scenario": copy.deepcopy(scenario),
                "protocol": PROTOCOL if standard else "custom_or_legacy",
                "status": "not_supported",
                "checks": [],
                "interactions": [],
                "records": [],
            }
            result["scenarios"].append(row)
            if not standard:
                row["reason"] = "No standard response contract declared; not certified"
                continue
            capture = row["interactions"]
            response_indices = {}
            unsupported = []
            missing_custom_response = []

            def answer(player, prompt, sdk=None):
                interaction = getattr(player, "_active_interaction", None)
                if interaction is None:
                    phase = getattr(player, "_active_phase", None)
                    if strict or phase_protocol(run.game, player, phase, run.session) == PROTOCOL:
                        raise InteractionContractError(
                            "Synthetic request omitted resolved interaction"
                        )
                    unsupported.append(
                        {"player": player.name, "phase": phase, "status": "not_supported"}
                    )
                    responses = scenario.get("responses", {}).get(player.name, [])
                    index = response_indices.get(player.name, 0)
                    response_indices[player.name] = index + 1
                    if phase == "turn" and index < len(responses):
                        return responses[index]
                    missing_custom_response.append((player.name, phase))
                    raise InteractionContractError(
                        "Unsupported phase requires directed synthetic response; no certification"
                    )
                interaction.check_context(
                    player.name,
                    player._active_phase,
                    player._active_match_id,
                    player._active_turn_number,
                )
                check_prompt(prompt, interaction)
                text, examples = _examples(interaction.contract)
                key = (interaction.match_id, player.name)
                if interaction.contract.phase == "turn":
                    index = response_indices.get(key, 0)
                    values = scenario.get("responses", {}).get(player.name, [])
                    if index < len(values):
                        text = values[index]
                    response_indices[key] = index + 1
                capture.append(
                    {
                        "interaction": interaction.as_dict(),
                        "prompt": prompt,
                        "sdk_request": copy.deepcopy(sdk),
                        "response": text,
                        "transport": "synthetic_sdk" if sdk else "synthetic_human_reader",
                        "response_examples": examples,
                    }
                )
                return text

            def initialize(player):
                player._sdk_capture_assurance = "synthetic_sdk_not_dispatched"

                def create(**kwargs):
                    sdk = player._pending_sdk_request
                    text = answer(player, sdk_current_text(sdk["method"], sdk["arguments"]), sdk)
                    if sdk["method"] == "ollama.Client.chat":
                        from ollama import ChatResponse

                        return ChatResponse(
                            model=player.model,
                            done=True,
                            done_reason="stop",
                            message={"role": "assistant", "content": text},
                        )
                    return NS(
                        id="synthetic-preflight",
                        model=player.model,
                        output_text=text,
                        output=[],
                        text=text,
                        content=[NS(type="text", text=text)],
                        usage=None,
                        usage_metadata=None,
                        candidates=[],
                        status="completed",
                        stop_reason="end_turn",
                    )

                player.client = NS(
                    chat=create,
                    responses=NS(create=create),
                    messages=NS(create=create),
                    models=NS(generate_content=create),
                )

            folder = root / f"{run_index:02}-{scenario_index:02}"
            try:
                with ExitStack() as stack:
                    for cls in (GPTPlayer, ClaudePlayer, GeminiPlayer, OllamaPlayer):
                        stack.enter_context(patch.object(cls, "_initialize_client", initialize))
                        stack.enter_context(
                            patch.object(
                                cls,
                                "_get_api_key_from_env",
                                lambda self: (
                                    None
                                    if isinstance(self, OllamaPlayer)
                                    else "synthetic-placeholder"
                                ),
                            )
                        )
                    # A constructor-only Vertex placeholder has no credentials or remote authority.
                    stack.enter_context(
                        patch.dict("os.environ", {"VERTEX_PROJECT_ID": "synthetic-preflight"})
                    )
                    native = []
                    declarations = report.prepared.assembly["runs"][run_index]["players"]
                    for factory, declaration in zip(run.players, declarations):
                        p = factory._create_prepared(declaration, source)
                        if phase_protocol(run.game, p, "handshake", run.session):
                            require_native_lifecycle(p, "handshake")
                        if strict and p.controller.resolve_response_contract("handshake") is None:
                            raise InteractionContractError(
                                "Unsupported Controller on standard Game"
                            )
                        if isinstance(p, HumanPlayer):
                            reader = lambda prompt, p=p: answer(p, prompt)
                            if human_transport is not None:
                                stack.enter_context(human_transport(p, reader))
                            elif type(p) is HumanPlayer:
                                stack.enter_context(patch.object(p, "_response_reader", reader))
                            else:
                                raise InteractionContractError(
                                    "Custom human transport needs its actual boundary probe"
                                )
                        native.append(p)
                    # Explicit probe cutoff; original sources/plan/config stay untouched.
                    config = replace(
                        run.session,
                        run_dir=str(folder),
                        concurrency=1,
                        max_turns=scenario.get("turns", 1),
                        conclusion=ConclusionPolicy(enabled=False),
                    )
                    row["probe_overrides"] = {
                        "matches": scenario.get("matches", 1),
                        "max_turns": config.max_turns,
                        "concurrency": 1,
                        "conclusion_enabled": False,
                    }
                    with AgentDeck(
                        game=copy.deepcopy(run.game), session=config, spectators=[]
                    ) as deck:
                        from .types import PlayerResponseUnavailableError

                        try:
                            outcomes = deck.play(
                                native, matches=scenario.get("matches", 1), seed=run.seed
                            )
                        except PlayerResponseUnavailableError:
                            if not missing_custom_response:
                                raise
                            outcomes = None
                    if (
                        outcomes is not None
                        and outcomes.recording_health.get("status") != "complete"
                    ):
                        raise InteractionContractError("Synthetic recording is incomplete")
                    from .outcomes import outcome

                    row["probe_outcomes"] = (
                        [outcome(o) for o in outcomes]
                        if outcomes is not None
                        else ["custom_response_not_supplied"]
                    )
                    if not unsupported and any(
                        o not in ("completed", "truncated") for o in row["probe_outcomes"]
                    ):
                        raise InteractionContractError(
                            "Synthetic execution failed before covered checks completed"
                        )
                records = [(p, Recorder.load_match(p)) for p in folder.rglob("match_*.json")]

                def recorded_interactions(value):
                    if isinstance(value, dict):
                        if "interaction_id" in value:
                            yield value
                        for child in value.values():
                            yield from recorded_interactions(child)
                    elif isinstance(value, list):
                        for child in value:
                            yield from recorded_interactions(child)

                preserved = list(recorded_interactions([value for _, value in records]))
                for item in capture:
                    if item["interaction"] not in preserved:
                        raise InteractionContractError(
                            "Exercised interaction missing or changed in preserved Record"
                        )
                handshakes = [i for i in capture if i["interaction"]["phase"] == "handshake"]
                decisions = [i for i in capture if i["interaction"]["phase"] == "turn"]
                expected = len(run.players) * scenario.get("matches", 1)
                if not unsupported and (len(handshakes) != expected or not decisions):
                    raise InteractionContractError(
                        "Required acknowledgement/first decision not exercised"
                    )
                # A known parser/response failure must not become a green truncated probe.
                for item in capture:
                    from .interaction import ResolvedInteraction

                    contract = ResolvedInteraction.from_dict(item["interaction"]).contract
                    accepted = (
                        contract.validate_handshake(item["response"]).accepted
                        if contract.phase == "handshake"
                        else contract.parse(item["response"]).success
                    )
                    if not accepted:
                        raise InteractionContractError("Synthetic response was not accepted")
                row["checks"] = [
                    {"obligation": n, "status": "passed"}
                    for n in (
                        "phase_contract",
                        "composed_block",
                        "transport_projection",
                        "response_examples",
                        "recorded_interaction",
                    )
                ]
                if not capture:
                    row["checks"] = []
                row["status"] = "partial" if unsupported else "passed"
                row["unsupported_phases"] = unsupported
                row["phase_coverage"] = []
                for p in native:
                    for phase in ("handshake", "turn"):
                        exercised = any(
                            i["interaction"]["phase"] == phase
                            and i["interaction"]["player"] == p.name
                            for i in capture
                        )
                        supported = bool(
                            p.controller.resolve_response_contract(
                                phase, choices=(Choice("PROBE"),) if phase == "turn" else ()
                            )
                        )
                        row["phase_coverage"].append(
                            {
                                "player": p.name,
                                "phase": phase,
                                "status": (
                                    "passed"
                                    if exercised
                                    else "not_exercised" if supported else "not_supported"
                                ),
                                "choices_scope": (
                                    (
                                        "filtered_view"
                                        if callable(getattr(run.game, "get_choices", None))
                                        else "declared_game_vocabulary"
                                    )
                                    if phase == "turn"
                                    else None
                                ),
                            }
                        )
                row["mechanic"] = "not_certified"
                row["decision_players_exercised"] = sorted(
                    {i["interaction"]["player"] for i in decisions}
                )
                row["decision_players_not_exercised"] = sorted(
                    {p.name for p in run.players} - set(row["decision_players_exercised"])
                )
                row["conclusion"] = "not_exercised"
                row["records"] = [
                    {
                        "path": str(p.relative_to(root)),
                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    }
                    for p, _ in records
                ]
            except Exception as exc:
                row["status"] = "failed"
                row["error"] = {"type": type(exc).__name__, "message": str(exc)}
            finally:
                row["records"] = [
                    {
                        "path": str(p.relative_to(root)),
                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    }
                    for p in folder.rglob("match_*.json")
                ]
    statuses = {r["status"] for r in result["scenarios"]}
    result["status"] = (
        "failed"
        if "failed" in statuses
        else "partial" if statuses & {"not_supported", "partial"} else "passed"
    )
    result["duration_seconds"] = time.monotonic() - started
    result["cpu_seconds"] = time.process_time() - cpu_started
    result["report_sha256"] = hashlib.sha256(canonical(result).encode()).hexdigest()
    (root / "preflight-report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
    return result
