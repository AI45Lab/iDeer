import json
import subprocess
from pathlib import Path

import pytest

from core import research_chat


THREAD = "00000000-0000-0000-0000-000000000001"
ROUTING_FAILURE = {"type": "turn.failed", "error": {"message": "workspace routing discovery failed"}}


@pytest.fixture
def run_cli(monkeypatch):
    monkeypatch.setattr(research_chat, "codex_executable", lambda: "codex")

    def setup(replies):
        calls = []

        def run(command, *, input, **kwargs):
            calls.append((command, json.loads(input.split("\n\n", 1)[1])))
            status, events, answer = replies[len(calls) - 1]
            Path(command[command.index("-o") + 1]).write_text(answer, encoding="utf-8")
            return subprocess.CompletedProcess(command, status, "\n".join(map(json.dumps, events)), "")

        monkeypatch.setattr(research_chat.subprocess, "run", run)
        return calls

    return setup


def test_routing_failure_retries_from_saved_history(run_cli):
    calls = run_cli([
        (1, [ROUTING_FAILURE], ""),
        (0, [{"type": "thread.started", "thread_id": THREAD}], "回答"),
    ])
    session = research_chat.new_session([])
    session["thread_id"] = "00000000-0000-0000-0000-000000000002"
    session["messages"] = [{"role": "assistant", "content": "历史回答"}]

    assert research_chat.ask_codex("继续", session, []) == ("回答", THREAD)
    assert "resume" in calls[0][0]
    assert "resume" not in calls[1][0]
    assert calls[1][1]["prior_messages"] == session["messages"]


def test_repeated_routing_failure_reports_cause(run_cli):
    calls = run_cli([(1, [ROUTING_FAILURE], "")] * 2)

    with pytest.raises(RuntimeError, match="workspace routing discovery failed"):
        research_chat.ask_codex("问题", research_chat.new_session([]), [])
    assert len(calls) == 2


def test_cli_failure_reports_turn_error_without_retrying(run_cli):
    calls = run_cli([(1, [{"type": "turn.failed", "error": {"message": "context length exceeded"}}], "")])

    with pytest.raises(RuntimeError, match="context length exceeded"):
        research_chat.ask_codex("问题", research_chat.new_session([]), [])
    assert len(calls) == 1
