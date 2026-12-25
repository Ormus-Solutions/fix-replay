# Contributing

## The gate

```bash
bash scripts/check.sh
```

It runs the 15 tests in `tests/test_fix_replay.py` with pytest (`python3 -m pytest` when your Python has pytest, else `uvx --with pytest`). Each test builds a small git repo in a temporary folder and runs `fix-replay` on it. A change is ready when the gate is green.

## Rules for a change

- The program stays one file, `src/fix_replay/cli.py`, with the standard library only. It must still run as `python3 -I src/fix_replay/cli.py REPO`.
- The repo under test is only read. A change that touches how the clone is made or removed needs a test that compares the repo before and after.
- A fix comes with a test that fails without it. Run `fix-replay .` on your branch to check.
- A new flag or row kind is described in `README.md` in the same change, and a count in the README equals the count in the files.
- Commit subjects follow Conventional Commits: `fix(scope): summary`, `feat: summary`, `docs: summary`.
