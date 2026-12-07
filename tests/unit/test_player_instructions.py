"""SPEC-LLM 1.8: instruction transport, compatibility, identity and custody."""

import json
from types import SimpleNamespace

import pytest

from agentdeck import FilesystemProviderCallJournal
from agentdeck.controllers.action_only import ActionOnlyController
from agentdeck.players.anthropic_player import ClaudePlayer
from agentdeck.players.google_player import GeminiPlayer
from agentdeck.players.openai_player import GPTPlayer


@pytest.fixture(params=[GPTPlayer, ClaudePlayer, GeminiPlayer])
def make_player(request, monkeypatch):
    player_type = request.param
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)

    def initialize(player):
        player.test_requests = []
        player.test_failures = 0

        def create(**arguments):
            player.test_requests.append(arguments)
            if player.test_failures:
                player.test_failures -= 1
                raise RuntimeError("Temporary test failure")
            return SimpleNamespace(
                output_text="OK",
                text="OK",
                content=[SimpleNamespace(type="text", text="OK")],
                usage=SimpleNamespace(input_tokens=10, output_tokens=1, total_tokens=11),
                usage_metadata=SimpleNamespace(
                    prompt_token_count=10, candidates_token_count=1, total_token_count=11
                ),
            )

        player.client = SimpleNamespace(
            responses=SimpleNamespace(create=create),
            messages=SimpleNamespace(create=create),
            models=SimpleNamespace(generate_content=create),
        )

    monkeypatch.setattr(player_type, "_initialize_client", initialize)

    def make(**kwargs):
        if player_type is GeminiPlayer:
            kwargs["project_id"] = "instructions-test"
        return player_type(
            "Player A",
            api_key="instruction-test-credential",
            model="fixture-model",
            controller=ActionOnlyController(),
            retry_delay=0,
            **kwargs,
        )

    return make


def native_instructions(player, arguments):
    if player.PROVIDER == "google":
        return arguments["config"].get("system_instruction")
    return arguments.get("instructions" if player.PROVIDER == "openai" else "system")


@pytest.mark.parametrize(
    "instructions", [None, "", " ", "\n  Rules\n\nFollow the action format.  \n"]
)
def test_instructions_alias_preserves_native_payload_and_clone(make_player, instructions):
    modern = make_player(instructions=instructions)
    legacy = make_player(prompt=instructions)
    clone = modern.clone()
    for player in (modern, legacy, clone):
        assert player.instructions == player.prompt == instructions
        assert player.describe()["instructions"] == instructions
        assert "instructions" not in player.config
        assert "prompt" not in player.config
        assert player.get_response("Reply OK") == "OK"
        call = player.last_provider_call
        context = call["composed_input"]
        assert context["instructions"] == instructions
        assert context["messages"] == [{"role": "user", "content": "Reply OK"}]
        assert context["current_message_index"] == 0
        arguments = call["sdk_request"]["arguments"]
        assert native_instructions(player, arguments) == (instructions or None)
        if player.PROVIDER == "google":
            assert arguments["contents"][0]["role"] == "user"
        else:
            field = "input" if player.PROVIDER == "openai" else "messages"
            assert arguments[field] == context["messages"]
        assert "prompt" not in arguments
    assert clone.client is not modern.client
    assert modern.last_provider_call["sdk_request"] == legacy.last_provider_call["sdk_request"]
    assert clone.last_provider_call["sdk_request"] == modern.last_provider_call["sdk_request"]


def test_instructions_survive_history_selection_retries_and_durable_custody(make_player, tmp_path):
    player = make_player(instructions="Always use the action format.", context_policy="no_history")
    player._local_history = [
        {"role": "user", "content": "Previous turn"},
        {"role": "assistant", "content": "Previous response"},
    ]
    player.bind_provider_call_journal(FilesystemProviderCallJournal(tmp_path / "calls"))
    player.test_failures = 1
    player.get_response("Current turn")
    call = player.last_provider_call
    context = call["composed_input"]
    assert call["context_selection"]["omitted_message_ids"] == ["legacy-0", "legacy-1"]
    assert context["messages"] == [{"role": "user", "content": "Current turn"}]
    assert len(call["attempts"]) == 2
    for attempt in call["attempts"]:
        assert (
            native_instructions(player, attempt["sdk_request"]["arguments"]) == player.instructions
        )
    entries = FilesystemProviderCallJournal(tmp_path / "calls").entries()
    assert len(entries) == 2
    assert {entry["state"] for entry in entries} == {"attempt_failed", "response_committed"}
    assert all(
        entry["intent"]["composed_input_sha256"] == context["composed_input_sha256"]
        for entry in entries
    )
    player.instructions = "Changed instructions."
    player.get_response("Current turn")
    changed = player.last_provider_call["composed_input"]
    assert changed["ordered_messages_sha256"] == context["ordered_messages_sha256"]
    assert changed["composed_input_sha256"] != context["composed_input_sha256"]


def test_instructions_redaction_covers_logs_description_hashes_and_custody(make_player):
    from unittest.mock import Mock

    player = make_player(instructions="Rules with instruction-test-credential")
    player.logger = Mock()
    player.get_response("Reply OK")
    call = player.last_provider_call
    context = call["composed_input"]
    assert context["assurance"] == "redacted_before_recording"
    assert context["composed_input_sha256"] == player._sha256_json(
        {"instructions": context["instructions"], "messages": context["messages"]}
    )
    observable = [
        call,
        player.describe(),
        player.get_summary(),
        player.provider_call_journal.entries(),
        player.logger.api_request.call_args.kwargs,
    ]
    assert "instruction-test-credential" not in json.dumps(observable)
    assert player.logger.api_request.call_args.kwargs["instructions"] == context["instructions"]


def test_instructions_reject_conflicting_aliases_and_invalid_types(make_player):
    with pytest.raises(ValueError, match="instructions and prompt"):
        make_player(instructions="", prompt="Conflicting text")
    with pytest.raises(TypeError, match="instructions"):
        make_player(instructions=["Not text"])
    player = make_player(instructions="Same text", prompt="Same text")
    player.prompt = "Updated through old name"
    assert player.instructions == "Updated through old name"


@pytest.mark.parametrize("native", ["secret", "", None])
@pytest.mark.parametrize("unified", [None, "", "same or different"])
def test_native_instruction_options_rejected_before_client_creation(make_player, native, unified):
    for options in (
        {"system": native},
        {"generation_config": {"system_instruction": native}},
        {"extra_body": {"instructions": native}},
        {"extra_body": {"config": {"systemInstruction": native}}},
    ):
        with pytest.raises(ValueError, match="use instructions="):
            make_player(instructions=unified, **options)


def test_mutated_instruction_options_rejected_before_custody_or_sdk(make_player):
    player = make_player(instructions="Canonical")
    player.config["extra_body"] = {"system": "Hidden override"}
    with pytest.raises(ValueError, match="use instructions="):
        player.get_response("Reply OK")
    assert player.test_requests == []
    assert not player.provider_call_journal.entries()
