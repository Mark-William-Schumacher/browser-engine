"""Tasks -- named, discoverable flows with one uniform way to run them.

A **flow** is a plain function ``fn(b: Browser, **params) -> dict`` that drives
a page and returns a result dict that always has ``"ok"`` (bool) and, when not
ok, a short machine-readable ``"reason"``. Flows never raise on expected
failures (element missing, page changed) -- they return ``{"ok": False,
"reason": "..."}``; an unexpected exception is caught by :func:`run_task`.

Register a flow with :func:`task` and it becomes runnable by name::

    # flows/my_site.py
    from browser_engine import task

    @task("my_site.search", description="Search my-site and return the hits")
    def search(b, query: str = "laptop", limit: int = 10) -> dict:
        ...
        return {"ok": True, "results": hits}

    $ python -m browser_engine tasks                      # list everything in flows/
    $ python -m browser_engine run my_site.search -p query=desk -p limit=5

:func:`run_task` adds timing, failure debug dumps, and a line in
``logs/task_history.jsonl``. Periodic scheduling lives on
:class:`~browser_engine.session.BrowserSession` (``add_periodic_task`` accepts a
task name); the ``align_*`` helpers here make wall-clock schedules.
"""
from __future__ import annotations

import importlib
import inspect
import json
import math
import pkgutil
import sys
import threading
import time
import traceback
import types
import typing
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from browser_engine.debug import library_logger, log_root, project_root

log = library_logger("browser_engine.tasks")

TaskFn = Callable[..., Any]


@dataclass
class TaskSpec:
    name: str
    fn: TaskFn
    description: str = ""
    profile: str | None = None          # suggested profile for the CLI
    module: str = ""
    params: dict[str, Any] = field(default_factory=dict)   # name -> default (or ...)

    def signature(self) -> str:
        parts = []
        for pname, default in self.params.items():
            parts.append(pname if default is inspect.Parameter.empty else f"{pname}={default!r}")
        return f"{self.name}({', '.join(parts)})"


_REGISTRY: dict[str, TaskSpec] = {}
_IMPORT_ERRORS: dict[str, str] = {}


def _first_doc_line(fn) -> str:
    doc = inspect.getdoc(fn) or ""
    return doc.strip().splitlines()[0] if doc.strip() else ""


def _params_of(fn) -> dict[str, Any]:
    """Keyword parameters after the first (the Browser)."""
    params = list(inspect.signature(fn).parameters.values())[1:]
    return {p.name: p.default for p in params
            if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}


def task(name: str | TaskFn | None = None, *, description: str | None = None,
         profile: str | None = None):
    """Register a flow function as a named task (decorator; usable bare too)."""
    def register(fn: TaskFn, task_name: str | None) -> TaskFn:
        tname = task_name or fn.__name__
        existing = _REGISTRY.get(tname)
        if existing is not None and (existing.fn.__module__, existing.fn.__qualname__) != (
                fn.__module__, fn.__qualname__):
            raise ValueError(f"task name {tname!r} is already used by "
                             f"{existing.module}.{existing.fn.__name__}")
        _REGISTRY[tname] = TaskSpec(tname, fn, description or _first_doc_line(fn), profile,
                                    fn.__module__, _params_of(fn))
        fn.task_name = tname   # type: ignore[attr-defined]
        return fn

    if callable(name):                      # @task with no arguments
        return register(name, None)
    return lambda fn: register(fn, name)


def discover_tasks(package: str = "flows") -> dict[str, TaskSpec]:
    """Import every module of ``package`` (default ``flows``) so their
    ``@task`` decorators run; modules whose name starts with ``_`` are skipped.
    Import errors are logged and kept (see :func:`import_errors`), not raised."""
    root = str(project_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        pkg = importlib.import_module(package)
    except ImportError as exc:
        _IMPORT_ERRORS[package] = f"{type(exc).__name__}: {exc}"
        log.warning("could not import task package %r: %s", package, exc)
        return dict(_REGISTRY)
    for mod in pkgutil.walk_packages(getattr(pkg, "__path__", []), prefix=package + "."):
        if mod.name.rsplit(".", 1)[-1].startswith("_"):
            continue
        try:
            importlib.import_module(mod.name)
            _IMPORT_ERRORS.pop(mod.name, None)
        except Exception as exc:  # noqa: BLE001 - one broken flow must not hide the rest
            _IMPORT_ERRORS[mod.name] = f"{type(exc).__name__}: {exc}"
            log.warning("could not import %s: %s", mod.name, exc)
    return dict(_REGISTRY)


def import_errors() -> dict[str, str]:
    return dict(_IMPORT_ERRORS)


def list_tasks() -> list[TaskSpec]:
    return [_REGISTRY[k] for k in sorted(_REGISTRY)]


def get_task(name: str) -> TaskSpec:
    """The registered task ``name`` (discovering ``flows/`` first if needed)."""
    if name not in _REGISTRY:
        discover_tasks()
    if name not in _REGISTRY:
        known = ", ".join(sorted(_REGISTRY)) or "(none)"
        raise KeyError(f"unknown task {name!r}; known tasks: {known}")
    return _REGISTRY[name]


# ── parameters ────────────────────────────────────────────────────────────────

_TRUE = {"1", "true", "yes", "y", "on"}
_FALSE = {"0", "false", "no", "n", "off"}


def _convert(raw: str, kind) -> Any:
    if kind is bool:
        low = raw.strip().lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise ValueError(f"expected a boolean, got {raw!r}")
    if kind in (int, float):
        return kind(raw)
    if kind in (list, dict):
        return json.loads(raw)
    return raw


def coerce_params(spec: TaskSpec, raw: dict[str, str]) -> dict[str, Any]:
    """String params (from the CLI ``-p key=value``) -> the types the flow's
    annotations / defaults ask for. Unknown names raise ``ValueError``."""
    try:
        hints = typing.get_type_hints(spec.fn)
    except Exception:  # noqa: BLE001
        hints = {}
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in spec.params:
            raise ValueError(f"task {spec.name!r} has no parameter {key!r} "
                             f"(parameters: {', '.join(spec.params) or 'none'})")
        if not isinstance(value, str):
            out[key] = value
            continue
        kind = hints.get(key)
        origin = typing.get_origin(kind)
        if origin in (typing.Union, getattr(types, "UnionType", typing.Union)):
            args = [a for a in typing.get_args(kind) if a is not type(None)]
            kind = args[0] if args else str
        default = spec.params[key]
        if kind is None and default not in (inspect.Parameter.empty, None):
            kind = type(default)
        try:
            out[key] = _convert(value, kind)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"parameter {key}={value!r}: {exc}") from exc
    return out


_SECRET_HINTS = ("pass", "secret", "token", "pin", "cvv", "card", "otp", "code")


def redact(params: dict | None) -> dict:
    """``params`` with likely-secret values replaced by ``***`` (for logs/history)."""
    return {k: ("***" if any(h in k.lower() for h in _SECRET_HINTS) else v)
            for k, v in (params or {}).items()}


def _jsonable(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return repr(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v, depth + 1) for v in value]
    return repr(value)


# ── history ───────────────────────────────────────────────────────────────────

class TaskHistory:
    """Append-only ``logs/task_history.jsonl`` (one JSON object per run) plus
    ``logs/task_last_runs.json`` (the latest entry per task)."""

    _lock = threading.Lock()

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else log_root() / "task_history.jsonl"
        self.last_path = self.path.with_name("task_last_runs.json")

    def record(self, task_name: str, result: dict, *, profile: str | None = None,
               params: dict | None = None) -> dict:
        entry = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "task": task_name,
            "profile": profile,
            "ok": bool(result.get("ok")),
            "reason": result.get("reason"),
            "elapsed": result.get("elapsed"),
            "params": _jsonable(redact(params)),
            "result": _jsonable({k: v for k, v in result.items()
                                 if k not in ("task", "elapsed")}),
        }
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            last = {}
            if self.last_path.is_file():
                try:
                    last = json.loads(self.last_path.read_text(encoding="utf-8"))
                except ValueError:
                    last = {}
            last[task_name] = entry
            self.last_path.write_text(json.dumps(last, indent=2, ensure_ascii=False),
                                      encoding="utf-8")
        return entry

    def tail(self, n: int = 20, *, task_name: str | None = None) -> list[dict]:
        if not self.path.is_file():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if task_name is None or row.get("task") == task_name:
                rows.append(row)
        return rows[-n:]

    def last(self, task_name: str) -> dict | None:
        if not self.last_path.is_file():
            return None
        try:
            return json.loads(self.last_path.read_text(encoding="utf-8")).get(task_name)
        except ValueError:
            return None


# ── running ───────────────────────────────────────────────────────────────────

def _normalise_result(value: Any) -> dict:
    if value is None:
        return {"ok": True}
    if isinstance(value, dict):
        result = dict(value)
        result.setdefault("ok", "reason" not in result)
        return result
    return {"ok": bool(value), "value": value}


def run_task(task_ref: "str | TaskFn | TaskSpec", browser, *, params: dict | None = None,
             history: bool = True, dump_on_failure: bool = True, logger=None) -> dict:
    """Run one task against ``browser`` and return its result dict -- never
    raises for a flow failure.

    Adds ``task`` and ``elapsed`` to the result; an exception becomes
    ``{"ok": False, "reason": "exception", "error": ..., "traceback": ...}``;
    a failed run gets a ``debug_dump`` (screenshot + DOM) when
    ``dump_on_failure``; every run is appended to the task history."""
    lg = logger or log
    if isinstance(task_ref, TaskSpec):
        spec = task_ref
    elif callable(task_ref):
        name = getattr(task_ref, "task_name", None) or task_ref.__name__
        spec = _REGISTRY.get(name) or TaskSpec(name, task_ref, _first_doc_line(task_ref),
                                                None, task_ref.__module__, _params_of(task_ref))
    else:
        spec = get_task(task_ref)
    params = dict(params or {})
    lg.info("task %s: start %s", spec.name, redact(params) or "")
    started = time.monotonic()
    try:
        result = _normalise_result(spec.fn(browser, **params))
    except Exception as exc:  # noqa: BLE001 - a task never takes the caller down
        lg.exception("task %s: raised", spec.name)
        result = {"ok": False, "reason": "exception", "error": f"{type(exc).__name__}: {exc}",
                  "traceback": traceback.format_exc(limit=8)}
    result["task"] = spec.name
    result["elapsed"] = round(time.monotonic() - started, 2)
    if not result.get("ok") and dump_on_failure and browser is not None:
        try:
            files = browser.debug_dump(label=f"{spec.name}-{result.get('reason') or 'failed'}")
            if files:
                result["debug_dump"] = files
        except Exception as exc:  # noqa: BLE001
            lg.debug("task %s: debug_dump failed: %s", spec.name, exc)
    if history:
        try:
            TaskHistory().record(spec.name, result, profile=getattr(browser, "name", None),
                                 params=params)
        except Exception as exc:  # noqa: BLE001
            lg.warning("task %s: could not write history: %s", spec.name, exc)
    lg.info("task %s: %s%s in %.1fs", spec.name, "ok" if result.get("ok") else "FAILED",
            "" if result.get("ok") else f" ({result.get('reason')})", result["elapsed"])
    return result


def run_with_recovery(fn: TaskFn, browser, *, label: str | None = None, attempts: int = 2,
                      recover_url: str | None = None, pause: float = 3.0,
                      logger=None, **params) -> dict:
    """Run ``fn(browser, **params)``; on an exception (typically a timed-out
    DevTools socket) rebuild the socket, optionally re-open ``recover_url``,
    wait ``pause`` s and retry -- up to ``attempts`` tries. Never raises."""
    lg = logger or log
    label = label or getattr(fn, "task_name", None) or fn.__name__
    last_error = ""
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return _normalise_result(fn(browser, **params))
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
            lg.exception("%s: attempt %d/%d failed", label, attempt, attempts)
            if attempt >= attempts:
                break
            try:
                browser.attach_dom()
                if recover_url:
                    browser.goto(recover_url, wait=True)
            except Exception:  # noqa: BLE001
                lg.warning("%s: recovery (attach_dom%s) failed too", label,
                           f" + goto {recover_url}" if recover_url else "", exc_info=True)
            time.sleep(pause)
    return {"ok": False, "reason": "exception", "error": last_error, "attempts": attempts}


# ── wall-clock alignment for periodic tasks (BrowserSession align_fn=) ────────

def _deadline_in(seconds: float) -> float:
    return time.monotonic() + max(0.0, seconds)


def align_every(seconds: float, *, offset: float = 0.0) -> Callable[[], float]:
    """``align_fn`` firing on wall-clock multiples of ``seconds`` (+ ``offset``):
    ``align_every(900)`` -> :00, :15, :30, :45 past each hour."""
    if seconds <= 0:
        raise ValueError("seconds must be > 0")

    def next_fire() -> float:
        now = time.time()
        nxt = (math.floor((now - offset) / seconds) + 1) * seconds + offset
        return _deadline_in(nxt - now)
    return next_fire


def align_hourly(minute: int = 0, second: int = 0) -> Callable[[], float]:
    """``align_fn`` firing every hour at ``:minute:second`` (local time)."""
    def next_fire() -> float:
        now = datetime.now()
        target = now.replace(minute=minute, second=second, microsecond=0)
        if target <= now:
            target += timedelta(hours=1)
        return _deadline_in((target - now).total_seconds())
    return next_fire


def align_daily(hour: int, minute: int = 0, second: int = 0) -> Callable[[], float]:
    """``align_fn`` firing once a day at ``hour:minute:second`` (local time)."""
    def next_fire() -> float:
        now = datetime.now()
        target = now.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return _deadline_in((target - now).total_seconds())
    return next_fire
