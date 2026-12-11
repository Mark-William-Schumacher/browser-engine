"""Find, launch and attach to Chrome -- the engine's front door.

* :func:`open_browser` (alias ``get_browser`` / ``getBrowser``) -- give it a
  profile name from ``profiles.json``: attaches to that profile's Chrome if it
  is already running on its DevTools port, otherwise launches it, waits for the
  first page, applies the window bounds, and returns a ready
  :class:`~browser_engine.browser.Browser`.
* :func:`launch_temp_browser` -- a throw-away Chrome (temporary profile, free
  port, headless by default) for tests and one-off reads; ``b.quit()`` deletes
  the profile.
* :func:`launch_chrome` / :class:`ChromeProcess` -- the raw launcher.

Chrome is started directly (no helper app). On macOS/Linux it gets its own
session (``start_new_session``) so stopping the Python process -- an IDE's Stop
button, Ctrl+C -- leaves the browser window open for the next attach.

Safety: before attaching to a port, the owning Chrome's ``--user-data-dir`` is
compared with the profile's; a mismatch (some other Chrome on that port) is
refused rather than hijacked. Only processes this module started are killed.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from browser_engine.browser import Browser
from browser_engine.debug import library_logger, log_root
from browser_engine.dom_reader import (
    DomReaderError, browser_command, endpoint_up, list_targets, open_new_tab,
)
from browser_engine.profiles import resolve_profile, same_path

log = library_logger("browser_engine.launcher")


class BrowserUnavailable(RuntimeError):
    """:func:`open_browser` could not attach to or launch a ready browser."""


@dataclass(frozen=True)
class StatusUpdate:
    """One step of :func:`open_browser`'s progress (``on_status`` callback).

    ``stage``: resolving | probing | attaching | launching | waiting_page |
    resizing | ready. ``str(update)`` is the human line."""

    stage: str
    message: str
    profile: str

    def __str__(self) -> str:
        return self.message


# ── finding Chrome ────────────────────────────────────────────────────────────

_MAC_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta",
    "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
)
_WIN_CANDIDATES = (
    r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
    r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    r"%PROGRAMFILES%\Chromium\Application\chrome.exe",
)
_LINUX_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                "chrome")

CHROME_NOT_FOUND_HELP = (
    "Google Chrome was not found. Install it (macOS: `brew install --cask google-chrome` "
    "or https://www.google.com/chrome/), or point BROWSER_ENGINE_CHROME at the binary, "
    "e.g. export BROWSER_ENGINE_CHROME='/Applications/Google Chrome.app/Contents/MacOS/"
    "Google Chrome'.")


def find_chrome() -> str | None:
    """Path of the Chrome (or Chromium) binary, or ``None``.
    ``$BROWSER_ENGINE_CHROME`` (or ``$CHROME_PATH``) wins when set."""
    env = os.environ.get("BROWSER_ENGINE_CHROME") or os.environ.get("CHROME_PATH")
    if env:
        path = Path(os.path.expandvars(env)).expanduser()
        if path.is_file():
            return str(path)
        log.warning("BROWSER_ENGINE_CHROME=%s does not exist -- searching the usual places",
                    env)
    if sys.platform == "darwin":
        candidates = [Path(c).expanduser() for c in _MAC_CANDIDATES]
    elif os.name == "nt":
        candidates = [Path(os.path.expandvars(c)) for c in _WIN_CANDIDATES]
    else:
        candidates = [Path(p) for p in (shutil.which(n) for n in _LINUX_NAMES) if p]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


# ── ports + processes ─────────────────────────────────────────────────────────

def free_port() -> int:
    """An unused TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def port_in_use(port: int) -> bool:
    """Is anything listening on 127.0.0.1:``port``?"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", int(port))) == 0


def pid_for_port(port: int) -> int | None:
    """PID of the Chrome browser process serving DevTools on ``port``.

    CDP ``SystemInfo.getProcessInfo`` first (cross-platform, no privileges),
    then ``psutil.net_connections`` (Windows/Linux), then ``lsof`` (macOS)."""
    with contextlib.suppress(Exception):
        info = browser_command(port, "SystemInfo.getProcessInfo", timeout=3.0)
        for proc in info.get("processInfo", []):
            if proc.get("type") == "browser" and proc.get("id"):
                return int(proc["id"])
    with contextlib.suppress(Exception):
        import psutil
        for conn in psutil.net_connections(kind="tcp"):
            if (conn.status == psutil.CONN_LISTEN and conn.laddr
                    and conn.laddr.port == int(port) and conn.pid):
                return int(conn.pid)
    if os.name != "nt" and shutil.which("lsof"):
        with contextlib.suppress(Exception):
            out = subprocess.run(["lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"],
                                 capture_output=True, text=True, timeout=5)
            for token in out.stdout.split():
                if token.isdigit():
                    return int(token)
    return None


def cmdline_for_pid(pid: int | None) -> list[str]:
    if not pid:
        return []
    with contextlib.suppress(Exception):
        import psutil
        return psutil.Process(pid).cmdline()
    return []


def user_data_dir_for_port(port: int) -> str | None:
    """``--user-data-dir`` of the Chrome on ``port`` (``None`` if unknown)."""
    args = cmdline_for_pid(pid_for_port(port))
    for i, arg in enumerate(args):
        if arg.startswith("--user-data-dir="):
            return arg.split("=", 1)[1].strip('"')
        if arg == "--user-data-dir" and i + 1 < len(args):
            return args[i + 1]
    return None


def _kill_tree(pid: int, timeout: float = 5.0) -> None:
    """Kill ``pid`` and its children (only ever called for PIDs we started)."""
    try:
        import psutil
        proc = psutil.Process(pid)
        procs = proc.children(recursive=True) + [proc]
        for p in procs:
            with contextlib.suppress(Exception):
                p.kill()
        psutil.wait_procs(procs, timeout=timeout)
    except Exception:  # noqa: BLE001 - already gone / psutil missing
        with contextlib.suppress(Exception):
            os.kill(pid, 9)


# ── launching ────────────────────────────────────────────────────────────────

DEFAULT_ARGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--hide-crash-restore-bubble",
    # keep timers / rendering alive while the window is covered or unfocused
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling",
)


class ChromeProcess:
    """A Chrome this module launched: ``pid``, ``port``, ``user_data_dir``.
    :meth:`stop` closes it (CDP ``Browser.close``, then a kill of OUR process
    tree if needed) and deletes a temporary profile."""

    def __init__(self, popen: subprocess.Popen, port: int, user_data_dir: str, *,
                 temp: bool = False, headless: bool = False, args: list[str] | None = None):
        self.popen = popen
        self.port = int(port)
        self.user_data_dir = user_data_dir
        self.temp = temp
        self.headless = headless
        self.args = list(args or [])

    @property
    def pid(self) -> int:
        return self.popen.pid

    def alive(self) -> bool:
        return self.popen.poll() is None

    @property
    def returncode(self) -> int | None:
        return self.popen.poll()

    def stop(self, *, timeout: float = 10.0) -> None:
        if self.alive():
            if endpoint_up(self.port):
                with contextlib.suppress(Exception):
                    browser_command(self.port, "Browser.close", timeout=5.0)
            try:
                self.popen.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                log.warning("Chrome pid %s did not exit in %.0fs -- killing it", self.pid, timeout)
                _kill_tree(self.pid)
        if self.temp:
            self.cleanup()

    def cleanup(self) -> None:
        """Delete a temporary profile folder (retries: Windows holds files briefly)."""
        if not self.temp:
            return
        for _ in range(10):
            shutil.rmtree(self.user_data_dir, ignore_errors=True)
            if not Path(self.user_data_dir).exists():
                return
            time.sleep(0.3)
        log.debug("could not fully delete temp profile %s", self.user_data_dir)

    def __repr__(self) -> str:
        return (f"<ChromeProcess pid={self.pid} port={self.port} "
                f"alive={self.alive()} temp={self.temp}>")


def chrome_args(port: int, user_data_dir: str, *, url: str | None = None,
                headless: bool = False, bounds=None, window_size=None,
                extra_args=(), mock_keychain: bool = False,
                chrome_path: str | None = None) -> list[str]:
    """The full Chrome command line :func:`launch_chrome` runs."""
    exe = chrome_path or find_chrome()
    if not exe:
        raise BrowserUnavailable(CHROME_NOT_FOUND_HELP)
    args = [exe, f"--remote-debugging-port={int(port)}", f"--user-data-dir={user_data_dir}",
            *DEFAULT_ARGS]
    if mock_keychain and sys.platform == "darwin":
        args.append("--use-mock-keychain")      # no macOS keychain prompt for throw-away profiles
    if headless:
        args.append("--headless=new")
    if bounds:
        left, top, right, bottom = bounds
        args += [f"--window-position={int(left)},{int(top)}",
                 f"--window-size={int(right - left)},{int(bottom - top)}"]
    elif window_size:
        args.append(f"--window-size={int(window_size[0])},{int(window_size[1])}")
    args += [str(a) for a in (extra_args or ())]
    args.append(url or "about:blank")
    return args


def launch_chrome(port: int, user_data_dir: str | os.PathLike, *, url: str | None = None,
                  headless: bool = False, bounds=None, window_size=None, extra_args=(),
                  chrome_path: str | None = None, temp: bool = False,
                  mock_keychain: bool | None = None, detach: bool = True) -> ChromeProcess:
    """Start Chrome with remote debugging on ``port`` and profile folder
    ``user_data_dir`` (created if needed). Returns immediately -- use
    :func:`open_browser` for the wait-until-ready logic."""
    if port_in_use(port):
        raise BrowserUnavailable(f"port {port} is already in use -- cannot launch Chrome on it")
    udd = Path(user_data_dir).expanduser()
    udd.mkdir(parents=True, exist_ok=True)
    args = chrome_args(port, str(udd), url=url, headless=headless, bounds=bounds,
                       window_size=window_size, extra_args=extra_args,
                       mock_keychain=temp if mock_keychain is None else mock_keychain,
                       chrome_path=chrome_path)
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL, "close_fds": True}
    if detach:
        if os.name == "nt":
            kwargs["creationflags"] = (subprocess.DETACHED_PROCESS
                                       | subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            kwargs["start_new_session"] = True
    log.info("launching Chrome: port %d, profile %s%s", port, udd,
             " (headless)" if headless else "")
    popen = subprocess.Popen(args, **kwargs)
    return ChromeProcess(popen, port, str(udd), temp=temp, headless=headless, args=args)


def _wait_for_page_target(browser: Browser, deadline: float,
                          proc: ChromeProcess | None = None) -> None:
    """Attach ``browser``'s DOM socket once Chrome exposes a page target
    (opening a blank tab if Chrome is up with no tab at all)."""
    opened_blank = False
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if proc is not None and not proc.alive() and not endpoint_up(browser.port):
            break
        try:
            if not list_targets(browser.port):
                if not opened_blank:
                    open_new_tab(browser.port, "about:blank")
                    opened_blank = True
                time.sleep(0.3)
                continue
            browser.attach_dom()
            return
        except Exception as exc:  # noqa: BLE001 - still starting
            last_error = exc
            time.sleep(0.3)
    raise BrowserUnavailable(f"Chrome on port {browser.port} never exposed a page tab "
                             f"({last_error or 'timed out'})")


def _apply_bounds(browser: Browser, bounds, status) -> None:
    try:
        current = browser.window_bounds()
        want = tuple(int(v) for v in bounds)
        have = (current["left"], current["top"], current["right"], current["bottom"])
        if current["state"] == "normal" and have == want:
            return
        actual = browser.set_window_bounds(want)
        status("resizing", f"window set to {(actual['left'], actual['top'], actual['right'], actual['bottom'])}")
    except Exception as exc:  # noqa: BLE001
        status("resizing", f"could not set window bounds: {exc}")


def open_browser(profile: str | dict | None = None, *, url: str | None = None,
                 headless: bool | None = None, attach_only: bool = False,
                 launch_timeout: float = 40.0, input_method: str | None = None,
                 on_status: Callable[[StatusUpdate], None] | None = None,
                 logger=None, bounds=None, resize: bool = True,
                 port: int | None = None, user_data_dir: str | None = None,
                 extra_args=None) -> Browser:
    """Return a ready :class:`Browser` for a named profile (default
    ``"default"``, see ``profiles.json``).

    Attaches to the profile's Chrome if one is already serving its DevTools
    port, else launches it. Blocks until the page has loaded. Then applies the
    profile's window ``bounds`` (both paths; ``resize=False`` to skip) and, if
    ``url`` is given, navigates there.

    Overrides: ``port`` / ``user_data_dir`` / ``headless`` / ``bounds`` /
    ``input_method`` / ``extra_args`` replace the profile's values for this
    call. ``attach_only=True`` never launches. Progress is logged and, when
    given, reported to ``on_status(StatusUpdate)``. Failures raise
    :class:`BrowserUnavailable`."""
    try:
        spec = dict(profile) if isinstance(profile, dict) else resolve_profile(profile)
    except (KeyError, ValueError) as exc:
        raise BrowserUnavailable(str(exc)) from exc
    name = spec.get("name") or "custom"
    port = int(port or spec["port"])
    udd = user_data_dir or spec["user_data_dir"]
    headless = spec.get("headless", False) if headless is None else headless
    bounds = bounds if bounds is not None else spec.get("bounds")
    method = input_method or spec.get("input_method") or "cdp"
    extra = list(extra_args if extra_args is not None else spec.get("extra_args") or [])
    spec.update({"port": port, "user_data_dir": udd, "headless": headless,
                 "bounds": bounds, "input_method": method, "extra_args": extra})

    def status(stage: str, message: str) -> None:
        log.info("[%s] %s", name, message)
        if on_status is not None:
            on_status(StatusUpdate(stage, message, name))

    status("resolving", f"profile '{name}' -> port {port}, {udd}")
    browser = Browser(port, input_method=method, logger=logger, name=name)
    browser.profile = spec
    browser.debug_dir = log_root() / name
    launched = False

    status("probing", f"checking for a running Chrome on port {port}")
    if endpoint_up(port):
        owner = user_data_dir_for_port(port)
        if owner is None:
            log.warning("[%s] could not read the profile folder of the Chrome on port %d "
                        "-- attaching without that safety check", name, port)
        elif not same_path(owner, udd):
            raise BrowserUnavailable(
                f"port {port} is served by another Chrome (profile folder {owner}), not "
                f"'{name}' ({udd}). Not attaching to it. Close that Chrome, or give "
                f"'{name}' another port in profiles.local.json.")
        status("attaching", f"attaching to the running Chrome on port {port}")
        _wait_for_page_target(browser, time.monotonic() + 15.0)
    else:
        if attach_only:
            raise BrowserUnavailable(f"no Chrome running for '{name}' on port {port} "
                                     "(attach_only=True)")
        status("launching", f"launching Chrome for '{name}'")
        proc = launch_chrome(port, udd, url=url or spec.get("url"), headless=headless,
                             bounds=None if headless else bounds,
                             window_size=(1280, 900) if headless else None,
                             extra_args=extra, chrome_path=spec.get("chrome_path"))
        browser.process = proc
        launched = True
        status("waiting_page", "waiting for the DevTools endpoint and the first page")
        deadline = time.monotonic() + launch_timeout
        while time.monotonic() < deadline and not endpoint_up(port):
            if not proc.alive():
                time.sleep(0.5)
                if endpoint_up(port):
                    break
                raise BrowserUnavailable(
                    f"Chrome exited (code {proc.returncode}) without opening port {port}. "
                    f"Most likely the profile folder {udd} is already open in another Chrome "
                    "window that was started WITHOUT the debug port (Chrome hands the launch "
                    "to it and exits). Close that window and retry.")
            time.sleep(0.25)
        if not endpoint_up(port):
            raise BrowserUnavailable(f"Chrome for '{name}' launched but port {port} never "
                                     f"came up within {launch_timeout:.0f}s")
        _wait_for_page_target(browser, deadline, proc)
        if not browser.wait_ready(timeout=max(5.0, deadline - time.monotonic())):
            status("waiting_page", "first page still not 'complete' -- continuing anyway")

    if bounds and resize and not headless:
        _apply_bounds(browser, bounds, status)
    if url and not launched:
        status("ready", f"navigating to {url}")
        if not browser.goto(url, timeout=25):
            status("ready", f"navigation to {url} did not finish loading -- continuing")
    status("ready", f"browser ready on {browser.current_url()}")
    return browser


get_browser = open_browser
getBrowser = open_browser


def launch_temp_browser(*, url: str | None = None, headless: bool = True,
                        input_method: str = "cdp", bounds=None,
                        window_size: tuple[int, int] = (1280, 900), extra_args=(),
                        launch_timeout: float = 40.0, logger=None,
                        name: str = "temp") -> Browser:
    """A throw-away Chrome: fresh temporary profile, free port, headless by
    default. ``b.quit()`` closes it and deletes the profile."""
    udd = tempfile.mkdtemp(prefix="browser-engine-")
    port = free_port()
    proc = launch_chrome(port, udd, url=url, headless=headless,
                         bounds=None if headless else bounds,
                         window_size=window_size if (headless or not bounds) else None,
                         extra_args=extra_args, temp=True)
    browser = Browser(port, input_method=input_method, logger=logger, name=name)
    browser.process = proc
    browser.debug_dir = log_root() / name
    deadline = time.monotonic() + launch_timeout
    try:
        while time.monotonic() < deadline and not endpoint_up(port):
            if not proc.alive():
                raise BrowserUnavailable(f"temporary Chrome exited early (code {proc.returncode})")
            time.sleep(0.2)
        if not endpoint_up(port):
            raise BrowserUnavailable(f"temporary Chrome never opened port {port}")
        _wait_for_page_target(browser, deadline, proc)
        browser.wait_ready(timeout=max(5.0, deadline - time.monotonic()))
    except Exception:
        proc.stop(timeout=5)
        raise
    return browser


def close_profile(profile: str | None = None, *, timeout: float = 10.0) -> bool:
    """Gracefully close the Chrome running for ``profile`` (CDP ``Browser.close``
    -- only after checking the port really belongs to that profile's folder).
    Returns whether the port went down (``True`` if nothing was running)."""
    spec = resolve_profile(profile)
    port = spec["port"]
    if not endpoint_up(port):
        return True
    owner = user_data_dir_for_port(port)
    if owner is not None and not same_path(owner, spec["user_data_dir"]):
        raise BrowserUnavailable(f"port {port} belongs to another Chrome ({owner}); not closing it")
    with contextlib.suppress(Exception):
        browser_command(port, "Browser.close", timeout=5.0)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and endpoint_up(port):
        time.sleep(0.2)
    return not endpoint_up(port)


def attach(port: int, **kwargs) -> Browser:
    """``Browser.attach(port, ...)`` -- for a Chrome you started yourself."""
    try:
        return Browser.attach(port, **kwargs)
    except DomReaderError as exc:
        raise BrowserUnavailable(str(exc)) from exc
