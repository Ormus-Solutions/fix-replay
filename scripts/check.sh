#!/usr/bin/env bash
# The gate: the tests of fix-replay, on throwaway git repos. Needs git and pytest (or uv).
set -euo pipefail
cd "$(dirname "$0")/.."
if python3 -c "import pytest" 2>/dev/null; then
  python3 -m pytest -q -p no:cacheprovider tests "$@"
else
  uvx --with pytest python3 -m pytest -q -p no:cacheprovider tests "$@"
fi
