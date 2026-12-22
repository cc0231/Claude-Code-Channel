import pytest

from approval_rules import DELETE, DOWNLOAD, GIT, OUTSIDE, SETTINGS, UNREADABLE, approval_reason


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "thread"
    (folder / "src").mkdir(parents=True)
    (folder / "cleanup.py").write_text("from pathlib import Path\nPath('a').unlink()\n", encoding="utf-8")
    (folder / "cleanup.sh").write_text("#!/bin/bash\nset -e\nrm -r build\n", encoding="utf-8")
    (folder / "report.py").write_text("print('rm is only a word here')\n", encoding="utf-8")
    return folder


def ask(command, root, tool="Bash"):
    return approval_reason(tool, {"command": command}, str(root), str(root))


@pytest.mark.parametrize(
    "command",
    [
        "rm notes.txt",
        "rm -rf build && echo done",
        "cd src; rm a.py",
        "echo start\nrm a.py",
        "true || rmdir old",
        "FILES=a.txt; rm $FILES",
        "/usr/bin/rm a.txt",
        "find . -name '*.pyc' -delete",
        "find . -name '*.pyc' -exec rm {} +",
        "ls *.tmp | xargs -n 1 rm",
        "git clean -fd",
        "git rm old.py",
        "git -C src clean -f",
        "for f in *.tmp; do rm $f; done",
        "if [ -f a ]; then rm a; fi",
        'echo "$(rm a.txt)"',
        "bash -c 'rm a.txt'",
        "bash cleanup.sh",
        "./cleanup.sh",
        "python -c \"import os; os.remove('a.txt')\"",
        "python -c \"import shutil; shutil.rmtree('build')\"",
        "python -c \"from pathlib import Path; Path('a.txt').unlink()\"",
        "python -X utf8 cleanup.py",
        "timeout 20 python cleanup.py",
        "python - <<'EOF'\nimport os\nos.unlink('a')\nEOF",
        "python -c \"import subprocess; subprocess.run(['rm', 'a.txt'])\"",
        "node -e \"require('fs').unlinkSync('a.txt')\"",
        'powershell -Command "Get-ChildItem *.tmp | Remove-Item"',
        "powershell -NoProfile -Command \"[IO.File]::Delete('a')\"",
        "cmd //c del a.txt",
        "eval 'rm a.txt'",
        "# it's a comment\nrm a.txt",
        "uv run python cleanup.py",
    ],
)
def test_every_deletion_asks(command, root):
    assert ask(command, root) == DELETE


@pytest.mark.parametrize(
    "command",
    [
        "echo x > ../other.txt",
        "echo x >> /c/Users/other/notes.txt",
        "cp a.txt ../a.txt",
        "cp a.txt ~/a.txt",
        "mv ../other.txt .",
        "cd .. && touch new.txt",
        "cd /c/Users && python -c \"open('x', 'w')\"",
        "OUT=/c/Users/other; cp a.txt $OUT/a.txt",
        "tee /tmp/log.txt < a.txt",
        "sed -i 's/a/b/' ../config.txt",
        "mkdir -p /c/new/folder",
        "git -C .. commit -m x",
        "python -c \"open('C:/Users/other/x.txt', 'w').write('1')\"",
        "python - <<'EOF'\nfrom pathlib import Path\nPath('../x.txt').write_text('1')\nEOF",
        "cat > ../x.txt <<'EOF'\nhello\nEOF",
        "ssh host ls",
        "tar -xf a.tar -C /c/other",
    ],
)
def test_changes_outside_the_folder_ask(command, root):
    assert ask(command, root) == OUTSIDE


@pytest.mark.parametrize("command", ["git push", "git push origin main", "git reset --hard", "git -C src reset"])
def test_push_and_reset_ask(command, root):
    assert ask(command, root) == GIT


@pytest.mark.parametrize(
    "command",
    [
        "pip install requests",
        "python -m pip install -e .",
        ".venv/Scripts/python.exe -m pip install x",
        "npm install",
        "uv pip install x",
        "curl -O https://example.org/a.zip",
        "wget https://example.org",
        "git clone https://example.org/a.git",
        "npx something",
        "python -c \"import requests; requests.get('https://example.org')\"",
    ],
)
def test_installs_and_downloads_ask(command, root):
    assert ask(command, root) == DOWNLOAD


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git diff --stat 2>&1 | head -20",
        "git add -A && git commit -m 'rm old code; curl fix > done'",
        'git commit -m "Remove file (del x) & push"',
        "git commit -F - <<'EOF'\nrm -rf is documented\ncurl too\nEOF",
        "git log --oneline > /dev/null",
        "git stash push",
        "git clean -n",
        "git rm --cached secret.txt",
        "grep -rn curl src",
        "grep -rnE 'rm |git push|pip install' . | xargs grep curl",
        'rg "os.remove" --type py',
        "ls -la ..",
        "cat ../other/file.txt",
        "cp ../template.txt .",
        "cd src && ls && cd .. && touch a.txt",
        "pytest -q",
        "python -m pytest tests -q",
        ".venv/Scripts/python.exe -m pytest",
        "ruff check . && ruff format --check .",
        "echo hello > notes.txt",
        "cat > notes.txt <<'EOF'\nrm everything\ndon't worry\nEOF",
        "mkdir -p src/new && touch src/new/a.py",
        "mv a.txt b.txt",
        "sed -i '/curl/d' a.txt",
        "python report.py",
        "python -c \"d = {'a': 1}; del d['a']; print(d)\"",
        "python -c \"print(open('../x.txt').read())\"",
        "python -c \"open('out.txt', 'w').write('1')\"",
        "for f in *.py; do cp $f $f.bak; done",
        "pip list",
        "pip show requests",
        "npm run update",
        "find . -name '*.py'",
        "# don't rm anything\nls",
        "[ 3 -gt 2 ] && echo $((1 + 2))",
        "",
    ],
)
def test_harmless_commands_do_not_ask(command, root):
    assert ask(command, root) is None


def test_unreadable_risky_command_asks(root):
    assert ask("echo 'unclosed; rm a.txt", root) == UNREADABLE


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("Remove-Item a.txt", DELETE),
        ("Get-ChildItem | ForEach-Object { Remove-Item $_ }", DELETE),
        ("[System.IO.File]::Delete('a')", DELETE),
        (r"Set-Content C:\Users\other\a.txt hi", OUTSIDE),
        ("Set-Content a.txt hi", None),
        ("Get-ChildItem | Select-String curl", None),
    ],
)
def test_powershell_commands(command, reason, root):
    assert ask(command, root, tool="PowerShell") == reason


def test_edits_ask_only_outside_the_folder_or_for_the_approval_settings(root):
    def edit(path, tool="Write", key="file_path"):
        return approval_reason(tool, {key: str(path)}, str(root), str(root))

    assert edit(root / "src" / "new.py") is None
    assert edit(root / "src" / "new.py", tool="Edit") is None
    assert edit(root.parent / "other.py") == OUTSIDE
    assert edit(f"{root}-copy/a.py") == OUTSIDE
    assert edit(root / ".." / "other.ipynb", tool="NotebookEdit", key="notebook_path") == OUTSIDE
    assert edit(root / ".claude" / "settings.json") == SETTINGS


def test_folder_stays_the_boundary_after_claude_changes_directory(root):
    assert approval_reason("Bash", {"command": "touch a.txt"}, str(root / "src"), str(root)) is None
    assert approval_reason("Bash", {"command": "touch ../../a.txt"}, str(root / "src"), str(root)) == OUTSIDE


def test_reading_tools_never_ask(root):
    assert approval_reason("Read", {"file_path": "C:/anything"}, str(root), str(root)) is None


def test_planning_notes_and_temporary_files_of_claude_do_not_ask(root, monkeypatch, tmp_path):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "temp"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))

    def write(path):
        return approval_reason("Write", {"file_path": str(path)}, str(root), str(root))

    assert write(tmp_path / "config" / "plans" / "plan.md") is None
    assert write(tmp_path / "temp" / "claude" / "session" / "notes.txt") is None
    assert write(tmp_path / "config" / "settings.json") == OUTSIDE
    assert write(tmp_path / "config" / "plans" / ".." / "settings.json") == OUTSIDE
    assert write(tmp_path / "temp" / "other.txt") == OUTSIDE
    assert ask(f"rm '{tmp_path / 'temp' / 'claude' / 'notes.txt'}'", root) == DELETE
