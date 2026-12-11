"""Shared bits for the examples: argument parsing and getting a browser.

Every example runs from the project root without installing anything::

    python examples/01_open_and_read.py              # throw-away headless Chrome
    python examples/01_open_and_read.py --headed     # ...in a visible window
    python examples/01_open_and_read.py -P default   # your persistent profile instead
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:          # let `python examples/xx.py` import the package
    sys.path.insert(0, str(ROOT))

from browser_engine import launch_temp_browser, open_browser, setup_logging  # noqa: E402
from browser_engine.debug import log_root  # noqa: E402

OUT_DIR = log_root() / "examples"


def parse_args(description: str, extra=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    parser.add_argument("-P", "--profile", help="use this persistent profile instead of a temp one")
    parser.add_argument("--input", choices=["cdp", "os"], default=None,
                        help="input backend (default cdp; os = macOS Quartz, needs Accessibility)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    if extra:
        extra(parser)
    args = parser.parse_args()
    setup_logging("DEBUG" if args.verbose else "INFO")
    return args


def get_browser(args):
    """A throw-away Chrome (default) or the named profile's Chrome."""
    if args.profile:
        return open_browser(args.profile, input_method=args.input)
    headed = args.headed or args.input == "os"
    return launch_temp_browser(headless=not headed, input_method=args.input or "cdp",
                               bounds=(60, 60, 1340, 920) if headed else None)


def release(b, args) -> None:
    """Temp browsers are closed; a profile's Chrome is left running."""
    if args.profile:
        b.close()
    else:
        b.quit()


def step(title: str) -> None:
    print(f"\n== {title}", flush=True)
