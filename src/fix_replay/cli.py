#!/usr/bin/env python3
"""Every bug ever fixed, replayed: for each commit of REPO whose subject starts `fix(` or `fix:`
and that changes code, run the tests that commit adds or changes against the commit's PARENT.
Red on the parent means the test would have caught the bug. Then run them on the fix itself:
they must be green there.

Rows: replayed (red on the parent, green on the fix), no test (the fix changed code but no test
file), not red (the tests pass on the parent: they do not catch the bug), not green (they fail
on the fix too), error (could not run, with the reason).

Read only on REPO: it works in one throwaway `git clone --shared --no-checkout` under /var/tmp
(removed after, also on error, Ctrl-C and SIGTERM), so REPO's own worktree list, refs and files
are never touched. A test file whose path leads out of the clone through a link is not written:
the row is an error. Each test run has its own process group, led by a guard process. The group
is killed at the timeout, on this program's own exit, and by the guard when this program is
killed outright (SIGKILL); a process that left the group (setsid) is not reached. It reads no
secrets and sends nothing.
Usage: `fix-replay REPO [--json] [--since REF] [--limit N] [--timeout S]
[--runner pytest|unittest]`. This file also runs alone: `python3 -I cli.py REPO`. The runner is pytest (`python3 -m pytest`
when this Python has pytest, else `uvx --with pytest python3 -m pytest`), or `python3 -m unittest`
with `--runner unittest`."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".sh", ".rs", ".go", ".rb", ".c", ".cpp"}
FIX_RE = re.compile(r"^fix(\([^)]*\))?!?:")
ROWS = ("replayed", "no test", "not red", "not green", "error")
RUNNERS = ("pytest", "unittest")
TMP_ROOT = "/var/tmp"


def git(repo: Path, *args: str, check: bool = True) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {args[0]}: {p.stderr.strip()[:200]}")
    return p.stdout


def is_test(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return (
        "tests" in parts[:-1]
        or name.startswith("test_")
        or name.endswith("_test.py")
        or re.search(r"\.test\.[^.]+$", name) is not None
    )


def is_code(path: str) -> bool:
    return Path(path).suffix in CODE_EXT and not is_test(path)


def fix_commits(repo: Path, since: str | None, limit: int | None) -> list[tuple[str, str]]:
    args = ["log", "--no-merges", "--format=%H%x09%s"]
    if since:
        args.append(f"{since}..HEAD")
    rows = []
    for line in git(repo, *args).splitlines():
        sha, _, subject = line.partition("\t")
        if FIX_RE.match(subject):
            rows.append((sha, subject))
    return rows[:limit] if limit else rows


def changed_files(repo: Path, sha: str) -> list[tuple[str, str]]:
    # -z: git gives each path as it is. Without it a name with a non-ASCII letter, a double quote
    # or a backslash comes quoted, and no file of that name exists.
    p = subprocess.run(
        ["git", "-C", str(repo), "show", "--no-renames", "--name-status", "-z", "--format=", sha],
        capture_output=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"git show: {os.fsdecode(p.stderr).strip()[:200]}")
    fields = os.fsdecode(p.stdout).split("\0")
    return [(status[0], path) for status, path in zip(fields[::2], fields[1::2]) if status and path]


def command(runner: str, files: list[str]) -> list[str]:
    if runner == "unittest":
        return [sys.executable, "-m", "unittest", *files]
    flags = ["-q", "-x", "-p", "no:cacheprovider", *files]
    try:
        import pytest  # noqa: F401
    except ImportError:
        return ["uvx", "--with", "pytest", "python3", "-m", "pytest", *flags]
    return [sys.executable, "-m", "pytest", *flags]


# The guard of one test run: it leads the run's process group and starts the runner in it. The
# pipe at FD ends when this program is gone, however it went, also by SIGKILL; the guard then
# kills the whole group: the runner, what the runner started (uvx starts Python), and itself.
GUARD = """
import os, signal, subprocess, sys, threading

def watch(fd):
    os.read(fd, 1)
    os.killpg(0, signal.SIGKILL)

threading.Thread(target=watch, args=(int(sys.argv[1]),), daemon=True).start()
try:
    rc = subprocess.call(sys.argv[2:])
except OSError:
    rc = 127
sys.exit(rc if rc >= 0 else 128 - rc)
"""


def run_limited(cmd: list[str], cwd: Path, timeout: float) -> int | None:
    """Run cmd under a guard in its own process group; at the timeout kill the whole group, and
    the guard kills it when this program dies. None = timeout, -1 = cmd[0] not found."""
    if shutil.which(cmd[0]) is None:
        return -1
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTHONPATH", None)
    alive, hold = os.pipe()  # only this program holds `hold`: it closes when this program ends
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", GUARD, str(alive), *cmd],
            cwd=cwd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            pass_fds=(alive,),
        )
    except OSError:
        os.close(hold)
        return -1
    finally:
        os.close(alive)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        return None
    except BaseException:
        _kill(proc)
        raise
    finally:
        os.close(hold)


def _kill(proc: subprocess.Popen) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=10)


class Scratch:
    """One throwaway shared clone of REPO under TMP_ROOT. A clone has its own worktree list and
    refs, so REPO's `.git` is only read: no worktree entry of REPO is added, pruned or moved."""

    def __init__(self, repo: Path):
        self.repo = repo
        self.base = Path(tempfile.mkdtemp(prefix="fix-replay-", dir=TMP_ROOT))
        self.path = self.base / "clone"
        p = subprocess.run(
            ["git", "clone", "-q", "--shared", "--no-checkout", str(repo), str(self.path)],
            capture_output=True,
            text=True,
        )
        if p.returncode != 0:
            shutil.rmtree(self.base, ignore_errors=True)
            raise RuntimeError(f"git clone: {p.stderr.strip()[:200]}")

    def add(self, rev: str) -> Path:
        """The clone's folder, clean and detached at rev."""
        git(self.path, "checkout", "-q", "--detach", "--force", rev)
        git(self.path, "clean", "-q", "-fdx")
        return self.path

    def drop(self, path: Path) -> None:
        """Nothing to remove: the folder is reused and deleted in close()."""

    def close(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)


def show_blob(repo: Path, sha: str, path: str) -> bytes:
    p = subprocess.run(["git", "-C", str(repo), "show", f"{sha}:{path}"], capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"git show {sha[:10]}:{path} failed")
    return p.stdout


def replay(repo: Path, sha: str, subject: str, runner: str, timeout: float, wts: Scratch) -> dict:
    row = {"commit": sha[:10], "subject": subject, "kind": "", "reason": ""}
    files = changed_files(repo, sha)
    if not any(is_code(p) for s, p in files if s != "D"):
        return {**row, "kind": "skip"}
    tests = [p for s, p in files if s != "D" and is_test(p)]
    if not tests:
        return {**row, "kind": "no test"}
    py_tests = [p for p in tests if p.endswith(".py")]
    if not py_tests:
        return {**row, "kind": "error", "reason": "no python test file"}
    parents = git(repo, "rev-list", "--parents", "-n", "1", sha).split()[1:]
    if not parents:
        return {**row, "kind": "error", "reason": "root commit has no parent"}
    cmd = command(runner, py_tests)
    parent_wt = wts.add(parents[0])
    try:
        root = parent_wt.resolve()
        # a link in the parent's tree (the folder, or the file itself) can point out of the clone:
        # check every destination before the first write
        for p in py_tests:
            try:
                inside = (parent_wt / p).resolve().is_relative_to(root)
            except (OSError, RuntimeError):  # a link loop; Python 3.12 and earlier: RuntimeError
                why = f"cannot write {p} on the parent: link loop"
                return {**row, "kind": "error", "reason": why}
            if not inside:
                return {**row, "kind": "error", "reason": f"{p} is outside the clone on the parent"}
        for p in py_tests:
            dest = parent_wt / p
            blob = show_blob(repo, sha, p)
            try:
                # the parent can have a file where the fix has a folder, or the reverse
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(blob)
            except OSError as e:
                why = f"cannot write {p} on the parent: {e.strerror}"
                return {**row, "kind": "error", "reason": why}
        rc = run_limited(cmd, parent_wt, timeout)
    finally:
        wts.drop(parent_wt)
    if rc is None:
        return {**row, "kind": "error", "reason": f"timeout after {timeout:g}s on the parent"}
    if rc == 0:
        return {**row, "kind": "not red"}
    if rc not in (
        1,
        2,
    ):  # pytest: 1 = a test failed, 2 = collection error (the fix's import is missing)
        return {**row, "kind": "error", "reason": f"runner rc {rc} on the parent"}
    fix_wt = wts.add(sha)
    try:
        rc = run_limited(cmd, fix_wt, timeout)
    finally:
        wts.drop(fix_wt)
    if rc is None:
        return {**row, "kind": "error", "reason": f"timeout after {timeout:g}s on the fix"}
    return {**row, "kind": "replayed" if rc == 0 else "not green"}


def summarize(rows: list[dict]) -> dict:
    counts = {k: sum(r["kind"] == k for r in rows) for k in ROWS}
    m = len(rows)
    n = counts["replayed"]
    return {
        "replayed": n,
        "code_fixes": m,
        "counts": counts,
        "line": f"{n} of {m} replayed: red on the parent, green on the fix",
    }


def raise_interrupt(*_: object) -> None:
    raise KeyboardInterrupt


def run(
    repo: Path, since: str | None, limit: int | None, timeout: float, runner: str = "pytest"
) -> tuple[list[dict], dict]:
    commits = fix_commits(repo, since, limit)
    wts = Scratch(repo)
    old_term = signal.signal(signal.SIGTERM, raise_interrupt)
    rows: list[dict] = []
    try:
        for sha, subject in commits:
            try:
                row = replay(repo, sha, subject, runner, timeout, wts)
            except RuntimeError as e:
                row = {
                    "commit": sha[:10],
                    "subject": subject,
                    "kind": "error",
                    "reason": str(e)[:200],
                }
            if row["kind"] != "skip":
                rows.append(row)
    finally:
        wts.close()
        signal.signal(signal.SIGTERM, old_term)
    return rows, summarize(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="fix-replay",
        description="For each fix commit of REPO, run the tests it adds or changes against its "
        "parent (they must fail) and against the fix (they must pass).",
    )
    ap.add_argument("repo")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--since", help="only commits after this ref")
    ap.add_argument("--limit", type=int, help="at most this many fix commits (newest first)")
    ap.add_argument("--timeout", type=float, default=300, help="seconds per run (default 300)")
    ap.add_argument("--runner", choices=RUNNERS, default="pytest", help="default pytest")
    a = ap.parse_args(argv)
    repo = Path(a.repo).expanduser().resolve()
    if not (repo / ".git").exists():
        print(f"not a git repo: {repo}", file=sys.stderr)
        return 2
    try:
        rows, summary = run(repo, a.since, a.limit, a.timeout, a.runner)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps({"rows": rows, "summary": summary}, indent=2))
    else:
        for r in rows:
            tail = f"  ({r['reason']})" if r["reason"] else ""
            print(f"{r['kind']:<10} {r['commit']}  {r['subject'][:90]}{tail}")
        print(summary["line"])
        print(", ".join(f"{k}: {v}" for k, v in summary["counts"].items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
