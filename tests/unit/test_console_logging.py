"""Console diagnostics obey SPEC-CONSOLE's logger and LOG delivery contract."""

import logging

import pytest

from agentdeck.core.console import Console
from agentdeck.core.logging import create_memory_logger
from agentdeck.core.session import AgentDeckConfig, SessionContext


class LogCapture:
    def __init__(self):
        self.events = []

    def on_log(self, event):
        self.events.append(event)


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("level", ["debug", "info", "warning", "error"])
def test_console_log_delivers_structured_redacted_diagnostic(tmp_path, monkeypatch, enabled, level):
    secret = "fake-console-test-credential"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    session = SessionContext.create(
        AgentDeckConfig(run_dir=str(tmp_path), log_level=None, log_file_levels=[])
    )
    logger, memory = create_memory_logger(session)
    capture = LogCapture()
    console = Console(session=session, logger=logger if enabled else None, spectators=[capture])
    extra = {
        "detail": {"reason": secret},
        "log_context": {"session_id": "caller-controlled"},
        "name": "reserved-python-log-record-field",
    }
    try:
        console.log("diagnostic " + secret, level=level, extra=extra)
        assert len(capture.events) == 1
        event = capture.events[0]
        assert event.data["message"] == "diagnostic [REDACTED]"
        assert event.data["extra"]["detail"] == {"reason": "[REDACTED]"}
        assert extra["detail"] == {"reason": secret}

        if enabled:
            record = next(r for r in memory.records if r.getMessage().startswith("diagnostic "))
            assert record.levelno == getattr(logging, level.upper())
            assert record.getMessage() == event.data["message"]
            assert record.diagnostic_extra == event.data["extra"]
            assert record.log_context["session_id"] == session.session_id
            assert record.name == "agentdeck." + session.session_id
        else:
            assert memory.records == []

        extra["detail"]["reason"] = "mutated after delivery"
        assert event.data["extra"]["detail"] == {"reason": "[REDACTED]"}
        if enabled:
            assert record.diagnostic_extra["detail"] == {"reason": "[REDACTED]"}
    finally:
        console.close()
        logger.close()
