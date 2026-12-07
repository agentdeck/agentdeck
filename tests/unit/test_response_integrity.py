from unittest.mock import Mock

import pytest

from agentdeck import ActionOnlyController, GPTPlayer, ParseResult, ProviderRequestError
from agentdeck.core.types import PlayerResponseUnavailableError, PromptBundle


@pytest.mark.parametrize("retryable", [None, False, "true", 1])
def test_transport_unknown_or_permanent_failure_is_not_retried(monkeypatch, retryable):
    monkeypatch.setattr(GPTPlayer, "_initialize_client", lambda self: None)
    player = GPTPlayer(
        name="P",
        model="gpt-4o-mini",
        api_key="synthetic",
        controller=ActionOnlyController(),
        max_retries=3,
        retry_delay=0,
    )
    diagnostic = {"category": "unknown", "retryable": retryable, "stage": "dispatch"}
    call = Mock(side_effect=ProviderRequestError("unknown result", diagnostic=diagnostic))
    monkeypatch.setattr(player, "_make_api_call", call)
    with pytest.raises(PlayerResponseUnavailableError) as caught:
        player._invoke_model(PromptBundle(text="Choose", blocks=[]), None)
    assert call.call_count == 1
    assert caught.value.retries == 0
    assert caught.value.provider_call["attempts"][0]["error"]["diagnostic"] == diagnostic


def test_explicit_transient_failure_can_retry_and_preserves_diagnostic(monkeypatch):
    monkeypatch.setattr(GPTPlayer, "_initialize_client", lambda self: None)
    player = GPTPlayer(
        name="P",
        model="gpt-4o-mini",
        api_key="synthetic",
        controller=ActionOnlyController(),
        max_retries=2,
        retry_delay=0,
    )
    diagnostic = {"category": "rate_limit", "retryable": True}
    replies = iter([ProviderRequestError("rate limit", diagnostic=diagnostic), ("A", {})])

    def invoke(messages):
        player._capture_sdk_request("synthetic.sdk", {"input": messages})
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    call = Mock(side_effect=invoke)
    monkeypatch.setattr(player, "_make_api_call", call)
    text, metadata = player._invoke_model(PromptBundle(text="Choose", blocks=[]), None)
    assert text == "A" and call.call_count == 2
    assert metadata["provider_call"]["attempts"][0]["error"]["diagnostic"] == diagnostic


def test_post_response_metadata_failure_never_repeats_inference(monkeypatch):
    monkeypatch.setattr(GPTPlayer, "_initialize_client", lambda self: None)
    player = GPTPlayer(
        name="P",
        model="gpt-4o-mini",
        api_key="synthetic",
        controller=ActionOnlyController(),
        max_retries=3,
        retry_delay=0,
    )
    call = Mock(return_value=("A", None))
    monkeypatch.setattr(player, "_make_api_call", call)
    with pytest.raises(PlayerResponseUnavailableError):
        player._invoke_model(PromptBundle(text="Choose", blocks=[]), None)
    assert call.call_count == 1


def test_parser_metadata_cannot_be_silently_bound_to_normalized_action():
    with pytest.raises(TypeError, match="normalized_action.*metadata="):
        ParseResult(True, "MOVE", "MOVE: x", None, None, {"move": "x"})
    parsed = ParseResult(
        success=True, action="MOVE", raw_response="MOVE: x", metadata={"move": "x"}
    )
    assert parsed.to_action_result().metadata["move"] == "x"
    with pytest.raises(TypeError, match="metadata must be a dict"):
        ParseResult(True, "MOVE", "MOVE: x", metadata="x")
