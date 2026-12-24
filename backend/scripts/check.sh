#!/usr/bin/env bash
# Run every offline check: frontend lint, tests and build (if npm is
# installed), then backend lint + all tests.
# Usage (from anywhere):  bash backend/scripts/check.sh [extra pytest args]
# No network, no API keys: LLM keys are blanked for this process only
# (the test suite also blanks them itself, see conftest.py).
set -euo pipefail

backend="$(cd "$(dirname "$0")/.." && pwd)"
if [ -x "$backend/.venv/bin/python" ]; then
  python="$backend/.venv/bin/python"
elif [ -x "$backend/.venv/Scripts/python.exe" ]; then
  python="$backend/.venv/Scripts/python.exe"
else
  echo "No virtualenv in $backend/.venv. Create it with Python >= 3.10 and install requirements-dev.txt" >&2
  exit 1
fi

frontend="$backend/../frontend"
if command -v npm >/dev/null 2>&1; then
  # The frontend first: its build is what the browser end-to-end test loads.
  echo "== Frontend (lint, tests, build) =="
  (cd "$frontend" && npm run --silent lint && npm test --silent && npm run --silent build)
else
  echo "== Frontend skipped: npm not found (the UI end-to-end test will skip too) =="
fi

cd "$backend"
export LLM_API_KEY="" LLM_FALLBACK_API_KEY=""
echo "== Lint (ruff) =="
"$python" -m ruff check .
echo "== Tests (pytest) =="
"$python" -m pytest "$@"
