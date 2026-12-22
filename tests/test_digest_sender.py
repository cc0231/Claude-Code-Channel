import json
from subprocess import CompletedProcess

import pytest

from digest_sender import (
    DIGEST_TOOLS,
    digest_command,
    generate_digest,
    load_digest_channel,
    post_digest,
    save_digest_channel,
)


class FakeClient:
    def __init__(self):
        self.messages = []

    def chat_postMessage(self, **message):
        self.messages.append(message)


@pytest.fixture
def prompt_file(tmp_path):
    path = tmp_path / "digest_prompt.md"
    path.write_text("find papers", encoding="utf-8")
    return path


def fake_run(returncode=0, stdout="", stderr=""):
    def run(command, **options):
        assert options["input"] == "find papers"
        return CompletedProcess(command, returncode, stdout, stderr)

    return run


def test_command_only_exposes_web_tools():
    command = digest_command("sonnet")
    assert command[command.index("--tools") + 1] == DIGEST_TOOLS == "WebSearch,WebFetch"
    assert "--restricted" in command
    assert "--strict-mcp-config" in command


def test_returns_the_result_text(prompt_file):
    run = fake_run(stdout=json.dumps({"is_error": False, "result": " **Top pick** \n"}))
    assert generate_digest(prompt_file, "sonnet", run) == "**Top pick**"


@pytest.mark.parametrize(
    "outcome",
    [
        {"returncode": 1, "stderr": "rate limited"},
        {"stdout": json.dumps({"is_error": True, "result": "usage limit"})},
        {"stdout": json.dumps({"is_error": False, "result": ""})},
    ],
)
def test_failures_raise_so_the_scheduler_retries(prompt_file, outcome):
    with pytest.raises(RuntimeError):
        generate_digest(prompt_file, "sonnet", fake_run(**outcome))


def test_posts_each_chunk_as_a_markdown_block():
    client = FakeClient()
    post_digest(client, "U1", "a" * 9000 + "\n\n" + "b" * 9000)
    assert [message["channel"] for message in client.messages] == ["U1", "U1"]
    assert [message["blocks"][0]["text"] for message in client.messages] == ["a" * 9000, "b" * 9000]


def test_notification_title_names_the_message():
    client = FakeClient()
    post_digest(client, "C1", "papers")
    post_digest(client, "C1", "calls", title="Open reviewer calls")
    assert [message["text"] for message in client.messages] == ["Daily literature digest", "Open reviewer calls"]


def test_digest_channel_uses_default_until_one_is_saved(tmp_path):
    channel_file = tmp_path / "logs" / "digest_channel.txt"
    assert load_digest_channel(channel_file, "U1") == "U1"
    save_digest_channel(channel_file, "C1")
    assert load_digest_channel(channel_file, "U1") == "C1"
