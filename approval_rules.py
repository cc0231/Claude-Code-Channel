import os
import re
import shlex
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import pairwise

DELETE = "删除文件"
OUTSIDE = "修改该 Thread 文件夹以外的内容"
SETTINGS = "修改 Claude 的审批设置"
GIT = "执行 git push 或 git reset"
DOWNLOAD = "安装/卸载软件或下载文件"
ADMIN = "使用管理员权限或格式化磁盘"
UNREADABLE = "无法自动检查该命令"

EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}

MAX_DEPTH = 6
MAX_SCRIPT_BYTES = 500_000
OPERATORS = set(";&|()<>\n")
SEPARATORS = set(";|()\n")
NULL_TARGETS = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "nul", "$null", "-", ""}

KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"}
WRAPPERS = {"command", "exec", "nohup", "env", "builtin", "timeout", "nice", "stdbuf", "winpty", "start"}
RUNNERS = {"uv", "poetry", "pipenv", "hatch", "pdm"}
XARGS_VALUE_FLAGS = {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "-j"}
CHANGE_DIRECTORY = {"cd", "pushd", "chdir", "set-location", "sl"}

DELETE_COMMANDS = {"rm", "rmdir", "rd", "del", "erase", "unlink", "shred", "remove-item", "ri", "trash", "clear-recyclebin"}
ADMIN_COMMANDS = {"sudo", "doas", "runas", "gsudo", "format-volume", "diskpart", "mkfs"}
DOWNLOAD_COMMANDS = {
    "curl",
    "wget",
    "aria2c",
    "iwr",
    "irm",
    "invoke-webrequest",
    "invoke-restmethod",
    "start-bitstransfer",
    "npx",
    "uvx",
    "bunx",
}
INSTALLERS = {
    "pip",
    "pip3",
    "pipx",
    "uv",
    "poetry",
    "npm",
    "pnpm",
    "yarn",
    "bun",
    "conda",
    "mamba",
    "winget",
    "choco",
    "scoop",
    "apt",
    "apt-get",
    "brew",
    "cargo",
    "gem",
    "go",
    "install-module",
    "install-package",
}
INSTALL_ACTIONS = {"install", "i", "add", "ci", "download", "get", "uninstall", "remove", "upgrade", "update", "sync"}
REMOTE_COMMANDS = {"ssh", "scp", "sftp", "ftp", "plink", "pscp"}
READ_ONLY_GH_ACTIONS = {"view", "list", "status", "diff", "checks", "search"}
READ_ONLY_GIT = {
    "blame",
    "cat-file",
    "describe",
    "diff",
    "grep",
    "help",
    "log",
    "ls-files",
    "ls-tree",
    "rev-list",
    "rev-parse",
    "shortlog",
    "show",
    "status",
}

WRITE_LAST = {"cp", "copy", "copy-item", "install", "ln", "rsync"}
WRITE_ALL = {
    "mv",
    "move",
    "move-item",
    "ren",
    "rename-item",
    "mkdir",
    "md",
    "touch",
    "tee",
    "tee-object",
    "truncate",
    "chmod",
    "chown",
    "set-content",
    "add-content",
    "clear-content",
    "out-file",
    "new-item",
}
POSIX_SHELLS = {"bash", "sh", "zsh", "dash"}
POWERSHELLS = {"powershell", "pwsh"}
PYTHON = re.compile(r"^(python|py|pythonw)[\d.]*$")
OTHER_INTERPRETERS = {"node", "perl", "ruby", "rscript", "deno"}

ASSIGNMENT = re.compile(r"^\$?([A-Za-z_]\w*)=(.*)$", re.DOTALL)
VARIABLE = re.compile(r"\$(?:env:)?(?:\{(\w+)\}|(\w+))", re.IGNORECASE)
HEREDOC = re.compile(
    r"(?<!<)<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1([^\n]*)\n(.*?)^[ \t]*\2[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
COMMENT = re.compile(r"(^|[ \t;])#[^\n]*", re.MULTILINE)
DRIVE_PATH = re.compile(r"^/([A-Za-z])(/|$)")

DELETE_CODE = re.compile(
    r"\bos\.(remove|rmdir|removedirs)\b|\brmtree\b|\bunlink(Sync)?\b|\brm(dir)?Sync\b|\.rmdir\s*\("
    r"|\bsend2trash\b|\bfs(\.promises)?\.rm(dir)?\b|\bFile\.delete\b|\bFileUtils\.rm|\]::Delete\b"
    r"|\bfrom\s+os\s+import\b[^\n]*\b(remove|rmdir|removedirs)\b"
)
DOWNLOAD_CODE = re.compile(
    r"\burlopen\b|\burlretrieve\b|\brequests\.(get|post|put|patch|delete|request|Session)\b|\bhttpx\.|\baiohttp\b"
)
SHELL_CODE = re.compile(r"\bos\.(system|popen)\b|\bsubprocess\b|\bPopen\b|\bchild_process\b|\bsystem\s*\(")
SHELL_CODE_RISKS = (
    (DELETE, re.compile(r"(?<![\w.-])(rm|rmdir|remove-item)(?![\w-])|[\"'](del|rd|erase)\b", re.IGNORECASE)),
    (GIT, re.compile(r"\bgit\b.{0,40}\b(push|reset)\b", re.DOTALL)),
    (DOWNLOAD, re.compile(r"\b(curl|wget)\b|\b(pip|npm)\b.{0,20}\binstall\b", re.DOTALL)),
)
WRITE_CODE = re.compile(
    r"\bopen\s*\([^\n]*[\"'][rbt]*[wax+][rbt+]*[\"']|\bwrite_(text|bytes)\b|\bmkdir\b|\bmakedirs\b|\btouch\s*\("
    r"|\bcopy(file|tree|2)?\s*\(|\bshutil\.move\b|\bos\.(rename|replace)\b|\.rename\s*\(|\bsavefig\b|\.save\s*\("
    r"|\bto_(csv|excel|json|parquet|pickle)\b|\b(write|append)File(Sync)?\b|\bFile\.write\b|\bsymlink"
)
PATH_LITERAL = re.compile(
    r"[\"']((?:[A-Za-z]:[\\/]|\\\\|~[\\/]|\.\.[\\/]|/(?:[A-Za-z]/|(?:tmp|home|usr|etc|var|mnt|opt)/))[^\"'\n]*)[\"']"
)
UNPARSED_RISK = re.compile(
    r"(?:^|[\s;&|(\"'])(?:rm|rmdir|del|rd|unlink|remove-item|curl|wget|sudo)\s|\bgit\b.*\b(?:push|reset|clean)\b"
    r"|\binstall\b|\brmtree\b|\bos\.remove\b",
    re.IGNORECASE | re.DOTALL,
)


@dataclass
class Segment:
    words: list[str] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    stdin: str | None = None


def program_name(word: str) -> str:
    return re.split(r"[\\/]", word)[-1].lower().removesuffix(".exe")


def operands(args: list[str]) -> list[str]:
    return [arg for arg in args if not arg.startswith("-")]


def values_after(args: list[str], flags: set[str]) -> list[str]:
    return [value for flag, value in pairwise(args) if flag in flags]


def substitutions(command: str) -> Iterator[str]:
    for match in re.finditer(r"\$\((?!\()", command):
        depth = 1
        for position in range(match.end(), len(command)):
            depth += {"(": 1, ")": -1}.get(command[position], 0)
            if depth == 0:
                yield command[match.end() : position]
                break
    yield from re.findall(r"`([^`]*)`", command)


def split_segments(command: str, heredocs: dict[str, str]) -> list[Segment]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars="".join(OPERATORS))
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    segments = [Segment()]
    tokens = iter(lexer)
    for token in tokens:
        if token.startswith("#"):
            token = next((later for later in tokens if later and set(later) <= OPERATORS and "\n" in later), "\n")
        if not token or not set(token) <= OPERATORS:
            segments[-1].words.append(token)
            continue
        if set(token) & SEPARATORS or not set(token) & {"<", ">"}:
            segments.append(Segment())
        if token[-1] in "(\n" or not set(token) & {"<", ">"}:
            continue
        target = next(tokens, None) or ""
        if token.endswith("&") and (target.isdigit() or target == "-"):
            continue
        if ">" in token:
            segments[-1].writes.append(target)
        elif token == "<<<":
            segments[-1].stdin = target
        else:
            segments[-1].stdin = heredocs.get(target)
    return segments


class CommandChecker:
    def __init__(self, root: str, cwd: str, variables: dict[str, str] | None = None, depth: int = 0):
        self.root = self.normalize(root, cwd)
        self.cwd = self.normalize(cwd, root)
        self.variables = variables if variables is not None else {}
        self.depth = depth

    @staticmethod
    def normalize(path: str, base: str) -> str:
        path = DRIVE_PATH.sub(lambda match: f"{match[1]}:/", path) if os.name == "nt" else path
        return os.path.normcase(os.path.realpath(os.path.join(base, os.path.expanduser(path))))

    def expand(self, text: str) -> str:
        def value(match: re.Match) -> str:
            name = match[1] or match[2]
            return self.variables.get(name) or os.environ.get(name) or match[0]

        return VARIABLE.sub(value, text)

    @staticmethod
    def is_inside(full_path: str, folder: str) -> bool:
        return full_path == folder or full_path.startswith(folder.rstrip(os.sep) + os.sep)

    def claude_own_folders(self) -> list[str]:
        settings_folder = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join("~", ".claude")
        planning_notes = self.normalize(os.path.join(os.path.expanduser(settings_folder), "plans"), self.root)
        temporary = self.normalize(os.path.join(tempfile.gettempdir(), "claude"), self.root)
        return [planning_notes, temporary]

    def write_reason(self, path: str) -> str | None:
        path = self.expand(path)
        if path.lower() in NULL_TARGETS or path.startswith("$"):
            return None
        full_path = self.normalize(path, self.cwd)
        if any(self.is_inside(full_path, folder) for folder in self.claude_own_folders()):
            return None
        if not self.is_inside(full_path, self.root):
            return OUTSIDE
        folder, name = os.path.split(full_path)
        if os.path.basename(folder) == ".claude" and name.startswith("settings"):
            return SETTINGS
        return None

    def first_write_reason(self, paths: list[str]) -> str | None:
        return next(filter(None, map(self.write_reason, paths)), None)

    def nested(self, command: str) -> str | None:
        if self.depth >= MAX_DEPTH:
            return UNREADABLE
        return CommandChecker(self.root, self.cwd, self.variables, self.depth + 1).check(command)

    def check(self, command: str) -> str | None:
        heredocs: dict[str, str] = {}

        def store(match: re.Match) -> str:
            name = f"__heredoc_{len(heredocs)}__"
            heredocs[name] = match[4]
            return f"< {name} {match[3]}"

        command = HEREDOC.sub(store, command.replace("\r\n", "\n").replace("\\\n", " "))
        try:
            segments = split_segments(command, heredocs)
        except ValueError:
            try:
                segments = split_segments(COMMENT.sub(r"\1", command), heredocs)
            except ValueError:
                return UNREADABLE if UNPARSED_RISK.search(command) else None

        for segment in segments:
            reason = self.first_write_reason(segment.writes) or self.check_words(segment.words, segment.stdin)
            if reason:
                return reason
        return next(filter(None, map(self.nested, substitutions(command))), None)

    def unwrap(self, words: list[str]) -> list[str]:
        words = list(words)
        while words:
            assignment = ASSIGNMENT.match(words[0])
            if assignment:
                self.variables[assignment[1]] = self.expand(assignment[2])
                words.pop(0)
            elif words[0] in KEYWORDS or words[0] in {"export", "&"}:
                words.pop(0)
            elif program_name(words[0]) in WRAPPERS:
                words.pop(0)
                while words and (words[0].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?", words[0])):
                    words.pop(0)
            elif program_name(words[0]) in RUNNERS and words[1:2] == ["run"]:
                words = words[2:]
            else:
                break
        return words

    def check_words(self, words: list[str], stdin: str | None = None) -> str | None:
        words = self.unwrap(words)
        if not words:
            return None
        program = self.expand(words[0])
        name, args = program_name(program), words[1:]

        if name in DELETE_COMMANDS:
            return DELETE
        if name in ADMIN_COMMANDS:
            return ADMIN
        if name in DOWNLOAD_COMMANDS:
            return DOWNLOAD
        if name in REMOTE_COMMANDS:
            return OUTSIDE
        if name in CHANGE_DIRECTORY:
            self.change_directory(args)
            return None
        if name == "git":
            return self.check_git(args)
        if name == "gh":
            return None if not args or set(args[:2]) & READ_ONLY_GH_ACTIONS else OUTSIDE
        if name == "find":
            return self.check_find(args)
        if name in {"xargs", "parallel"}:
            return self.check_xargs(args)
        if name in INSTALLERS:
            return self.check_installer(name, args)
        if name == "eval":
            return self.nested(" ".join(args))
        if name in POSIX_SHELLS or name in {"source", "."}:
            return self.check_posix_shell(args, stdin)
        if name in POWERSHELLS:
            return self.check_powershell(args, stdin)
        if name == "cmd":
            command = [arg for arg in args if not re.fullmatch(r"//?[a-z]", arg, re.IGNORECASE)]
            return self.nested(" ".join(command).replace("\\", "/"))
        if PYTHON.match(name) or name in OTHER_INTERPRETERS:
            return self.check_interpreter(name, args, stdin)
        if re.search(r"\.(sh|bash|py|ps1|bat|cmd|js|pl|rb)$", name):
            return self.check_script(program)
        return self.first_write_reason(self.write_targets(name, args))

    def change_directory(self, args: list[str]) -> None:
        target = self.expand(args[-1]) if args else "~"
        if target != "-" and not target.startswith("$"):
            self.cwd = self.normalize(target, self.cwd)

    def write_targets(self, name: str, args: list[str]) -> list[str]:
        paths = operands(args)
        if name in WRITE_LAST:
            if name == "rsync" and any(re.match(r"[^/\\]{2,}:", path) for path in paths):
                return [os.path.join(self.root, "..")]
            return values_after(args, {"-t", "-Destination"}) or paths[-1:]
        if name in WRITE_ALL:
            return paths
        if name == "sed" and any(re.match(r"(-[a-zA-Z]*i|--in-place)", arg) for arg in args):
            scripts = values_after(args, {"-e", "-f"})
            return [path for path in paths if path not in scripts] if scripts else paths[1:]
        if name == "dd":
            return [arg.removeprefix("of=") for arg in args if arg.startswith("of=")]
        if name == "tar":
            creates = bool(args) and "c" in args[0].split("=")[0].lstrip("-")
            return values_after(args, {"-C"}) + (paths[:1] if creates and args[0].startswith("-") else [])
        if name == "unzip":
            return values_after(args, {"-d"})
        return []

    def check_git(self, args: list[str]) -> str | None:
        args = list(args)
        directory = self.cwd
        while args and args[0].startswith("-"):
            flag = args.pop(0)
            if flag in {"-C", "-c", "--git-dir", "--work-tree"} and args:
                value = args.pop(0)
                directory = directory if flag == "-c" else self.normalize(self.expand(value), directory)
        if not args:
            return None
        action, rest = args[0], args[1:]
        if action in {"push", "reset"}:
            return GIT
        if action == "clean":
            dry_run = any(arg == "--dry-run" or re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", arg) for arg in rest)
            return None if dry_run else DELETE
        if (action == "rm" and "--cached" not in rest) or (action == "worktree" and rest[:1] == ["remove"]):
            return DELETE
        if action == "clone" or (action == "submodule" and set(rest) & {"add", "update"}):
            return DOWNLOAD
        if action == "worktree" and rest[:1] == ["add"]:
            return self.first_write_reason(operands(rest[1:])[:1])
        return None if action in READ_ONLY_GIT else self.write_reason(directory)

    def check_find(self, args: list[str]) -> str | None:
        if "-delete" in args:
            return DELETE
        for position, arg in enumerate(args):
            if arg in {"-exec", "-execdir", "-ok", "-okdir"}:
                reason = self.check_words(args[position + 1 :])
                if reason:
                    return reason
        return None

    def check_xargs(self, args: list[str]) -> str | None:
        args = list(args)
        while args and args[0].startswith("-"):
            if args.pop(0) in XARGS_VALUE_FLAGS and args:
                args.pop(0)
        return self.check_words(args)

    def check_installer(self, name: str, args: list[str]) -> str | None:
        if name.startswith("install-"):
            return DOWNLOAD
        actions = operands(args)
        if actions[:1] and actions[0] in {"pip", "tool", "global"}:
            actions = actions[1:]
        if actions[:1] and actions[0] in INSTALL_ACTIONS:
            return DOWNLOAD
        return DOWNLOAD if name == "yarn" and not args else None

    def check_posix_shell(self, args: list[str], stdin: str | None) -> str | None:
        for position, arg in enumerate(args):
            if re.fullmatch(r"-[a-z]*c", arg):
                return self.nested(" ".join(args[position + 1 : position + 2]))
            if not arg.startswith("-"):
                return self.check_script(arg)
        return self.nested(stdin) if stdin else None

    def check_powershell(self, args: list[str], stdin: str | None) -> str | None:
        for position, arg in enumerate(args):
            flag = arg.lower()
            if flag.startswith("-e") and "-encodedcommand".startswith(flag) and flag != "-ex":
                return UNREADABLE
            if flag in {"-file", "-f"}:
                return self.check_script(" ".join(args[position + 1 : position + 2]))
            if flag in {"-command", "-c"}:
                return self.check_powershell_text(" ".join(args[position + 1 :]))
        return self.check_powershell_text(stdin or " ".join(operands(args)))

    def check_powershell_text(self, text: str) -> str | None:
        if DELETE_CODE.search(text):
            return DELETE
        return self.nested(re.sub(r"[{}]", " ; ", text.replace("\\", "/")))

    def check_interpreter(self, name: str, args: list[str], stdin: str | None) -> str | None:
        inline_flag = r"-[A-Za-z]*c" if PYTHON.match(name) else r"-[a-z]*[ep]|--eval|--print"
        for position, arg in enumerate(args):
            if re.fullmatch(inline_flag, arg):
                return self.check_code(" ".join(args[position + 1 : position + 2]))
            if arg == "-m":
                return self.check_words(args[position + 1 :])
            if not arg.startswith("-") and os.path.isfile(self.normalize(self.expand(arg), self.cwd)):
                return self.check_script(arg)
        return self.check_code(stdin) if stdin else None

    def check_script(self, path: str) -> str | None:
        full_path = self.normalize(self.expand(path), self.cwd)
        try:
            with open(full_path, encoding="utf-8", errors="replace") as script:
                text = script.read(MAX_SCRIPT_BYTES)
        except OSError:
            return None
        extension = os.path.splitext(full_path)[1].lower()
        if extension in {".py", ".js", ".mjs", ".pl", ".rb", ".r"}:
            return self.check_code(text)
        if extension in {".ps1", ".bat", ".cmd"}:
            return self.check_powershell_text(text)
        return self.nested(text)

    def check_code(self, code: str) -> str | None:
        if DELETE_CODE.search(code):
            return DELETE
        if SHELL_CODE.search(code):
            for reason, pattern in SHELL_CODE_RISKS:
                if pattern.search(code):
                    return reason
        if DOWNLOAD_CODE.search(code):
            return DOWNLOAD
        if WRITE_CODE.search(code):
            return self.first_write_reason([self.cwd, *PATH_LITERAL.findall(code)])
        return None


def approval_reason(tool_name: str, tool_input: dict, cwd: str, root: str) -> str | None:
    checker = CommandChecker(root, cwd)
    if tool_name in EDIT_TOOLS:
        return checker.write_reason(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
    if tool_name == "PowerShell":
        return checker.check_powershell_text(tool_input.get("command", ""))
    if tool_name == "Bash":
        return checker.check(tool_input.get("command", ""))
    return None


def describe(tool_name: str, tool_input: dict) -> str:
    if tool_name in SHELL_TOOLS:
        return tool_input.get("command", "")
    return f"{tool_name} {tool_input.get('file_path') or tool_input.get('notebook_path') or ''}"
