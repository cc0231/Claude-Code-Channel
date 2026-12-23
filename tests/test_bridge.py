import importlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import slack_bolt
from slack_sdk.errors import SlackApiError

GONE = "No conversation found with session ID: old"
LIMIT = "You've hit your session limit"


class FakeApp:
    def __init__(self, **options):
        self.client = None

    def event(self, name):
        return lambda handler: handler

    action = event


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "bot")
    monkeypatch.setenv("SLACK_APP_TOKEN", "app")
    monkeypatch.setenv("SLACK_OWNER_ID", "U_OWNER")
    monkeypatch.setattr(slack_bolt, "App", FakeApp)
    monkeypatch.delitem(sys.modules, "bridge", raising=False)
    module = importlib.import_module("bridge")
    monkeypatch.setattr(module, "safe_update_message", lambda *args, **options: None)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    module.sessions.path = tmp_path / "sessions.json"
    monkeypatch.setattr(module, "LITERATURE_DIR", tmp_path / "literature")
    yield module
    sys.modules.pop("bridge", None)


def run_with_replies(bridge, monkeypatch, replies, plan_only):
    calls = []

    def fake_run(**call):
        calls.append((call["model"], call["session_id"]))
        return replies[len(calls) - 1]

    monkeypatch.setattr(bridge, "_run_claude_once", fake_run)
    result = bridge.run_claude_with_fallback("go", ".", "C1", "1.0", "1.0", "old", plan_only, "sonnet")
    return result, calls


def test_lost_session_stops_an_approved_plan(bridge, monkeypatch):
    (sid, message, _), calls = run_with_replies(bridge, monkeypatch, [(False, None, "", GONE, True)], plan_only=False)
    assert sid is None
    assert "重新发送需求" in message
    assert calls == [("sonnet", "old")]


def test_lost_session_restarts_while_planning(bridge, monkeypatch):
    replies = [(False, None, "", GONE, True), (True, "new", "plan", "", False)]
    result, calls = run_with_replies(bridge, monkeypatch, replies, plan_only=True)
    assert result == ("new", "plan", "sonnet")
    assert calls == [("sonnet", "old"), ("sonnet", None)]


def test_usage_limit_during_execution_keeps_the_session(bridge, monkeypatch):
    replies = [(False, None, "", "session limit reached", True), (True, "old", "done", "", False)]
    result, calls = run_with_replies(bridge, monkeypatch, replies, plan_only=False)
    assert result == ("old", "done", "haiku")
    assert calls == [("sonnet", "old"), ("haiku", "old")]


class InlineThread:
    def __init__(self, target, daemon):
        self.start = target


@pytest.fixture
def posted(bridge, monkeypatch, tmp_path):
    channels = []
    monkeypatch.setattr(bridge.threading, "Thread", InlineThread)
    monkeypatch.setattr(bridge, "DIGEST_CHANNEL", "U1")
    monkeypatch.setattr(bridge, "DIGEST_CHANNEL_FILE", tmp_path / "digest_channel.txt")
    monkeypatch.setattr(bridge, "generate_digest", lambda prompt_file, model, **options: "digest")
    monkeypatch.setattr(bridge, "post_digest", lambda client, channel, digest: channels.append(channel))
    return channels


def test_digest_command_posts_in_its_channel_and_moves_the_daily_digest(bridge, posted):
    bridge.send_digest()
    bridge.handle_local_command("C9", "1.0", "!digest", lambda **message: None)
    bridge.send_digest()
    assert posted == ["U1", "C9", "C9"]


def test_failed_digest_command_does_not_move_the_daily_digest(bridge, posted, monkeypatch):
    def refuse(client, channel, digest):
        raise RuntimeError("not_in_channel")

    monkeypatch.setattr(bridge, "post_digest", refuse)
    bridge.handle_local_command("C9", "1.0", "!digest", lambda **message: None)
    assert not bridge.DIGEST_CHANNEL_FILE.exists()


def test_review_calls_use_their_own_prompt_and_channel(bridge, monkeypatch, tmp_path):
    channel_file = tmp_path / "digest_channel.txt"
    channel_file.write_text("C9", encoding="utf-8")
    sent = []
    monkeypatch.setattr(bridge, "DIGEST_CHANNEL_FILE", channel_file)
    monkeypatch.setattr(bridge, "REVIEW_CHANNEL", "#reviews")
    monkeypatch.setattr(bridge, "generate_digest", lambda prompt_file, model, **options: prompt_file.name)
    monkeypatch.setattr(bridge, "post_digest", lambda client, channel, text, **options: sent.append((channel, text)))
    bridge.send_review_calls()
    bridge.send_digest()
    assert sent == [("#reviews", "review_prompt.md"), ("C9", "digest_prompt.md")]


class RecordingClient:
    def __init__(self):
        self.posts = []

    def chat_postMessage(self, **message):
        self.posts.append(message)
        return {"ts": f"m{len(self.posts)}"}


class PlanThread:
    def __init__(self, bridge, monkeypatch):
        self.bridge = bridge
        self.updates = {}
        self.runs = []
        self.while_planning = {}
        bridge.app.client = RecordingClient()
        monkeypatch.setattr(bridge.threading, "Thread", InlineThread)
        monkeypatch.setattr(bridge, "get_or_create_worktree", lambda thread_ts: "folder")
        monkeypatch.setattr(bridge, "safe_update_message", self.update)
        monkeypatch.setattr(bridge, "run_claude_with_fallback", self.run)

    def update(self, channel, ts, text, blocks=None):
        self.updates[ts] = (text, blocks)

    def run(self, prompt, plan_only, model, **options):
        name = prompt.split()[0] if plan_only else "approved"
        self.runs.append(name)
        self.while_planning.pop(name, lambda: None)()
        return "session", f"plan {name}", model

    def request(self, text):
        self.bridge.handle_user_prompt("C1", "1.0", text, None)
        return next(
            (
                element["value"]
                for block in list(self.updates.values())[-1][1]
                for element in block.get("elements", [])
                if element["action_id"] == "approve_plan"
            ),
            None,
        )

    def click(self, handler, value, message_ts):
        body = {
            "user": {"id": self.bridge.OWNER_USER},
            "channel": {"id": "C1"},
            "message": {"ts": message_ts, "blocks": [{"type": "section"}, {"type": "actions"}]},
            "actions": [{"value": value}],
        }
        handler(lambda: None, body, None)


@pytest.fixture
def plans(bridge, monkeypatch):
    return PlanThread(bridge, monkeypatch)


def test_approving_the_current_plan_runs_it_once(bridge, plans):
    button = plans.request("first change")
    plans.click(bridge.on_approve_plan, button, "m1")
    plans.click(bridge.on_approve_plan, button, "m1")
    assert plans.runs == ["first", "approved"]


def test_an_older_plan_button_does_not_run_the_newer_plan(bridge, plans):
    old_button = plans.request("first change")
    new_button = plans.request("second change")
    plans.click(bridge.on_approve_plan, old_button, "m1")
    assert plans.runs == ["first", "second"]
    assert plans.updates["m1"][0] == bridge.PLAN_GONE
    assert all(block["type"] != "actions" for block in plans.updates["m1"][1])
    plans.click(bridge.on_approve_plan, new_button, "m2")
    assert plans.runs == ["first", "second", "approved"]


def test_approving_a_plan_while_a_newer_one_is_written_runs_neither(bridge, plans):
    old_button = plans.request("first change")
    plans.while_planning["second"] = lambda: plans.click(bridge.on_approve_plan, old_button, "m1")
    new_button = plans.request("second change")
    assert plans.runs == ["first", "second"]
    plans.click(bridge.on_approve_plan, new_button, "m2")
    assert plans.runs == ["first", "second", "approved"]


def test_buttons_of_forgotten_plans_explain_that_nothing_ran(bridge, plans):
    for handler in (bridge.on_approve_plan, bridge.on_cancel_plan):
        plans.click(handler, "1.0:m9", "m9")
        assert plans.updates.pop("m9")[0] == bridge.PLAN_GONE
    assert plans.runs == []


def test_claude_always_runs_with_the_approval_settings(bridge, monkeypatch):
    commands = []

    def refuse(command, **options):
        commands.append(command)
        raise OSError

    monkeypatch.setattr(bridge.subprocess, "Popen", refuse)
    for plan_only in (True, False):
        with pytest.raises(OSError):
            bridge._run_claude_once("go", ".", "C1", "1.0", "1.0", "sonnet", plan_only=plan_only)
    settings = [command[command.index("--settings") + 1] for command in commands]
    assert settings == [bridge.APPROVAL_SETTINGS] * 2


def test_approval_command_can_always_start(bridge):
    python, hook = shlex.split(bridge.APPROVAL_HOOK["command"])
    assert python == "python" if bridge.VENV_TOOLS.exists() else Path(python) == Path(sys.executable)
    assert Path(hook) == bridge.REPO_DIR / "hook_guard.py"
    assert Path(hook).exists()


def test_saved_approval_rule_matches_the_bridge_so_claude_asks_once(bridge):
    settings = json.loads((bridge.REPO_DIR / ".claude" / "settings.json").read_text(encoding="utf-8"))
    groups = settings.get("hooks", {}).get("PreToolUse", [])
    hook = (bridge.REPO_DIR / "hook_guard.py").as_posix()
    saved = [entry["command"] for group in groups for entry in group["hooks"] if hook in entry["command"]]
    assert saved in ([], [bridge.APPROVAL_HOOK["command"]])


def test_usage_limit_while_planning_keeps_the_conversation(bridge, monkeypatch):
    replies = [(False, None, "", LIMIT, True)] * 2
    _, calls = run_with_replies(bridge, monkeypatch, replies, plan_only=True)
    assert calls == [("sonnet", "old"), ("haiku", "old")]


def test_failed_request_keeps_the_conversation(bridge, plans, monkeypatch):
    bridge.sessions.put("1.0", {"session_id": "old"})
    monkeypatch.setattr(bridge, "run_claude_with_fallback", lambda **options: (None, LIMIT, "haiku"))
    bridge.handle_user_prompt("C1", "1.0", "a question", None)
    assert bridge.sessions.get("1.0")["session_id"] == "old"


def test_double_click_does_not_hide_the_approval(bridge, plans):
    button = plans.request("first change")
    plans.click(bridge.on_approve_plan, button, "m1")
    shown = plans.updates["m1"]
    plans.click(bridge.on_approve_plan, button, "m1")
    assert plans.updates["m1"] == shown


def test_new_conversation_retires_the_waiting_plan(bridge, plans):
    button = plans.request("first change")
    bridge.handle_local_command("C1", "1.0", "!new", lambda **message: None)
    plans.click(bridge.on_approve_plan, button, "m1")
    assert plans.runs == ["first"]
    assert bridge.sessions.get("1.0")["session_id"] is None


def test_plan_can_be_approved_after_a_restart(bridge, plans):
    button = plans.request("first change")
    bridge.sessions.threads = {}
    assert bridge.sessions.load() == 1
    plans.click(bridge.on_approve_plan, button, "m1")
    assert plans.runs == ["first", "approved"]


def test_long_plan_is_shown_in_full_with_buttons_at_the_end(bridge, plans, monkeypatch):
    plan = "\n".join(f"step {number} " + "x" * 80 for number in range(100))
    monkeypatch.setattr(bridge, "run_claude_with_fallback", lambda **options: ("session", plan, "sonnet"))
    bridge.handle_user_prompt("C1", "1.0", "big change", None)
    posts = [message["text"] for message in bridge.app.client.posts[1:]]
    shown = plans.updates["m1"][0] + "".join(posts)
    assert all(f"step {number} " in shown for number in range(100))
    last = f"m{len(bridge.app.client.posts)}"
    assert plans.updates[last][1][-1]["type"] == "actions"
    assert bridge.sessions.get("1.0")["plan_msg_ts"] == last


def test_long_answer_is_split_instead_of_cut(bridge, plans, monkeypatch):
    answer = "\n".join(f"line {number}" for number in range(2000))
    monkeypatch.setattr(bridge, "run_claude_with_fallback", lambda **options: ("s", answer + "[NO_ACTION]", "sonnet"))
    bridge.handle_user_prompt("C1", "1.0", "question", None)
    shown = [plans.updates["m1"][0], *(message["text"] for message in bridge.app.client.posts[1:])]
    assert "\n".join(shown) == answer


def test_crashes_are_reported_in_slack(bridge, plans, monkeypatch):
    def crash(**options):
        raise FileNotFoundError("claude")

    button = plans.request("first change")
    monkeypatch.setattr(bridge, "run_claude_with_fallback", crash)
    plans.click(bridge.on_approve_plan, button, "m1")
    assert "FileNotFoundError" in plans.updates["m2"][0]
    bridge.handle_user_prompt("C1", "2.0", "question", None)
    assert "FileNotFoundError" in plans.updates["m3"][0]


@pytest.fixture
def received(bridge, monkeypatch):
    prompts, notes = [], []

    class ArgumentThread(InlineThread):
        def __init__(self, target, daemon, args=()):
            self.start = lambda: target(*args)

    monkeypatch.setattr(bridge.threading, "Thread", ArgumentThread)
    monkeypatch.setattr(bridge, "handle_user_prompt", lambda channel, thread_ts, text, say: prompts.append(text))

    def send(**event):
        bridge.on_message(
            {"channel": "C1", "user": bridge.OWNER_USER, "ts": "1.0", **event}, lambda **note: notes.append(note)
        )
        return prompts, notes

    return send


def test_messages_with_files_are_answered(bridge, received):
    prompts, notes = received(text="what is a &lt; b?", subtype="file_share", files=[{}])
    assert prompts == ["what is a < b?"]
    assert notes[0]["text"] == bridge.ATTACHMENT_NOTE
    prompts, notes = received(text="", subtype="file_share", files=[{}])
    assert len(prompts) == 1
    assert len(notes) == 2


def test_replies_also_sent_to_the_channel_are_answered(received):
    assert received(text="hello", subtype="thread_broadcast")[0] == ["hello"]


@pytest.mark.parametrize(
    "event", [{"subtype": "message_changed"}, {"bot_id": "B1"}, {"user": "U_OTHER"}, {"subtype": "channel_join"}]
)
def test_other_messages_are_ignored(received, event):
    assert received(**{"text": "hello", **event}) == ([], [])


@pytest.mark.parametrize(
    ("text", "model"),
    [
        ("fix the failing test in bridge.py", "sonnet"),
        ("帮我看看为什么报错并修复", "sonnet"),
        ("看看目录结构", "haiku"),
        ("explain this file", "haiku"),
        ("refactor and fix the scheduler", "opus"),
    ],
)
def test_model_choice(bridge, text, model):
    assert bridge.select_model("C1", text)[0] == model


def fake_claude(bridge, monkeypatch, tmp_path, script):
    path = tmp_path / "fake_claude.py"
    path.write_text(script, encoding="utf-8")
    real_popen = subprocess.Popen
    monkeypatch.setattr(
        bridge.subprocess,
        "Popen",
        lambda command, **options: real_popen([sys.executable, "-X", "utf8", str(path)], **options),
    )


@pytest.mark.parametrize("prompt", ["- starts with a dash", "长" * 40000])
def test_any_message_reaches_claude_unchanged(bridge, monkeypatch, tmp_path, prompt):
    script = "import json, sys\nprint(json.dumps({'type': 'result', 'session_id': 's', 'result': sys.stdin.read()}))"
    fake_claude(bridge, monkeypatch, tmp_path, script)
    assert bridge._run_claude_once(prompt, tmp_path, "C1", "1.0", "1.0", "sonnet") == (True, "s", prompt, "", False)


def test_many_warnings_do_not_block_claude(bridge, monkeypatch, tmp_path):
    monkeypatch.setattr(bridge, "CLAUDE_TIMEOUT_SECONDS", 20)
    fake_claude(bridge, monkeypatch, tmp_path, "import sys\nsys.stderr.write('warning ' * 100000 + 'the end')\nsys.exit(1)")
    ok, _, _, error, retryable = bridge._run_claude_once("go", tmp_path, "C1", "1.0", "1.0", "sonnet")
    assert (ok, retryable) == (False, True)
    assert error.endswith("the end")
    assert len(error) <= 3000


def test_diff_shows_edits_commits_and_new_files(bridge, monkeypatch, tmp_path):
    def git(*args, cwd):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args], cwd=cwd, check=True, capture_output=True
        )

    main, folder = tmp_path / "main", tmp_path / "thread"
    main.mkdir()
    git("init", "-q", cwd=main)
    for name in ("edited.txt", "committed.txt"):
        (main / name).write_text("old\n", encoding="utf-8")
    git("add", ".", cwd=main)
    git("commit", "-qm", "start", cwd=main)
    git("worktree", "add", "-q", str(folder), "-b", "thread", cwd=main)
    monkeypatch.setattr(bridge, "REPO_DIR", main)
    assert bridge.describe_changes(folder) == "(无改动)"
    (folder / "committed.txt").write_text("new\n", encoding="utf-8")
    git("commit", "-qam", "change", cwd=folder)
    (folder / "edited.txt").write_text("new\n", encoding="utf-8")
    (folder / "brand_new.txt").write_text("new\n", encoding="utf-8")
    changes = bridge.describe_changes(folder)
    assert all(name in changes for name in ("edited.txt", "committed.txt", "brand_new.txt"))


def test_a_second_bridge_cannot_use_the_same_port(bridge):
    first = bridge.ApprovalServer(("127.0.0.1", 0), bridge.HookHandler)
    try:
        with pytest.raises(OSError):
            bridge.ApprovalServer(("127.0.0.1", first.server_port), bridge.HookHandler)
    finally:
        first.server_close()


def test_project_tools_are_available_to_claude(bridge, monkeypatch, tmp_path):
    tools = tmp_path / ".venv" / ("Scripts" if bridge.os.name == "nt" else "bin")
    tools.mkdir(parents=True)
    monkeypatch.setattr(bridge, "REPO_DIR", tmp_path)
    environment = bridge.claude_environment("C1", "1.0")
    assert Path(environment["PATH"].split(bridge.os.pathsep)[0]) == tools


@pytest.fixture
def shared(bridge, monkeypatch):
    sent, posts = [], []
    answer = 'New papers\nPAPERS_JSON: [{"title": "A", "url": "https://arxiv.org/abs/1"}, {"title": "B", "url": "https://b.org/10.1/b"}]'
    bridge.app.client = RecordingClient()
    monkeypatch.setattr(bridge, "LITERATURE_CHANNEL", "C_PDF")
    monkeypatch.setattr(bridge, "generate_digest", lambda prompt_file, model, **options: answer)
    monkeypatch.setattr(bridge, "post_digest", lambda client, channel, text: posts.append((channel, text)))
    monkeypatch.setattr(bridge, "save_pdfs", lambda papers, folder: ([folder / "A.pdf"], papers[1:]))
    monkeypatch.setattr(
        bridge, "send_pdfs", lambda client, channel, paths: sent.append((channel, [path.name for path in paths]))
    )
    return sent, posts


def test_digest_papers_are_sent_as_pdfs(bridge, shared):
    sent, posts = shared
    bridge.send_digest("C1")
    assert posts == [("C1", "New papers")]
    assert sent == [("C_PDF", ["A.pdf"])]
    assert "https://b.org/10.1/b" in bridge.app.client.posts[0]["text"]


def test_pdf_problems_do_not_repeat_the_digest(bridge, shared, monkeypatch):
    def refuse(client, channel, paths):
        raise bridge.SlackApiError("no", {"error": "missing_scope"})

    monkeypatch.setattr(bridge, "send_pdfs", refuse)
    bridge.send_digest("C1")
    assert bridge.app.client.posts[-1]["channel"] == bridge.OWNER_USER
    assert "missing_scope" in bridge.app.client.posts[-1]["text"]
    monkeypatch.setattr(bridge, "save_pdfs", lambda papers, folder: 1 / 0)
    bridge.send_digest("C1")
    assert len(shared[1]) == 2


class HomeClient:
    def __init__(self, error=None):
        self.error = error
        self.published = []

    def views_publish(self, user_id, view):
        if self.error:
            raise self.error
        self.published.append((user_id, view))


def test_home_tab_shows_channels_and_commands_to_the_owner(bridge, monkeypatch, tmp_path):
    monkeypatch.setattr(bridge, "DIGEST_CHANNEL_FILE", tmp_path / "digest_channel.txt")
    monkeypatch.setattr(bridge, "DIGEST_CHANNEL", "U_OWNER")
    monkeypatch.setattr(bridge, "REVIEW_CHANNEL", "#reviews")
    monkeypatch.setattr(bridge, "LITERATURE_CHANNEL", "C_PDF")
    bridge.app.client = HomeClient()
    bridge.publish_home()
    [(user, view)] = bridge.app.client.published
    texts = [block["text"]["text"] for block in view["blocks"] if block["type"] == "section"]
    assert user == bridge.OWNER_USER
    assert view["type"] == "home"
    assert "私信" in texts[1]
    assert "#reviews" in texts[1]
    assert "<#C_PDF>" in texts[1]
    assert texts[2] == bridge.HELP_TEXT
    assert all(len(text) <= 3000 for text in texts)


def test_home_tab_failure_does_not_stop_the_bridge(bridge):
    bridge.app.client = HomeClient(SlackApiError("not_enabled", {"error": "not_enabled"}))
    bridge.publish_home()
    assert bridge.app.client.published == []
