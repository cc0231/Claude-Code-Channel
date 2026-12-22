import json
import subprocess
from pathlib import Path

from daily_digest import split_markdown

DIGEST_TOOLS = "WebSearch,WebFetch"
DIGEST_TIMEOUT_SECONDS = 45 * 60


def digest_command(model: str) -> list[str]:
    return [
        "claude",
        "-p",
        "--output-format",
        "json",
        "--model",
        model,
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--permission-mode",
        "dontAsk",
        "--tools",
        DIGEST_TOOLS,
        "--allowedTools",
        DIGEST_TOOLS,
    ]


def generate_digest(prompt_file: Path, model: str, run=subprocess.run, extra_instruction: str = "") -> str:
    completed = run(
        digest_command(model),
        input=prompt_file.read_text(encoding="utf-8") + extra_instruction,
        cwd=prompt_file.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=DIGEST_TIMEOUT_SECONDS,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"claude exited with {completed.returncode}: {(completed.stderr or completed.stdout)[-1000:]}")
    try:
        reply = json.loads(completed.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"claude returned invalid JSON ({e}): {completed.stdout[:1000]}") from e
    if not isinstance(reply, dict):
        raise RuntimeError(f"claude returned unexpected payload: {str(reply)[:1000]}")
    digest = (reply.get("result") or "").strip()
    if reply.get("is_error") or not digest:
        raise RuntimeError(f"claude returned no digest: {digest[:1000]}")
    return digest


def load_digest_channel(channel_file: Path, default: str) -> str:
    if not channel_file.exists():
        return default
    return channel_file.read_text(encoding="utf-8").strip() or default


def save_digest_channel(channel_file: Path, channel: str) -> None:
    channel_file.parent.mkdir(parents=True, exist_ok=True)
    channel_file.write_text(channel, encoding="utf-8")


def post_digest(client, channel: str, digest: str, title: str = "Daily literature digest") -> None:
    for chunk in split_markdown(digest):
        client.chat_postMessage(
            channel=channel,
            text=title,
            blocks=[{"type": "markdown", "text": chunk}],
            unfurl_links=False,
            unfurl_media=False,
        )
