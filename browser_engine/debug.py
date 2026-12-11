"""Logging + debug-dump helpers shared by the engine.

* :func:`setup_logging` -- the one-line logging setup every script / the CLI uses
  (``%(asctime)s %(levelname)s %(name)s: %(message)s``, optional log file).
* :func:`log_root` -- where logs and debug dumps go (``<project>/logs`` by
  default, override with ``BROWSER_ENGINE_LOG_DIR``).
* :func:`dump_stem` -- collision-free ``capture-<YYYYMMDD>-<HHMMSS>[-label][-a..]``
  file stems for paired ``.html`` + ``.jpg`` debug dumps.
* :func:`log_stack` -- a compact one-line caller chain, ``print(log_stack())``
  anywhere (stops at the first stdlib / site-packages frame).
"""
from __future__ import annotations

import itertools
import logging
import os
import re
import site
import string
import sysconfig
import traceback
from datetime import datetime
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
# The repo root (the folder holding pyproject.toml / flows/ / templates/). When
# the package is pip-installed somewhere else this is site-packages, so
# :func:`project_root` falls back to the current directory.
_REPO_ROOT = PACKAGE_DIR.parent

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def project_root() -> Path:
    """The checkout root (has ``pyproject.toml``), else the current directory."""
    if (_REPO_ROOT / "pyproject.toml").is_file():
        return _REPO_ROOT
    return Path.cwd()


def log_root() -> Path:
    """Root folder for logs, debug dumps and task history.

    ``$BROWSER_ENGINE_LOG_DIR`` wins; otherwise ``<project>/logs`` (git-ignored).
    """
    env = os.environ.get("BROWSER_ENGINE_LOG_DIR")
    return Path(env).expanduser() if env else project_root() / "logs"


def setup_logging(level: int | str = logging.INFO, *,
                  log_file: str | Path | None = None) -> None:
    """Configure the root logger once: console + optional file, same format as
    the Windows engine. Safe to call repeatedly (it won't stack handlers)."""
    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    if not getattr(root, "_browser_engine_configured", False):
        logging.basicConfig(level=level, format=LOG_FORMAT)
        root._browser_engine_configured = True  # type: ignore[attr-defined]
    root.setLevel(level)
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not any(isinstance(h, logging.FileHandler)
                   and Path(getattr(h, "baseFilename", "")) == path.resolve()
                   for h in root.handlers):
            handler = logging.FileHandler(path, encoding="utf-8")
            handler.setFormatter(logging.Formatter(LOG_FORMAT))
            root.addHandler(handler)


class _FallbackHandler(logging.StreamHandler):
    """Prints engine logs only while the application has configured no logging
    at all (the root logger has no handlers) -- so ``Browser.LOG_MATCHES`` etc.
    show up in a bare script, and stay silent (no duplicates) once
    :func:`setup_logging` / ``logging.basicConfig`` has run."""

    def emit(self, record):
        if not logging.getLogger().handlers:
            super().emit(record)


def library_logger(name: str) -> logging.Logger:
    """A ``browser_engine.*`` logger at INFO with the fallback console handler
    (installed once on the ``browser_engine`` package logger)."""
    lg = logging.getLogger(name)
    if lg.level == logging.NOTSET:
        lg.setLevel(logging.INFO)
    pkg = logging.getLogger("browser_engine")
    if not any(isinstance(h, _FallbackHandler) for h in pkg.handlers):
        handler = _FallbackHandler()
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        pkg.addHandler(handler)
    return lg


# ── debug-dump file naming ────────────────────────────────────────────────────
# capture-YYYYMMDD-HHMMSS[-Label][-a|-b|...]   (sorts chronologically)

_SNAP_PREFIX = "capture"
_SNAP_EXTS = (".jpg", ".png", ".html", ".json")


def _snapshot_suffixes():
    """``'' , '-a' .. '-z' , '-aa' ...`` -- collision breakers for dumps that
    land in the same second (same label included)."""
    yield ""
    for width in itertools.count(1):
        for combo in itertools.product(string.ascii_lowercase, repeat=width):
            yield "-" + "".join(combo)


def safe_label(label: str | None) -> str:
    """``label`` reduced to filename-safe characters ('' if nothing is left)."""
    if not label:
        return ""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(label)).strip("-")


def dump_stem(out_dir: Path, *, base: str | None = None,
              label: str | None = None) -> str:
    """Free filename stem in ``out_dir``: ``capture-<YYYYMMDD>-<HHMMSS>`` (or
    ``base``), ``-<label>`` appended when given, then ``-a`` / ``-b`` / ... only
    if that stem already has a ``.jpg`` / ``.png`` / ``.html`` / ``.json``
    sibling on disk. Second precision, no microseconds."""
    root = base or f"{_SNAP_PREFIX}-{datetime.now():%Y%m%d-%H%M%S}"
    safe = safe_label(label)
    if safe:
        root = f"{root}-{safe}"
    for suffix in _snapshot_suffixes():
        stem = f"{root}{suffix}"
        if not any((out_dir / f"{stem}{ext}").exists() for ext in _SNAP_EXTS):
            return stem
    return root  # unreachable (generator is infinite)


# ── compact call stacks ───────────────────────────────────────────────────────

def _framework_roots() -> tuple[str, ...]:
    """Dirs that mark the stdlib / installed-packages boundary -- detected from
    the running interpreter, never name-matched, so this ports anywhere."""
    roots = set()
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        p = sysconfig.get_paths().get(key)
        if p:
            roots.add(os.path.normcase(os.path.realpath(p)) + os.sep)
    roots.add(os.path.normcase(os.path.realpath(os.path.dirname(os.__file__))) + os.sep)
    try:
        for p in site.getsitepackages():
            roots.add(os.path.normcase(os.path.realpath(p)) + os.sep)
    except Exception:  # noqa: BLE001 - not available in every venv flavour
        pass
    try:
        roots.add(os.path.normcase(os.path.realpath(site.getusersitepackages())) + os.sep)
    except Exception:  # noqa: BLE001
        pass
    return tuple(sorted(roots))


_FRAMEWORK_ROOTS = _framework_roots()


def _is_framework_file(path: str) -> bool:
    p = os.path.normcase(os.path.realpath(path))
    if "site-packages" in p or "dist-packages" in p:
        return True
    return p.startswith(_FRAMEWORK_ROOTS)


def _short_path(path: str) -> str:
    try:
        return str(Path(path).resolve().relative_to(project_root())).replace(os.sep, "/")
    except ValueError:
        return os.path.basename(path)


def log_stack(msg: str = "", *, skip: int = 0, limit: int = 20) -> str:
    """Compact one-line view of the current call chain, nearest caller first::

        leaf() flows/x.py:12 <--- caller() flows/y.py:80 <--- main() run.py:5

    Stops at the first stdlib / site-packages frame. ``skip`` drops that many
    nearest frames; ``limit`` caps the count. Returns the string.
    """
    frames = []
    for fs in reversed(traceback.extract_stack()[:-1]):      # drop log_stack itself
        if fs.filename == __file__:
            continue
        if _is_framework_file(fs.filename):
            break
        frames.append(fs)
        if len(frames) >= skip + limit:
            break
    chain = " <--- ".join(f"{fs.name}() {_short_path(fs.filename)}:{fs.lineno}"
                          for fs in frames[skip:])
    return f"{msg} {chain}".strip() if msg else chain


logStack = log_stack   # the Windows engine's camelCase name
getStack = log_stack
