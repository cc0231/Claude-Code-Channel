import json
import logging
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import time as clock_time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackApiError

from daily_digest import DigestScheduler
from digest_sender import generate_digest, load_digest_channel, post_digest, save_digest_channel
from env_file import read_env_file
from literature import PAPER_LIST_INSTRUCTION, Paper, save_pdfs, send_pdfs, split_papers
from session_store import SessionStore
from slack_text import plain_text, split_message

logger = logging.getLogger("bridge")

# ================= Personal Configuration =================
ENV = read_env_file(Path(__file__).resolve().parent / ".env") | os.environ
SLACK_BOT_TOKEN = ENV["SLACK_BOT_TOKEN"]
SLACK_APP_TOKEN = ENV["SLACK_APP_TOKEN"]
OWNER_USER = ENV["SLACK_OWNER_ID"]
ALLOWED_USERS = {OWNER_USER}

REPO_DIR = Path(__file__).resolve().parent
WORKTREE_BASE = REPO_DIR.parent / "claude_worktrees"
HOOK_HOST = "127.0.0.1"
HOOK_PORT = 8765

ALLOWED_TOOLS = "Read,Edit,Write,Glob,Grep,Bash(git status),Bash(git diff:*),Bash(pytest:*)"
STREAM_UPDATE_INTERVAL = 1.5
SESSION_NOT_FOUND = "No conversation found with session ID"
VENV_TOOLS = REPO_DIR / ".venv" / ("Scripts" if os.name == "nt" else "bin")
HOOK_PYTHON = "python" if VENV_TOOLS.exists() else f'"{Path(sys.executable).as_posix()}"'
APPROVAL_HOOK = {
    "type": "command",
    "command": f"{HOOK_PYTHON} {shlex.quote((REPO_DIR / 'hook_guard.py').as_posix())}",
    "timeout": 200,
}
APPROVAL_TOOLS = "Bash|PowerShell|Write|Edit|MultiEdit|NotebookEdit"
APPROVAL_SETTINGS = json.dumps({"hooks": {"PreToolUse": [{"matcher": APPROVAL_TOOLS, "hooks": [APPROVAL_HOOK]}]}})
PLAN_GONE = "该计划已失效（已被新的需求取代或会话已重置），因此没有执行任何修改。请重新发送需求以生成新计划。"
APPROVAL_GONE = "该审批已失效（Bridge 已重启或已超时），命令没有执行。"
ATTACHMENT_NOTE = "⚠️ 我暂时无法读取附件（截图或文件），只能看到文字。请把相关内容粘贴成文字。"
SESSION_FILE = REPO_DIR / "logs" / "sessions.json"
LOG_FILE = REPO_DIR / "logs" / "bridge.log"
PLAN_CHUNK = 2800
HANDLED_SUBTYPES = {None, "file_share", "thread_broadcast"}
CLAUDE_TIMEOUT_SECONDS = int(ENV.get("CLAUDE_TIMEOUT_SECONDS", "900"))

DEFAULT_MODEL = "sonnet"

DIGEST_CHANNEL = ENV.get("DIGEST_CHANNEL", OWNER_USER)
DIGEST_TIME = clock_time.fromisoformat(ENV.get("DIGEST_TIME", "07:00"))
DIGEST_PROMPT_FILE = REPO_DIR / "digest_prompt.md"
DIGEST_STATE_FILE = REPO_DIR / "logs" / "last_digest.txt"
DIGEST_CHANNEL_FILE = REPO_DIR / "logs" / "digest_channel.txt"

LITERATURE_CHANNEL = ENV.get("LITERATURE_CHANNEL", "")
LITERATURE_DIR = Path(ENV.get("LITERATURE_DIR") or Path.home() / "Literature")

REVIEW_CHANNEL = ENV.get("REVIEW_CHANNEL", "#review-opportunity")
REVIEW_PROMPT_FILE = REPO_DIR / "review_prompt.md"
REVIEW_STATE_FILE = REPO_DIR / "logs" / "last_review_calls.txt"

MODEL_ALIASES = {
    "h": "haiku",
    "haiku": "haiku",
    "s": "sonnet",
    "sonnet": "sonnet",
    "o": "opus",
    "opus": "opus",
}

MODEL_FALLBACKS = {
    "opus": ["opus", "sonnet", "haiku"],
    "sonnet": ["sonnet", "haiku"],
    "haiku": ["haiku"],
}

CHANNEL_MODELS = {
    # "C0123456789": "opus",
    # "C0987654321": "haiku",
}

OPUS_PATTERNS = [
    r"架构|重构|设计方案|系统设计|审查|代码评审|深度分析|根因|死锁|并发|性能瓶颈|迁移|跨文件",
    r"\b(architect|architecture|refactor|redesign|root\s*cause|deadlock|race\s*condition|review|migrate|complex\s*bug)\b",
]
WORK_PATTERNS = [
    r"修复|修改|改成|改为|改一下|报错|错误|失败|实现|添加|增加|新增|删除|重写|优化|写个|写一个|运行|执行",
    r"\b(fix|add|implement|change|update|write|create|remove|delete|rename|debug|error|bug|failing|failed|run)\b",
]
HAIKU_PATTERNS = [
    r"有哪些文件|目录结构|查一下|看下|看看|解释|翻译|总结|什么意思|怎么用|在哪定义|列出|状态",
    r"\b(ls|tree|git\s+status|git\s+log|git\s+branch|explain|summarize|translate|list\s+files|ping|test|hi|hello)\b",
]

SKILLS = {
    "review": (
        "opus",
        "请仔细审查当前分支的代码改动（可先查看 git diff），重点排查逻辑漏洞、边界条件、性能隐患和代码风格问题，给出具体修改建议。补充说明：{arg}",
    ),
    "fix": (
        "sonnet",
        "请定位并修复以下问题或报错，先分析根因再给出修改计划：{arg}",
    ),
    "test": (
        "sonnet",
        "请检查当前项目的测试情况，运行相关测试或为最新改动补充单元测试并汇报结果。范围/说明：{arg}",
    ),
    "explain": (
        "haiku",
        "请用简洁清晰的中文解释以下代码、文件或模块的作用和核心逻辑（仅只读分析，不要修改文件）：{arg}",
    ),
    "commit": (
        "haiku",
        "请查看当前 git status 和 git diff，帮我总结改动并生成一条简洁规范的 Conventional Commits 格式 commit message（仅提供建议，不要直接执行 commit）。补充：{arg}",
    ),
}

HELP_TEXT = """*可用快捷键 & Skill 列表*

*本地秒回命令：*
• `!help` / `!cmd` — 显示本帮助菜单
• `!new` — 清空当前 Thread 的 Claude 会话上下文
• `!status` — 查看当前 Thread 的模型、分支和 `git status`
• `!diff` — 查看当前分支的全部改动（包括新文件）
• `!clean` — 删除当前 Thread 对应的 `git worktree` 和分支
• `!digest` — 立即生成文献摘要并发送到当前频道，之后的每日摘要也会发送到这里

*内置 Skill：*
• `!review [说明]` — 用 `opus` 审查当前分支改动
• `!fix [报错/描述]` — 用 `sonnet` 定位并修复问题
• `!test [范围]` — 用 `sonnet` 运行或补充测试
• `!explain [目标]` — 用 `haiku` 只读解释代码或结构
• `!commit` — 用 `haiku` 生成规范的 commit message

*手动指定模型：*
• `!h <内容>` / `!s <内容>` / `!o <内容>` — 强制使用 haiku / sonnet / opus"""
# ===========================================

app = App(token=SLACK_BOT_TOKEN)
sessions = SessionStore(SESSION_FILE)
pending_hooks = {}
hooks_lock = threading.Lock()
thread_locks: dict[str, threading.Lock] = {}
thread_locks_guard = threading.Lock()


def get_thread_lock(thread_ts: str) -> threading.Lock:
    with thread_locks_guard:
        if thread_ts not in thread_locks:
            thread_locks[thread_ts] = threading.Lock()
        return thread_locks[thread_ts]


def select_model(channel: str, text: str) -> tuple[str, str, str]:
    """返回 (model, reason, clean_prompt)"""
    skill_match = re.match(r"^!([a-zA-Z]+)(?:\s+(.*))?$", text, flags=re.DOTALL)
    if skill_match:
        cmd = skill_match.group(1).lower()
        arg = (skill_match.group(2) or "").strip() or "无额外说明"
        if cmd in SKILLS:
            skill_model, template = SKILLS[cmd]
            return skill_model, f"Skill:!{cmd}", template.format(arg=arg)

    match = re.match(r"^!(h|haiku|s|sonnet|o|opus)\s+(.+)$", text, flags=re.IGNORECASE | re.DOTALL)
    if match:
        alias = match.group(1).lower()
        return MODEL_ALIASES[alias], "手动指定", match.group(2).strip()

    if channel in CHANNEL_MODELS:
        return CHANNEL_MODELS[channel], "频道绑定", text

    if any(re.search(p, text, flags=re.IGNORECASE) for p in OPUS_PATTERNS) or (len(text) > 600 and "```" in text):
        return "opus", "内容分类(复杂任务)", text

    needs_work = any(re.search(p, text, flags=re.IGNORECASE) for p in WORK_PATTERNS)
    if len(text) <= 120 and not needs_work and any(re.search(p, text, flags=re.IGNORECASE) for p in HAIKU_PATTERNS):
        return "haiku", "内容分类(轻量查询)", text

    return DEFAULT_MODEL, "默认", text


def run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def thread_folder(thread_ts: str) -> Path:
    return WORKTREE_BASE / f"wt_{thread_ts.replace('.', '_')}"


def thread_branch(thread_ts: str) -> str:
    return f"bot/slack-{thread_ts.replace('.', '_')}"


def describe_changes(folder: Path) -> str:
    main_branch = run_git(["rev-parse", "HEAD"], cwd=REPO_DIR).stdout.strip()
    base = run_git(["merge-base", "HEAD", main_branch], cwd=folder).stdout.strip() or "HEAD"
    changed = run_git(["diff", "--stat", base], cwd=folder).stdout.strip()
    new_files = run_git(["ls-files", "--others", "--exclude-standard"], cwd=folder).stdout.strip()
    parts = [changed, f"新文件：\n{new_files}" if new_files else ""]
    return "\n\n".join(filter(None, parts)) or "(无改动)"


def get_or_create_worktree(thread_ts: str) -> Path:
    WORKTREE_BASE.mkdir(parents=True, exist_ok=True)
    wt_path, branch = thread_folder(thread_ts), thread_branch(thread_ts)

    if not wt_path.exists():
        res = run_git(["worktree", "add", str(wt_path), "-b", branch], cwd=REPO_DIR)
        if res.returncode != 0:
            res2 = run_git(["worktree", "add", str(wt_path), branch], cwd=REPO_DIR)
            if res2.returncode != 0:
                err = (res2.stderr or res.stderr).strip() or "未知 git worktree 错误"
                raise RuntimeError(f"创建 worktree 失败：{err}")
    return wt_path


def handle_local_command(channel: str, thread_ts: str, text: str, say) -> bool:
    cmd = text.strip().lower().split()[0]

    if cmd in {"!help", "!cmd", "!commands"}:
        say(text=HELP_TEXT, thread_ts=thread_ts)
        return True

    if cmd == "!new":
        retire_pending_plan(thread_ts)
        sessions.update(thread_ts, session_id=None)
        say(text="已重置当前 Thread 的 Claude 会话上下文，下一条消息将开启新对话。", thread_ts=thread_ts)
        return True

    if cmd == "!status":
        folder = thread_folder(thread_ts)
        model = sessions.get(thread_ts).get("model", DEFAULT_MODEL)
        if folder.exists():
            gs = run_git(["status", "-s"], cwd=folder).stdout.strip() or "(工作区干净)"
            branch = thread_branch(thread_ts)
            say(text=f"*当前状态*\n• 模型：`{model}`\n• 分支：`{branch}`\n• 改动：\n```{gs[:1500]}```", thread_ts=thread_ts)
        else:
            say(text=f"*当前状态*\n• 模型：`{model}`\n• 尚未创建独立 worktree。", thread_ts=thread_ts)
        return True

    if cmd == "!diff":
        folder = thread_folder(thread_ts)
        if not folder.exists():
            say(text="当前 Thread 还没有对应的 worktree。", thread_ts=thread_ts)
            return True
        say(text=f"*当前改动统计：*\n```{describe_changes(folder)[:2500]}```", thread_ts=thread_ts)
        return True

    if cmd == "!clean":
        with get_thread_lock(thread_ts):
            wt_path, branch = thread_folder(thread_ts), thread_branch(thread_ts)
            msgs = []
            if wt_path.exists():
                r1 = run_git(["worktree", "remove", "--force", str(wt_path)], cwd=REPO_DIR)
                msgs.append("已移除 worktree" if r1.returncode == 0 else f"移除 worktree 失败：{r1.stderr.strip()}")
            r2 = run_git(["branch", "-D", branch], cwd=REPO_DIR)
            if r2.returncode == 0:
                msgs.append(f"已删除分支 `{branch}`")
            retire_pending_plan(thread_ts)
            sessions.remove(thread_ts)
        say(text="；".join(msgs) or "当前没有需要清理的 worktree 或分支。", thread_ts=thread_ts)
        return True

    if cmd == "!digest":
        say(
            text=f"开始手动生成每日文献摘要（模型：`{DEFAULT_MODEL}`），完成后会发送到本频道...",
            thread_ts=thread_ts,
        )

        def _run_digest():
            try:
                send_digest(channel)
                save_digest_channel(DIGEST_CHANNEL_FILE, channel)
                say(
                    text=f"✅ 文献摘要已发送到本频道，之后每天 {DIGEST_TIME:%H:%M} 的摘要也会发送到这里。",
                    thread_ts=thread_ts,
                )
            except Exception as e:
                say(text=f"❌ 生成或发送摘要失败：\n```{str(e)[:1500]}```", thread_ts=thread_ts)

        threading.Thread(target=_run_digest, daemon=True).start()
        return True

    return False


def safe_update_message(channel: str, ts: str, text: str, blocks=None):
    try:
        kwargs = {"channel": channel, "ts": ts, "text": text[:3800]}
        if blocks is not None:
            kwargs["blocks"] = blocks
        app.client.chat_update(**kwargs)
    except Exception:
        logger.exception("chat_update 失败 (%s/%s)", channel, ts)


def post_reply(channel: str, thread_ts: str, msg_ts: str, text: str) -> None:
    first, *rest = split_message(text)
    safe_update_message(channel, msg_ts, first)
    for chunk in rest:
        app.client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=chunk)


def report_crash(channel: str, msg_ts: str, error: Exception) -> None:
    logger.exception("处理失败 (%s/%s)", channel, msg_ts)
    safe_update_message(channel, msg_ts, f"❌ 内部错误，任务已停止：\n```{type(error).__name__}: {str(error)[:1500]}```")


def claude_environment(channel: str, thread_ts: str) -> dict[str, str]:
    env = os.environ.copy()
    env["SLACK_CHANNEL_ID"] = channel
    env["SLACK_THREAD_TS"] = thread_ts
    env["BRIDGE_HOOK_URL"] = f"http://{HOOK_HOST}:{HOOK_PORT}/approve"
    venv = REPO_DIR / ".venv"
    tools = venv / ("Scripts" if os.name == "nt" else "bin")
    if tools.exists():
        env["VIRTUAL_ENV"] = str(venv)
        env["PATH"] = f"{tools}{os.pathsep}{env.get('PATH', '')}"
    return env


def _kill_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    try:
        proc.kill()
    except OSError:
        pass


def _run_claude_once(
    prompt: str,
    cwd: Path,
    channel: str,
    thread_ts: str,
    msg_ts: str,
    model: str,
    session_id: str | None = None,
    plan_only: bool = True,
):

    cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--model", model]
    cmd += ["--settings", APPROVAL_SETTINGS]
    if session_id:
        cmd += ["--resume", session_id]
    if plan_only:
        cmd += ["--permission-mode", "plan"]
    else:
        cmd += ["--allowedTools", ALLOWED_TOOLS]

    with (
        tempfile.TemporaryFile("w+", encoding="utf-8") as prompt_file,
        tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as stderr_file,
    ):
        prompt_file.write(prompt)
        prompt_file.seek(0)
        return _stream_claude(cmd, cwd, channel, thread_ts, msg_ts, model, session_id, prompt_file, stderr_file)


def _stream_claude(cmd, cwd, channel, thread_ts, msg_ts, model, session_id, prompt_file, stderr_file):
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=claude_environment(channel, thread_ts),
        stdin=prompt_file,
        stdout=subprocess.PIPE,
        stderr=stderr_file,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    timed_out = threading.Event()

    def _on_timeout():
        timed_out.set()
        _kill_process_tree(proc)

    timer = threading.Timer(CLAUDE_TIMEOUT_SECONDS, _on_timeout)
    timer.daemon = True
    timer.start()

    final_sid = session_id
    final_result = ""
    chunks = []
    last_update = 0.0

    try:
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue

            etype = event.get("type")
            if event.get("session_id"):
                final_sid = event["session_id"]

            if etype == "assistant":
                contents = event.get("message", {}).get("content", [])
                for block in contents:
                    btype = block.get("type")
                    if btype == "text" and block.get("text"):
                        chunks.append(block["text"])
                    elif btype == "tool_use":
                        tool_name = block.get("name", "tool")
                        chunks.append(f"\n_正在调用 `{tool_name}`..._\n")

                now = time.time()
                if chunks and (now - last_update >= STREAM_UPDATE_INTERVAL):
                    preview = "".join(chunks).replace("[NO_ACTION]", "").strip()
                    if preview:
                        safe_update_message(channel, msg_ts, preview[:2500] + f"\n\n_(模型 `{model}` 生成中...)_")
                        last_update = now

            elif etype == "result":
                final_result = event.get("result", "")

        proc.wait()
        stderr_file.seek(0)
        stderr_text = stderr_file.read().strip()[-3000:]
    finally:
        timer.cancel()

    if timed_out.is_set():
        return False, None, "", f"执行超时（超过 {CLAUDE_TIMEOUT_SECONDS} 秒），已终止进程。", False

    if proc.returncode != 0:
        err = stderr_text or final_result or "未知错误"
        return False, None, "", err, True

    output = final_result or "".join(chunks).strip() or "(无输出)"
    return True, final_sid, output, "", False


def run_claude_with_fallback(
    prompt: str,
    cwd: Path,
    channel: str,
    thread_ts: str,
    msg_ts: str,
    session_id: str | None = None,
    plan_only: bool = True,
    model: str = DEFAULT_MODEL,
):
    """带自动降级与失效会话恢复的流式调用"""
    candidates = MODEL_FALLBACKS.get(model, [model, DEFAULT_MODEL])
    active_sid = session_id
    last_err = ""

    for idx, candidate in enumerate(candidates):
        if idx > 0:
            safe_update_message(
                channel,
                msg_ts,
                f"模型 `{candidates[idx - 1]}` 调用受限或失败，正在自动降级到 `{candidate}` 重试...",
            )
            time.sleep(2)

        ok, sid, output, err, retryable = _run_claude_once(
            prompt=prompt,
            cwd=cwd,
            channel=channel,
            thread_ts=thread_ts,
            msg_ts=msg_ts,
            model=candidate,
            session_id=active_sid,
            plan_only=plan_only,
        )

        if not ok and not plan_only and SESSION_NOT_FOUND in err:
            return (
                None,
                "原会话已失效，Claude 看不到已批准的计划，因此没有执行任何修改。请重新发送需求以生成新计划。",
                candidate,
            )

        if not ok and plan_only and retryable and active_sid and SESSION_NOT_FOUND in err:
            active_sid = None
            safe_update_message(channel, msg_ts, f"原会话已失效，正在开启新会话重试（模型 `{candidate}`）...")
            ok, sid, output, err, retryable = _run_claude_once(
                prompt=prompt,
                cwd=cwd,
                channel=channel,
                thread_ts=thread_ts,
                msg_ts=msg_ts,
                model=candidate,
                session_id=None,
                plan_only=plan_only,
            )

        if ok:
            return sid, output, candidate
        last_err = err
        if not retryable:
            break

    return None, f"执行出错（已尝试 {', '.join(candidates)}）：\n```{last_err}```", model


def plan_button_value(thread_ts: str, plan_msg_ts: str) -> str:
    return f"{thread_ts}:{plan_msg_ts}"


def report_gone_plan(body: dict) -> None:
    thread_ts, _, plan_msg_ts = body["actions"][0]["value"].partition(":")
    info = sessions.get(thread_ts)
    if info.get("plan_msg_ts") == plan_msg_ts and info.get("plan_status") in {"approved", "cancelled", "done"}:
        return
    channel, message = body["channel"]["id"], body["message"]
    kept_blocks = [block for block in message.get("blocks", []) if block.get("type") != "actions"]
    notice = {"type": "section", "text": {"type": "mrkdwn", "text": f"⚠️ {PLAN_GONE}"}}
    safe_update_message(channel, message["ts"], text=PLAN_GONE, blocks=[*kept_blocks, notice])


def show_plan_status(info: dict, text: str, note: str) -> None:
    section = {"type": "section", "text": {"type": "mrkdwn", "text": f"{info['plan_text']}\n\n{note}"}}
    safe_update_message(info["channel"], info["plan_msg_ts"], text=text, blocks=[section])


def retire_pending_plan(thread_ts: str) -> None:
    info = sessions.claim_plan(thread_ts, "superseded")
    if info:
        show_plan_status(info, "计划已失效", "↪️ *已被新的需求取代或会话已重置，未执行*")


def post_plan(channel: str, thread_ts: str, msg_ts: str, plan: str) -> tuple[str, str]:
    *earlier, last = split_message(plan, PLAN_CHUNK)
    if not earlier:
        return msg_ts, last
    safe_update_message(channel, msg_ts, earlier[0])
    for chunk in earlier[1:]:
        app.client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=chunk)
    return app.client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=last)["ts"], last


def handle_user_prompt(channel: str, thread_ts: str, text: str, say):

    if text.startswith("!") and handle_local_command(channel, thread_ts, text, say):
        return

    model, reason, clean_prompt = select_model(channel, text)
    lock = get_thread_lock(thread_ts)
    waiting_notice = "（当前 Thread 有任务运行中，排队等待...）" if lock.locked() else ""

    init_msg = app.client.chat_postMessage(
        channel=channel,
        thread_ts=thread_ts,
        text=f"正在思考（模型：`{model}` · 规则：{reason}）...{waiting_notice}",
    )
    msg_ts = init_msg["ts"]
    try:
        plan_or_answer(channel, thread_ts, msg_ts, clean_prompt, model, reason)
    except Exception as e:
        report_crash(channel, msg_ts, e)


def plan_or_answer(channel: str, thread_ts: str, msg_ts: str, clean_prompt: str, model: str, reason: str) -> None:
    with get_thread_lock(thread_ts):
        retire_pending_plan(thread_ts)
        prev_sid = sessions.get(thread_ts).get("session_id")
        wt_path = get_or_create_worktree(thread_ts)

        plan_prompt = (
            f"{clean_prompt}\n\n"
            "[系统提示：如果用户只是提问、闲聊或只读查看信息，不需要修改任何文件或执行任何命令，"
            "请直接回答并在回复最末尾加上 [NO_ACTION]；如果需要修改代码或执行命令，请列出修改计划，不要加该标记。]"
        )

        sid, plan_output, used_model = run_claude_with_fallback(
            prompt=plan_prompt,
            cwd=wt_path,
            channel=channel,
            thread_ts=thread_ts,
            msg_ts=msg_ts,
            session_id=prev_sid,
            plan_only=True,
            model=model,
        )

        no_action = ("[NO_ACTION]" in plan_output) or (sid is None)
        clean_output = plan_output.replace("[NO_ACTION]", "").strip()
        info = {
            "session_id": sid or prev_sid,
            "worktree": str(wt_path),
            "channel": channel,
            "model": used_model,
            "plan_status": "idle",
        }

        if no_action:
            sessions.put(thread_ts, info)
            post_reply(channel, thread_ts, msg_ts, clean_output)
            return

        plan_title = f"*修改计划（模型 `{used_model}` · {reason} · 分支 `{thread_branch(thread_ts)}`）：*"
        plan_msg_ts, plan_text = post_plan(channel, thread_ts, msg_ts, f"{plan_title}\n{clean_output}")
        info |= {"plan_status": "pending", "plan_msg_ts": plan_msg_ts, "plan_text": plan_text}
        sessions.put(thread_ts, info)

        safe_update_message(
            channel,
            plan_msg_ts,
            text="计划已生成，请确认是否执行",
            blocks=[
                {"type": "section", "text": {"type": "mrkdwn", "text": plan_text}},
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "批准并在分支执行"},
                            "style": "primary",
                            "action_id": "approve_plan",
                            "value": plan_button_value(thread_ts, plan_msg_ts),
                        },
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "取消"},
                            "style": "danger",
                            "action_id": "cancel_plan",
                            "value": plan_button_value(thread_ts, plan_msg_ts),
                        },
                    ],
                },
            ],
        )


@app.event("message")
def on_message(event, say):
    logger.info("收到消息: %s %s（%s 字）", event.get("channel"), event.get("user"), len(event.get("text") or ""))
    if event.get("bot_id") or event.get("subtype") not in HANDLED_SUBTYPES or event.get("user") not in ALLOWED_USERS:
        return

    text = plain_text(event.get("text") or "")
    thread_ts = event.get("thread_ts") or event["ts"]
    if event.get("files"):
        say(text=ATTACHMENT_NOTE, thread_ts=thread_ts)
    if not text:
        return

    threading.Thread(
        target=handle_user_prompt,
        args=(event["channel"], thread_ts, text, say),
        daemon=True,
    ).start()


@app.event("app_mention")
def ignore_app_mention():
    pass


def execute_plan(info: dict, thread_ts: str, exec_msg_ts: str) -> None:
    channel = info["channel"]
    with get_thread_lock(thread_ts):
        if sessions.get(thread_ts).get("plan_msg_ts") != info["plan_msg_ts"]:
            safe_update_message(channel, exec_msg_ts, f"⚠️ {PLAN_GONE}")
            return
        sid, result, used_model = run_claude_with_fallback(
            prompt="已批准上述计划，请直接执行修改并运行必要的检查。",
            cwd=Path(info["worktree"]),
            channel=channel,
            thread_ts=thread_ts,
            msg_ts=exec_msg_ts,
            session_id=info["session_id"],
            plan_only=False,
            model=info["model"],
        )
        sessions.update(thread_ts, session_id=sid or info["session_id"], model=used_model, plan_status="done")
    title = "执行完成" if sid else "执行未完成"
    post_reply(channel, thread_ts, exec_msg_ts, f"*{title}（模型 `{used_model}`）：*\n{result}")


@app.action("approve_plan")
def on_approve_plan(ack, body, say):
    ack()
    if body["user"]["id"] not in ALLOWED_USERS:
        return

    thread_ts, _, plan_msg_ts = body["actions"][0]["value"].partition(":")
    info = sessions.claim_plan(thread_ts, "approved", plan_msg_ts)
    if info is None:
        report_gone_plan(body)
        return
    channel, model = info["channel"], info["model"]
    show_plan_status(info, "已批准执行", "✅ *已批准执行*")

    exec_msg = app.client.chat_postMessage(
        channel=channel,
        thread_ts=thread_ts,
        text=f"开始执行（模型：`{model}`）...",
    )
    exec_msg_ts = exec_msg["ts"]

    def _exec():
        try:
            execute_plan(info, thread_ts, exec_msg_ts)
        except Exception as e:
            report_crash(channel, exec_msg_ts, e)

    threading.Thread(target=_exec, daemon=True).start()


@app.action("cancel_plan")
def on_cancel_plan(ack, body, say):
    ack()
    if body["user"]["id"] not in ALLOWED_USERS:
        return

    thread_ts, _, plan_msg_ts = body["actions"][0]["value"].partition(":")
    info = sessions.claim_plan(thread_ts, "cancelled", plan_msg_ts)
    if info is None:
        report_gone_plan(body)
        return
    show_plan_status(info, "已取消执行", "❌ *已取消执行*")


# ================= PreToolUse Hook Local Decision  =================
@app.action("hook_decision")
def on_hook_decision(ack, body):
    ack()
    if body["user"]["id"] not in ALLOWED_USERS:
        return

    req_id, decision = body["actions"][0]["value"].split(":", 1)
    if req_id not in pending_hooks:
        safe_update_message(body["channel"]["id"], body["message"]["ts"], text=APPROVAL_GONE, blocks=[])
        return
    with hooks_lock:
        entry = pending_hooks.get(req_id)
        if not entry or entry["decided"]:
            return
        entry["decided"] = True
        entry["allowed"] = decision == "allow"
        channel = entry["channel"]
        msg_ts = entry["msg_ts"]
        cmd_preview = entry["cmd_preview"]
        reason = entry["reason"]
        ev = entry["event"]

    status_text = "✅ *已放行执行*" if decision == "allow" else "❌ *已拒绝执行*"
    safe_update_message(
        channel,
        msg_ts,
        text=status_text,
        blocks=[
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*审批：{reason}*\n```{cmd_preview}```\n{status_text}"},
            }
        ],
    )
    ev.set()


class HookHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/approve":
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length))
        req_id = str(uuid.uuid4())[:8]
        ev = threading.Event()
        raw_cmd = str(payload.get("command", ""))
        reason = str(payload.get("reason") or "高危命令")
        cmd_preview = raw_cmd[:2400] + ("\n...(已截断)" if len(raw_cmd) > 2400 else "")

        hook_msg = app.client.chat_postMessage(
            channel=payload["channel"],
            thread_ts=payload["thread_ts"],
            text=f"需要审批：{reason}",
            blocks=[
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"*需要你的批准：{reason}*\n```{cmd_preview}```"},
                },
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "允许执行"},
                            "style": "primary",
                            "action_id": "hook_decision",
                            "value": f"{req_id}:allow",
                        },
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "拒绝"},
                            "style": "danger",
                            "action_id": "hook_decision",
                            "value": f"{req_id}:deny",
                        },
                    ],
                },
            ],
        )

        with hooks_lock:
            pending_hooks[req_id] = {
                "event": ev,
                "allowed": False,
                "decided": False,
                "channel": payload["channel"],
                "msg_ts": hook_msg["ts"],
                "cmd_preview": cmd_preview,
                "reason": reason,
            }

        ev.wait(timeout=180)
        with hooks_lock:
            entry = pending_hooks.pop(req_id, {})
        allowed = entry.get("allowed", False)

        if not entry.get("decided"):
            safe_update_message(
                payload["channel"],
                hook_msg["ts"],
                text="审批已超时自动拒绝",
                blocks=[
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"*审批：{reason}*\n```{cmd_preview}```\n⏱️ *已超时自动拒绝*",
                        },
                    }
                ],
            )

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"allowed": allowed}).encode())

    def log_message(self, format, *args):
        pass


def send_digest(channel: str | None = None):
    channel = channel or load_digest_channel(DIGEST_CHANNEL_FILE, DIGEST_CHANNEL)
    answer = generate_digest(DIGEST_PROMPT_FILE, DEFAULT_MODEL, extra_instruction=PAPER_LIST_INSTRUCTION)
    digest, papers = split_papers(answer)
    post_digest(app.client, channel, digest)
    try:
        share_literature(papers, channel)
    except Exception:
        logger.exception("PDF 保存或发送失败")


def share_literature(papers: list[Paper], digest_channel: str) -> None:
    folder = LITERATURE_DIR / time.strftime("%Y-%m-%d")
    saved, missing = save_pdfs(papers, folder)
    logger.info("已保存 %s 篇 PDF 到 %s，%s 篇没有免费 PDF", len(saved), folder, len(missing))
    if missing:
        titles = "\n".join(f"• {paper.title} — {paper.url}" for paper in missing)
        app.client.chat_postMessage(channel=digest_channel, text=f"以下论文没有可自动下载的免费 PDF：\n{titles}")
    if not saved or not LITERATURE_CHANNEL:
        return
    try:
        send_pdfs(app.client, LITERATURE_CHANNEL, saved)
    except SlackApiError as e:
        logger.exception("PDF 上传失败")
        notify_owner(f"⚠️ {len(saved)} 篇 PDF 已保存到 `{folder}`，但无法发送到 Slack：`{e.response['error']}`")


def send_review_calls():
    calls = generate_digest(REVIEW_PROMPT_FILE, DEFAULT_MODEL)
    post_digest(app.client, REVIEW_CHANNEL, calls, title="Open reviewer calls")


class ApprovalServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def configure_logging() -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log_file = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(), log_file],
    )


def notify_owner(text: str) -> None:
    try:
        app.client.chat_postMessage(channel=OWNER_USER, text=text)
    except Exception:
        logger.exception("私信通知发送失败")


def channel_link(channel: str) -> str:
    if channel.startswith(("U", "D")):
        return "私信"
    return f"<#{channel}>" if channel.startswith(("C", "G")) else channel


def home_view() -> dict:
    digest_channel = load_digest_channel(DIGEST_CHANNEL_FILE, DIGEST_CHANNEL)
    daily = [
        f"*每日消息（{DIGEST_TIME:%H:%M}）*",
        f"• 文献摘要：{channel_link(digest_channel)}",
        f"• 审稿机会：{channel_link(REVIEW_CHANNEL)}",
    ]
    if LITERATURE_CHANNEL:
        daily.append(f"• 文献 PDF：{channel_link(LITERATURE_CHANNEL)}")
    started = f"Bridge 上次启动：{time.strftime('%Y-%m-%d %H:%M')}"
    usage = "在 *Messages* 标签页给我发消息，或在频道里 @我，即可开始。"
    sections = [usage, "\n".join(daily), HELP_TEXT]
    blocks: list[dict] = [{"type": "header", "text": {"type": "plain_text", "text": "Claude Code Helper"}}]
    blocks += [{"type": "section", "text": {"type": "mrkdwn", "text": text}} for text in sections]
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": started}]})
    return {"type": "home", "blocks": blocks}


def publish_home() -> None:
    try:
        app.client.views_publish(user_id=OWNER_USER, view=home_view())
    except (SlackApiError, OSError):
        logger.exception("主页更新失败")


def announce_online(saved_threads: int) -> None:
    text = f"✅ Bridge 已上线（{time.strftime('%Y-%m-%d %H:%M')}），已恢复 {saved_threads} 个 Thread。每日消息时间：{DIGEST_TIME:%H:%M}。"
    notify_owner(text)


def main() -> None:
    configure_logging()
    try:
        approval_server = ApprovalServer((HOOK_HOST, HOOK_PORT), HookHandler)
    except OSError as e:
        logger.error("端口 %s 已被占用，可能已有一个 Bridge 在运行。请先关闭它。(%s)", HOOK_PORT, e)
        sys.exit(1)
    threading.Thread(target=approval_server.serve_forever, daemon=True).start()

    for prompt_file in (DIGEST_PROMPT_FILE, REVIEW_PROMPT_FILE):
        if not prompt_file.exists():
            logger.warning("未找到 %s，对应的每日消息无法运行。", prompt_file)
    saved_threads = sessions.load()
    for send, state_file in ((send_digest, DIGEST_STATE_FILE), (send_review_calls, REVIEW_STATE_FILE)):
        scheduler = DigestScheduler(send, DIGEST_TIME, state_file)
        threading.Thread(target=scheduler.run_forever, daemon=True).start()

    SocketModeHandler(app, SLACK_APP_TOKEN).connect()
    logger.info("Slack <-> Claude Code Bridge 已启动")
    announce_online(saved_threads)
    publish_home()
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    threading.Event().wait()


if __name__ == "__main__":
    main()
