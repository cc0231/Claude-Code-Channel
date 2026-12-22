import io
import json
from types import SimpleNamespace

import pytest

import hook_guard
from approval_rules import DELETE


@pytest.fixture
def hook(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setenv("BRIDGE_HOOK_URL", "http://bridge")
    monkeypatch.setenv("SLACK_CHANNEL_ID", "C1")
    monkeypatch.setenv("SLACK_THREAD_TS", "1.0")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))

    def run(tool_name="Bash", answer=True, raw=None, **tool_input):
        def ask(url, request):
            asked.append(request)
            if isinstance(answer, Exception):
                raise answer
            return answer

        event = json.dumps({"tool_name": tool_name, "tool_input": tool_input, "cwd": str(tmp_path)})
        monkeypatch.setattr(hook_guard, "ask_in_slack", ask)
        monkeypatch.setattr(hook_guard.sys, "stdin", SimpleNamespace(buffer=io.BytesIO((raw or event).encode())))
        return hook_guard.run()

    run.asked = asked
    return run


def test_deletion_waits_for_the_answer_in_slack(hook):
    assert hook(command="rm a.txt", answer=True) == 0
    assert hook(command="rm a.txt", answer=False) == 2
    assert [(request["command"], request["reason"]) for request in hook.asked] == [("rm a.txt", DELETE)] * 2


def test_harmless_commands_run_without_asking(hook):
    assert hook(command="git status") == 0
    assert hook("Write", file_path="notes.txt") == 0
    assert hook.asked == []


def test_edit_outside_the_folder_shows_the_path(hook):
    assert hook("Write", answer=False, file_path="../other.txt") == 2
    assert hook.asked[0]["command"] == "Write ../other.txt"


def test_problems_block_the_command(hook):
    assert hook(command="rm a.txt", answer=OSError("bridge is down")) == 2
    assert hook(raw="not json") == 2


def test_sessions_outside_the_bridge_are_left_alone(hook, monkeypatch):
    monkeypatch.delenv("BRIDGE_HOOK_URL")
    assert hook(command="rm a.txt") == 0
    assert hook.asked == []
