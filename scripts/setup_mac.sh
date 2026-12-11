#!/usr/bin/env bash
# One-shot macOS setup: Python venv + dependencies + Chrome check + self-test.
#
#   bash scripts/setup_mac.sh               # set up, then run the headless self-test
#   bash scripts/setup_mac.sh --headed      # ...and the self-test in a visible window
#   bash scripts/setup_mac.sh --no-doctor   # set up only
#
# Safe to re-run. It never installs apps by itself: when Python 3.10+ or
# Chrome is missing it prints the command to run and stops.
set -euo pipefail
cd "$(dirname "$0")/.."

HEADED=0
DOCTOR=1
for arg in "$@"; do
  case "$arg" in
    --headed) HEADED=1 ;;
    --no-doctor) DOCTOR=0 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

say() { printf '\n==> %s\n' "$*"; }

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "note: this script is written for macOS; continuing on $(uname -s)."
fi

# 1. Python 3.10+ (prefer the newest found)
PY=""
for cand in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$cand" >/dev/null 2>&1 &&
     "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY="$(command -v "$cand")"
    break
  fi
done
if [[ -z "$PY" ]]; then
  echo "Python 3.10+ was not found." >&2
  if command -v brew >/dev/null 2>&1; then
    echo "Install it with:  brew install python@3.12   then re-run this script." >&2
  else
    echo "Install Homebrew (https://brew.sh), then:  brew install python@3.12" >&2
  fi
  exit 1
fi
say "Python: $PY ($("$PY" --version 2>&1))"

# 2. virtualenv + dependencies
if [[ ! -x .venv/bin/python ]]; then
  say "Creating .venv"
  "$PY" -m venv .venv
fi
VPY=".venv/bin/python"
say "Installing dependencies (requirements-dev.txt)"
"$VPY" -m pip install --quiet --upgrade pip
"$VPY" -m pip install --quiet -r requirements-dev.txt
"$VPY" -c 'import websocket, psutil, numpy, cv2; print("    core packages import fine")'
if [[ "$(uname -s)" == "Darwin" ]]; then
  "$VPY" -c 'import Quartz, AppKit; print("    pyobjc (Quartz, AppKit) imports fine")'
fi

# 3. Google Chrome (same search the engine uses; honours $BROWSER_ENGINE_CHROME)
CHROME="$("$VPY" -c 'from browser_engine.launcher import find_chrome; print(find_chrome() or "")')"
if [[ -z "$CHROME" ]]; then
  echo "Google Chrome was not found." >&2
  echo "Install it with:  brew install --cask google-chrome   (or https://www.google.com/chrome/)" >&2
  echo "or point BROWSER_ENGINE_CHROME at the Chrome binary, then re-run." >&2
  exit 1
fi
say "Chrome: $CHROME"

# 4. self-test
if [[ "$DOCTOR" == 1 ]]; then
  say "Self-test (headless, offline)"
  "$VPY" -m browser_engine doctor
  if [[ "$HEADED" == 1 ]]; then
    say "Self-test (visible window)"
    "$VPY" -m browser_engine doctor --headed
  fi
fi

say "Done. Activate the environment with:  source .venv/bin/activate"
echo "    then try:  python -m browser_engine tasks"
echo "               python -m browser_engine run demo.form --temp --headed"
