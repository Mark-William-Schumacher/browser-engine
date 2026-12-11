#!/usr/bin/env bash
# Run the test suite (extra arguments go to pytest).
#
#   bash scripts/run_tests.sh                  # unit + live tests (offline, temp headless Chrome)
#   BE_ONLINE=1 bash scripts/run_tests.sh      # + sample flows against public sites
#   BE_HEADED=1 bash scripts/run_tests.sh      # watch the live tests
#   BE_OS_INPUT=1 bash scripts/run_tests.sh    # macOS: + Quartz input (needs Accessibility; takes focus)
#   bash scripts/run_tests.sh -m "not live"    # unit tests only (no browser)
set -euo pipefail
cd "$(dirname "$0")/.."
PY=".venv/bin/python"
[[ -x "$PY" ]] || PY="python3"
exec "$PY" -m pytest "$@"
