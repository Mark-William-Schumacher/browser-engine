"""Named Chrome profiles -- which DevTools port + user-data folder a name means.

Two JSON files at the project root are merged (later wins, per key):

* ``profiles.json``        -- committed defaults (``default``, ``secondary``)
* ``profiles.local.json``  -- yours, git-ignored: add machine-specific profiles
  or override a default's port / folder / window bounds there.

``$BROWSER_ENGINE_PROFILES`` may name one more JSON file (merged last).
Top-level keys starting with ``_`` are comments and ignored. A profile::

    "default": {
      "description": "Day-to-day automation profile (logins persist here)",
      "port": 9250,                                  # --remote-debugging-port
      "user_data_dir": "~/ChromeProfiles/BrowserEngineDefault",
      "bounds": [40, 40, 1320, 860],                 # left, top, right, bottom
      "url": "about:blank",                          # first page on launch
      "headless": false,
      "input_method": "cdp",                         # or "os" (macOS)
      "extra_args": []                               # more Chrome switches
    }

Each profile is its own Chrome instance with its own cookies/logins, so two
profiles run side by side. Never point ``user_data_dir`` at your everyday
Chrome folder: Chrome 136+ refuses remote debugging on the default profile
directory, and you don't want automation in your personal profile anyway.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from browser_engine.debug import project_root

PROFILE_DEFAULTS: dict = {
    "description": "",
    "port": None,
    "user_data_dir": None,
    "url": None,
    "bounds": None,
    "headless": False,
    "input_method": "cdp",
    "extra_args": [],
    "chrome_path": None,
}


def profile_files() -> list[Path]:
    """The JSON files merged by :func:`load_profiles`, in merge order."""
    root = project_root()
    files = [root / "profiles.json", root / "profiles.local.json"]
    extra = os.environ.get("BROWSER_ENGINE_PROFILES")
    if extra:
        files.append(Path(extra).expanduser())
    return files


def load_profiles() -> dict[str, dict]:
    """Every profile from :func:`profile_files`, merged per key."""
    merged: dict[str, dict] = {}
    for path in profile_files():
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"{path}: invalid JSON ({exc})") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path}: expected an object of profiles")
        for name, spec in data.items():
            if name.startswith("_"):
                continue
            if not isinstance(spec, dict):
                raise ValueError(f"{path}: profile {name!r} must be an object")
            merged[name] = {**merged.get(name, {}), **spec}
    return merged


def default_chrome_data_dirs() -> list[Path]:
    """The everyday Chrome user-data folders for this OS (never automate these)."""
    home = Path.home()
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support"
        return [base / "Google" / "Chrome", base / "Chromium",
                base / "Google" / "Chrome Canary"]
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        return [local / "Google" / "Chrome" / "User Data", local / "Chromium" / "User Data"]
    return [home / ".config" / "google-chrome", home / ".config" / "chromium"]


def expand_path(value: str | os.PathLike) -> str:
    return str(Path(os.path.expandvars(str(value))).expanduser())


def same_path(a: str | os.PathLike | None, b: str | os.PathLike | None) -> bool:
    if not a or not b:
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(os.path.abspath(expand_path(p))))  # noqa: E731
    return norm(a) == norm(b)


def resolve_profile(name: str | None = None) -> dict:
    """A complete profile dict (defaults filled in, paths expanded, ``name``
    set). ``None`` -> ``$BROWSER_ENGINE_PROFILE`` or ``"default"``. Raises
    ``KeyError`` for an unknown name, ``ValueError`` for a bad profile."""
    name = name or os.environ.get("BROWSER_ENGINE_PROFILE") or "default"
    profiles = load_profiles()
    if name not in profiles:
        folded = {k.casefold(): k for k in profiles}
        if name.casefold() in folded:
            name = folded[name.casefold()]
        else:
            known = ", ".join(sorted(profiles)) or "(none -- is profiles.json missing?)"
            raise KeyError(f"unknown profile {name!r}; known profiles: {known}. Add it to "
                           "profiles.local.json (see profiles.json for the shape).")
    spec = {**PROFILE_DEFAULTS, **profiles[name], "name": name}
    if not spec.get("port"):
        raise ValueError(f"profile {name!r} has no 'port'")
    spec["port"] = int(spec["port"])
    spec["user_data_dir"] = expand_path(
        spec.get("user_data_dir") or f"~/ChromeProfiles/BrowserEngine-{name}")
    for default_dir in default_chrome_data_dirs():
        if same_path(spec["user_data_dir"], default_dir):
            raise ValueError(
                f"profile {name!r} points at your everyday Chrome folder ({default_dir}). "
                "Chrome refuses remote debugging there (136+), and automation should not "
                "run in your personal profile -- use a dedicated folder.")
    if spec.get("bounds") is not None:
        bounds = tuple(int(v) for v in spec["bounds"])
        if len(bounds) != 4 or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            raise ValueError(f"profile {name!r}: bounds must be [left, top, right, bottom]")
        spec["bounds"] = bounds
    spec["extra_args"] = list(spec.get("extra_args") or [])
    spec["headless"] = bool(spec.get("headless"))
    if spec.get("chrome_path"):
        spec["chrome_path"] = expand_path(spec["chrome_path"])
    return spec


def list_profiles() -> list[dict]:
    """Every profile, resolved (bad ones carry an ``error`` key instead)."""
    out = []
    for name in load_profiles():
        try:
            out.append(resolve_profile(name))
        except (KeyError, ValueError) as exc:
            out.append({"name": name, "error": str(exc)})
    return out
