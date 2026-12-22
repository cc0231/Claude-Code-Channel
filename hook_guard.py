import json
import os
import sys
import urllib.request

from approval_rules import approval_reason, describe


def ask_in_slack(hook_url: str, request: dict) -> bool:
    body = json.dumps(request).encode()
    req = urllib.request.Request(hook_url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=185) as resp:
        return bool(json.loads(resp.read().decode()).get("allowed"))


def main() -> int:
    hook_url = os.environ.get("BRIDGE_HOOK_URL")
    channel = os.environ.get("SLACK_CHANNEL_ID")
    thread_ts = os.environ.get("SLACK_THREAD_TS")
    if not hook_url or not channel or not thread_ts:
        return 0

    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    tool_name, tool_input = data["tool_name"], data["tool_input"]
    cwd = data.get("cwd") or os.getcwd()
    reason = approval_reason(tool_name, tool_input, cwd, os.environ.get("CLAUDE_PROJECT_DIR") or cwd)
    if not reason:
        return 0

    request = {
        "command": describe(tool_name, tool_input),
        "reason": reason,
        "channel": channel,
        "thread_ts": thread_ts,
    }
    if ask_in_slack(hook_url, request):
        return 0
    print(
        f"用户在 Slack 中拒绝了该操作（{reason}）。不要换一种方式绕过，请说明情况或改用不需要该操作的方案。", file=sys.stderr
    )
    return 2


def run() -> int:
    try:
        return main()
    except Exception as e:
        print(f"审批检查异常，默认拒绝: {type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(run())
