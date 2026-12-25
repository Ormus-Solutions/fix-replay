"""Tests of fix_replay on throwaway git repos: each row kind, and that the repo
under test is left as it was (HEAD, branch, status, worktree list with its prunable entries)."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "src/fix_replay/cli.py"
sys.path.insert(0, str(ROOT / "src"))

from fix_replay import cli as fix_replay  # noqa: E402

GIT_ENV = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


TEST_ADD = "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"


def git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", *GIT_ENV, "-C", str(repo), *args], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def commit(repo: Path, subject: str, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", subject)
    return git(repo, "rev-parse", "--short=10", "HEAD")


def new_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    commit(
        repo, "chore: start", {"calc.py": "def add(a, b):\n    return a - b\n", "ok.py": "X = 1\n"}
    )
    return repo


def snapshot(repo: Path) -> tuple[str, str, str, str]:
    return (
        git(repo, "rev-parse", "HEAD"),
        git(repo, "branch", "--show-current"),
        git(repo, "status", "--porcelain"),
        git(repo, "worktree", "list"),
    )


def kinds(rows: list[dict]) -> dict[str, str]:
    return {r["commit"]: r["kind"] for r in rows}


def test_each_row_kind(tmp_path: Path) -> None:
    repo = new_repo(tmp_path)
    red = commit(
        repo,
        "fix(calc): add adds",
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "tests/test_calc.py": TEST_ADD,
        },
    )
    untested = commit(repo, "fix: change a constant", {"ok.py": "X = 2\n"})
    not_red = commit(
        repo,
        "fix(ok): a test that never failed",
        {"ok.py": "X = 3\n", "tests/test_ok.py": "def test_true():\n    assert True\n"},
    )
    commit(repo, "feat: not a fix", {"ok.py": "X = 4\n"})
    commit(repo, "fix(docs): only docs", {"README.md": "hi\n"})
    before = snapshot(repo)

    rows, summary = fix_replay.run(repo, None, None, 60)

    assert kinds(rows) == {red: "replayed", untested: "no test", not_red: "not red"}
    assert summary["line"] == "1 of 3 replayed: red on the parent, green on the fix"
    assert summary["counts"]["replayed"] == 1
    assert snapshot(repo) == before
    assert git(repo, "worktree", "list").count("\n") == 0


def test_not_green_on_the_fix(tmp_path: Path) -> None:
    repo = new_repo(tmp_path)
    sha = commit(
        repo,
        "fix: a fix that does not fix",
        {"ok.py": "X = 2\n", "tests/test_x.py": "def test_x():\n    assert False\n"},
    )
    rows, summary = fix_replay.run(repo, None, None, 60)
    assert kinds(rows) == {sha: "not green"}
    assert summary["replayed"] == 0
    assert summary["counts"]["not green"] == 1


def test_timeout_is_an_error_row_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(fix_replay, "TMP_ROOT", str(scratch))
    repo = new_repo(tmp_path)
    sha = commit(
        repo,
        "fix: a test that hangs",
        {
            "ok.py": "X = 2\n",
            "tests/test_hang.py": "import time\n\n\ndef test_hang():\n    time.sleep(120)\n",
        },
    )
    before = snapshot(repo)
    rows, summary = fix_replay.run(repo, None, None, 3)
    assert kinds(rows) == {sha: "error"}
    assert "timeout" in rows[0]["reason"]
    assert summary["replayed"] == 0
    assert snapshot(repo) == before
    assert list(scratch.iterdir()) == []


def test_cli_json_and_limit(tmp_path: Path) -> None:
    repo = new_repo(tmp_path)
    commit(repo, "fix: one", {"ok.py": "X = 2\n"})
    newest = commit(repo, "fix: two", {"ok.py": "X = 3\n"})
    p = subprocess.run(
        [
            sys.executable,
            "-I",
            str(CLI),
            str(repo),
            "--json",
            "--limit",
            "1",
        ],
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stderr
    data = json.loads(p.stdout)
    assert [r["commit"] for r in data["rows"]] == [newest]
    assert data["summary"]["line"] == "0 of 1 replayed: red on the parent, green on the fix"


def test_test_file_patterns() -> None:
    assert fix_replay.is_test("tests/x.py")
    assert fix_replay.is_test("pkg/test_x.py")
    assert fix_replay.is_test("pkg/x_test.py")
    assert fix_replay.is_test("web/x.test.ts")
    assert not fix_replay.is_test("pkg/x.py")
    assert fix_replay.is_code("pkg/x.py")
    assert not fix_replay.is_code("README.md")


def test_owners_prunable_worktree_entry_survives(tmp_path: Path) -> None:
    repo = new_repo(tmp_path)
    commit(repo, "fix: change", {"ok.py": "X = 2\n"})
    gone = tmp_path / "owner-wt"
    git(repo, "worktree", "add", "-q", "--detach", str(gone), "HEAD")
    shutil.rmtree(gone)  # the owner's folder is missing: a `worktree prune` would drop the entry
    before = git(repo, "worktree", "list")
    assert "prunable" in git(repo, "worktree", "list", "--porcelain")

    fix_replay.run(repo, None, None, 60)

    assert git(repo, "worktree", "list") == before
    assert "prunable" in git(repo, "worktree", "list", "--porcelain")


def test_killing_the_probe_kills_the_test_run(tmp_path: Path) -> None:
    repo = new_repo(tmp_path)
    marker = tmp_path / "marker.txt"
    hang = (
        "import os, time\n\n\ndef test_hang():\n"
        f"    open({str(marker)!r}, 'w').write(f'{{os.getpid()}} {{os.getcwd()}}')\n"
        "    time.sleep(120)\n"
    )
    commit(repo, "fix: hangs", {"ok.py": "X = 2\n", "tests/test_hang.py": hang})
    probe = subprocess.Popen(
        [sys.executable, "-I", str(CLI), str(repo)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    cwd = ""
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not (marker.exists() and marker.read_text()):
            time.sleep(0.1)
        pid_text, _, cwd = marker.read_text().partition(" ")
        pid = int(pid_text)
        probe.kill()
        probe.wait()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and Path(f"/proc/{pid}").exists():
            time.sleep(0.1)
        assert not Path(f"/proc/{pid}").exists()
    finally:
        probe.kill()
        # a kill leaves only the throwaway clone folder; remove it here
        if cwd.startswith("/var/tmp/fix-replay-"):
            shutil.rmtree(Path(cwd).parent, ignore_errors=True)


UVX_STAND_IN = """#!/bin/sh
# A stand-in for uvx: like uv, it starts the runner as a child and waits for it.
shift 3
"$FIX_REPLAY_TEST_PYTHON" "$@"
exit $?
"""


def test_killing_the_probe_kills_a_run_behind_a_uvx_runner(tmp_path: Path) -> None:
    repo = new_repo(tmp_path)
    marker = tmp_path / "marker.txt"
    hang = (
        "import os, time\n\n\ndef test_hang():\n"
        f"    open({str(marker)!r}, 'w').write(f'{{os.getpid()}} {{os.getppid()}} {{os.getcwd()}}')\n"
        "    time.sleep(120)\n"
    )
    commit(repo, "fix: hangs", {"ok.py": "X = 2\n", "tests/test_hang.py": hang})
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uvx").write_text(UVX_STAND_IN)
    (bin_dir / "uvx").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FIX_REPLAY_TEST_PYTHON": sys.executable,
    }
    # -S: this Python finds no pytest, so the runner is `uvx --with pytest python3 -m pytest`
    probe = subprocess.Popen(
        [sys.executable, "-I", "-S", str(CLI), str(repo)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    pid, cwd = 0, ""
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not (marker.exists() and marker.read_text()):
            time.sleep(0.1)
        pid_text, ppid_text, cwd = marker.read_text().split(" ", 2)
        pid = int(pid_text)
        assert int(ppid_text) != probe.pid  # the test process is not the probe's own child
        probe.kill()
        probe.wait()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and Path(f"/proc/{pid}").exists():
            time.sleep(0.1)
        assert not Path(f"/proc/{pid}").exists()
    finally:
        probe.kill()
        if pid:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        # a kill leaves only the throwaway clone folder; remove it here
        if cwd.startswith("/var/tmp/fix-replay-"):
            shutil.rmtree(Path(cwd).parent, ignore_errors=True)


def test_a_symlinked_tests_folder_gets_no_write_outside_the_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(fix_replay, "TMP_ROOT", str(scratch))
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = new_repo(tmp_path)
    (repo / "tests").symlink_to(outside)
    commit(repo, "chore: tests is a link to a folder outside the repo", {})
    (repo / "tests").unlink()
    sha = commit(
        repo,
        "fix(calc): add adds",
        {"calc.py": "def add(a, b):\n    return a + b\n", "tests/test_calc.py": TEST_ADD},
    )

    rows, summary = fix_replay.run(repo, None, None, 60)

    assert list(outside.iterdir()) == []
    assert kinds(rows) == {sha: "error"}
    assert rows[0]["reason"] == "tests/test_calc.py is outside the clone on the parent"
    assert summary["replayed"] == 0
    assert list(scratch.iterdir()) == []


def test_a_symlinked_test_file_gets_no_write_outside_the_clone(tmp_path: Path) -> None:
    victim = tmp_path / "victim.py"
    victim.write_text("KEEP = 1\n")
    repo = new_repo(tmp_path)
    (repo / "test_calc.py").symlink_to(victim)
    commit(repo, "chore: a test file is a link to a file outside the repo", {})
    (repo / "test_calc.py").unlink()
    sha = commit(
        repo,
        "fix(calc): add adds",
        {"calc.py": "def add(a, b):\n    return a + b\n", "test_calc.py": TEST_ADD},
    )

    rows, _ = fix_replay.run(repo, None, None, 60)

    assert victim.read_text() == "KEEP = 1\n"
    assert kinds(rows) == {sha: "error"}
    assert rows[0]["reason"] == "test_calc.py is outside the clone on the parent"


def test_a_link_out_of_the_clone_stops_every_write_of_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = new_repo(tmp_path)
    (repo / "tests_b").symlink_to(outside)
    commit(repo, "chore: tests_b is a link to a folder outside the repo", {})
    (repo / "tests_b").unlink()
    sha = commit(
        repo,
        "fix(calc): add adds",
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_a.py": TEST_ADD,
            "tests_b/test_calc.py": TEST_ADD,
        },
    )
    written = []
    drop = fix_replay.Scratch.drop

    def drop_and_look(self: fix_replay.Scratch, path: Path) -> None:
        written.append((path / "test_a.py").exists())
        drop(self, path)

    monkeypatch.setattr(fix_replay.Scratch, "drop", drop_and_look)

    rows, _ = fix_replay.run(repo, None, None, 60)

    assert kinds(rows) == {sha: "error"}
    assert rows[0]["reason"] == "tests_b/test_calc.py is outside the clone on the parent"
    assert list(outside.iterdir()) == []
    assert written == [False]  # the first file, which is inside the clone, was not written either


UNITTEST_ADD = (
    "import unittest\n\nfrom calc import add\n\n\n"
    "class TestAdd(unittest.TestCase):\n"
    "    def test_add(self):\n"
    "        self.assertEqual(add(1, 2), 3)\n"
)


def test_runner_unittest_replays_a_fix(tmp_path: Path) -> None:
    repo = new_repo(tmp_path)
    sha = commit(
        repo,
        "fix(calc): add adds",
        {"calc.py": "def add(a, b):\n    return a + b\n", "tests/test_calc.py": UNITTEST_ADD},
    )
    rows, summary = fix_replay.run(repo, None, None, 60, "unittest")
    assert kinds(rows) == {sha: "replayed"}
    assert summary["replayed"] == 1


def test_command_per_runner() -> None:
    assert fix_replay.command("unittest", ["tests/test_x.py"]) == [
        sys.executable,
        "-m",
        "unittest",
        "tests/test_x.py",
    ]
    cmd = fix_replay.command("pytest", ["tests/test_x.py"])
    assert "pytest" in cmd and "unittest" not in cmd
    assert cmd[-1] == "tests/test_x.py"


def test_cli_refuses_an_unknown_runner(tmp_path: Path) -> None:
    repo = new_repo(tmp_path)
    p = subprocess.run(
        [sys.executable, "-I", str(CLI), str(repo), "--runner", "jest"],
        capture_output=True,
        text=True,
    )
    assert p.returncode == 2
    assert "invalid choice" in p.stderr


def a_plain_file_named_tests(repo: Path) -> None:
    (repo / "tests").write_text("not a folder\n")


def a_folder_at_the_test_file_path(repo: Path) -> None:
    (repo / "tests/test_ok.py").mkdir(parents=True)
    (repo / "tests/test_ok.py/keep").write_text("x\n")


def a_link_loop_named_tests(repo: Path) -> None:
    os.symlink("tests", repo / "tests")


def test_a_path_the_parent_cannot_hold_is_an_error_row_and_the_run_goes_on(
    tmp_path: Path,
) -> None:
    for n, block in enumerate(
        (a_plain_file_named_tests, a_folder_at_the_test_file_path, a_link_loop_named_tests)
    ):
        (tmp_path / str(n)).mkdir()
        repo = new_repo(tmp_path / str(n))
        older = commit(
            repo,
            "fix(calc): add adds",
            {"calc.py": "def add(a, b):\n    return a + b\n", "test_calc.py": TEST_ADD},
        )
        block(repo)
        commit(repo, "chore: the test file's path is taken on the parent", {})
        git(repo, "rm", "-r", "-q", "tests")
        sha = commit(
            repo,
            "fix(ok): a test where the parent has something else",
            {"ok.py": "X = 2\n", "tests/test_ok.py": "def test_true():\n    assert True\n"},
        )

        rows, _ = fix_replay.run(repo, None, None, 60)

        assert kinds(rows) == {sha: "error", older: "replayed"}, block.__name__
        assert rows[0]["reason"].startswith("cannot write tests/test_ok.py on the parent: ")
        assert "/var/tmp" not in rows[0]["reason"]


def test_a_test_file_name_that_git_quotes_is_replayed(tmp_path: Path) -> None:
    for n, name in enumerate(
        (
            "tests/test_calc\u00e9.py",
            "tests/test ca lc.py",
            'tests/test_ca"lc.py',
            "tests/test_ca\\lc.py",
        )
    ):
        (tmp_path / str(n)).mkdir()
        repo = new_repo(tmp_path / str(n))
        sha = commit(
            repo,
            "fix(calc): add adds",
            {"calc.py": "def add(a, b):\n    return a + b\n", name: TEST_ADD},
        )

        assert ("A", name) in fix_replay.changed_files(repo, git(repo, "rev-parse", "HEAD"))
        rows, _ = fix_replay.run(repo, None, None, 60)
        assert rows[0]["reason"] == ""
        assert kinds(rows) == {sha: "replayed"}, name
