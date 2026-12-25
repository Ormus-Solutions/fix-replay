# fix-replay

Does each fix commit carry a test that fails without it? `fix-replay` takes every commit whose subject starts with `fix:` or `fix(scope):`, runs the tests that commit adds or changes against the commit's parent, where they must fail, and then against the fix, where they must pass.

It is for a maintainer or a reviewer of a Python repo who wants to know which of its bug fixes have a test that would have caught the bug.

## Install

```bash
uvx --from git+https://github.com/Ormus-Solutions/fix-replay fix-replay path/to/repo
```

That line needs [uv](https://docs.astral.sh/uv/) and runs the program without installing it. To keep the `fix-replay` command that the examples below use:

```bash
uv tool install git+https://github.com/Ormus-Solutions/fix-replay
```

It needs `git` and Python 3.11 or later, and has no dependencies outside the standard library. The program is one file, so this works from a clone too:

```bash
python3 -I src/fix_replay/cli.py path/to/repo
```

## Example

A small repo with three fix commits. The first fixes `add` and adds a test for it. The second changes a constant and adds no test. The third rewrites `double` so that it returns the same values as before, and adds a test.

```console
$ fix-replay calc
not red    32073ece16  fix(double): add instead of multiply
no test    bb32d5b523  fix: retry three times
replayed   e6169aba4e  fix(calc): add returns the sum
1 of 3 replayed: red on the parent, green on the fix
replayed: 1, no test: 1, not red: 1, not green: 0, error: 0
```

The same run as data, cut to the newest fix:

```console
$ fix-replay calc --json --limit 1
{
  "rows": [
    {
      "commit": "32073ece16",
      "subject": "fix(double): add instead of multiply",
      "kind": "not red",
      "reason": ""
    }
  ],
  "summary": {
    "replayed": 0,
    "code_fixes": 1,
    "counts": {
      "replayed": 0,
      "no test": 0,
      "not red": 1,
      "not green": 0,
      "error": 0
    },
    "line": "0 of 1 replayed: red on the parent, green on the fix"
  }
}
```

## The five rows

| Row | Meaning |
|---|---|
| `replayed` | The tests fail on the parent and pass on the fix. They would have caught the bug. |
| `no test` | The fix changed code, and no test file. |
| `not red` | The tests pass on the parent. They do not catch the bug. |
| `not green` | The tests fail on the parent and on the fix too. |
| `error` | The tests could not be run. The row gives the reason: a timeout, a root commit, no Python test file, a test file whose path leads outside the clone, a test file that cannot be written on the parent, or a runner exit code that is not a test failure. |

A fix commit that changes no code file (docs only, for example) gets no row and is not counted.

## Flags

| Flag | What it does |
|---|---|
| `--json` | Print the rows and the summary as JSON. |
| `--since REF` | Only the commits after `REF` (`REF..HEAD`). |
| `--limit N` | At most `N` fix commits, newest first. |
| `--timeout S` | Seconds for each test run. The default is 300. |
| `--runner pytest\|unittest` | The test runner. The default is `pytest`. |

The exit code is 0 when the run finished, whatever the rows say. It is 2 when the path is not a git repo, the clone failed, a flag is wrong or `--since` names a ref that git does not know. Ctrl-C and SIGTERM end the program by SIGINT, which a shell shows as 130. Any other failure, a `/var/tmp` that cannot be written for example, ends with a Python traceback and exit code 1.

## How it works

1. `git log --no-merges` lists the commits, and the subject decides: `fix:`, `fix(scope):`, `fix!:`.
2. The files of each commit are sorted, each path read as git stores it (`-z`), so a name with a space, a non-ASCII letter, a double quote or a backslash is found. A test file is under a `tests` folder, or its name starts with `test_`, ends with `_test.py`, or has `.test.` before the extension. A code file has one of these extensions and is not a test file: `.py .js .ts .tsx .jsx .mjs .sh .rs .go .rb .c .cpp`. Deleted files do not count.
3. The repo is cloned once with `git clone --shared --no-checkout` into a folder under `/var/tmp`. Your repo is only read: its work tree, refs and worktree list stay as they were.
4. The clone is checked out at the parent, the fix's version of the test files is written into it, and the runner runs those files. Exit code 1 or 2 counts as red. Before the first write the path of every test file is resolved: when a link in the parent's tree (a `tests` folder or a test file that is a symlink) leads outside the clone, nothing is written or run for that commit and the row is `error` with the reason `PATH is outside the clone on the parent`. When the parent has something else at that path (a plain file named `tests`, a folder where the test file goes, a link that points to itself), the row is `error` with the reason `cannot write PATH on the parent: WHY`, and the run goes on with the next commit.
5. The clone is checked out at the fix and the same files run again. Exit code 0 counts as green.
6. The clone is removed at the end, also after an error, Ctrl-C or SIGTERM.

Each test run has its own process group, led by a small guard process that starts the runner. The whole group is killed at the timeout and when `fix-replay` exits. When `fix-replay` itself is killed with SIGKILL, the guard sees it and kills the group, also when the runner is `uvx` and pytest is a child of `uv`; in that one case the clone folder `/var/tmp/fix-replay-*` stays behind. A process that a test moved out of the group (with `setsid`, for example) is not reached by any of these kills.

With `--runner pytest` the command is `python3 -m pytest -q -x -p no:cacheprovider FILES`, run by the Python that runs `fix-replay` when that Python has pytest, and by `uvx --with pytest python3 -m pytest` when it does not. With `--runner unittest` it is `python3 -m unittest FILES`.

## Limits

- It runs the tests of the repo you point it at. Use it on a repo whose code you trust.
- Only Python test files are run. A fix whose tests are in another language gets an `error` row with the reason `no python test file`. Runners for other languages (jest, go test, cargo) are later work.
- The tests run in the environment of `fix-replay`, not in the project's own. Started with `uvx`, that environment has pytest and nothing else, so a test that imports a package the project depends on fails on both sides and the row says `not green`. For such a project, run `src/fix_replay/cli.py` with the project's own Python.
- The pytest runner needs pytest in the Python that runs `fix-replay`, or `uvx` on the `PATH`. With neither, each fix that has a test gets an `error` row with the reason `runner rc -1 on the parent`.
- A fix commit is found by its subject. A repo that does not write `fix:` subjects gets no rows.
- Only the first parent of a commit is used, and merge commits are left out.
- With `--runner unittest`, a test file written as plain pytest functions holds no unittest tests. Python 3.12 and later exit with code 5 and the row is `error`; Python 3.11 exits with 0 and the row is `not red`.
- The output of the test runs is discarded. To see why a row is `not green`, check out the commit and run its tests yourself.
- Tested on Linux with Python 3.11 and 3.14. It uses `/var/tmp` and process groups, so it does not run on Windows.

## Development

```bash
bash scripts/check.sh
```

The gate runs 16 tests on throwaway git repos. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Security

`fix-replay` runs the tests of the repo it is pointed at. See [SECURITY.md](SECURITY.md) for what that means and how to report a problem.

## License

MIT. See [LICENSE](LICENSE).
