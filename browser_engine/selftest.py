"""``python -m browser_engine doctor`` -- prove this machine can drive Chrome.

Runs entirely offline: it serves the bundled test pages
(``browser_engine/assets/``) on 127.0.0.1, launches a throw-away Chrome
(temporary profile, free port -- never your profiles), and exercises every
engine layer: navigation, page reading, element / text / template matching,
trusted clicks, typing, key chords, hover, waits, scrolling, the occlusion
warning, tabs-free navigation + back, screenshots, the task runner and the
session watcher. Each check prints PASS / FAIL as it runs; exit code 0 means
everything passed.

    python -m browser_engine doctor                 # headless, ~20 s
    python -m browser_engine doctor --headed        # watch it work in a window
    python -m browser_engine doctor --headed --input os   # + macOS Quartz input

Failed checks leave a screenshot + DOM dump in ``logs/doctor/``.
``AssetServer`` is reused by the tests and the examples.
"""
from __future__ import annotations

import contextlib
import functools
import http.server
import importlib
import logging
import platform
import shutil
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from browser_engine.debug import PACKAGE_DIR, log_root
from browser_engine.elements import Element, TextElement

ASSETS_DIR = PACKAGE_DIR / "assets"


# ── local test-page server ────────────────────────────────────────────────────

class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):   # keep test output clean
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


class AssetServer:
    """Serve ``directory`` (default: the bundled test pages) on
    ``127.0.0.1:<free port>`` from a daemon thread::

        with AssetServer() as srv:
            b.goto(srv.url("test_page.html"))
    """

    def __init__(self, directory: str | Path = ASSETS_DIR):
        handler = functools.partial(_QuietHandler, directory=str(directory))
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.port = int(self.httpd.server_address[1])
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True,
                                        name="asset-server")

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def url(self, path: str = "") -> str:
        return self.base_url + path.lstrip("/")

    def start(self) -> "AssetServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self) -> "AssetServer":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()


# ── targets on the bundled test page (also used by tests/ and examples/) ─────

class TestPageEl(Element):
    """Elements of ``assets/test_page.html`` / ``page2.html``."""


class TestPageTxt(TextElement):
    """Text on the bundled test pages."""


INC_BTN = TestPageEl("TP_INC_BTN", "[data-testid='inc']")
COUNT = TestPageEl("TP_COUNT", "#count")
LAST_CLICK = TestPageEl("TP_LAST_CLICK", "#last-click", require_visible=False)
NAME_INPUT = TestPageEl("TP_NAME_INPUT", "#name")
NOTES = TestPageEl("TP_NOTES", "#notes")
SIZE = TestPageEl("TP_SIZE", "#size")
AGREE = TestPageEl("TP_AGREE", "#agree")
SUBMIT_BTN = TestPageEl("TP_SUBMIT_BTN", "#submit-btn")
RESULT = TestPageEl("TP_RESULT", "#result", require_visible=False)
KEYS_INPUT = TestPageEl("TP_KEYS_INPUT", "#keys")
HOVER_BOX = TestPageEl("TP_HOVER_BOX", "#hover-box")
HOVER_STATUS = TestPageEl("TP_HOVER_STATUS", "#hover-status")
DELAY_BTN = TestPageEl("TP_DELAY_BTN", "#delay-btn")
SPINNER = TestPageEl("TP_SPINNER", "#spinner")
LATE_BANNER = TestPageEl("TP_LATE_BANNER", "[data-testid='late-banner']")
COVERED_BTN = TestPageEl("TP_COVERED_BTN", "#covered-btn")
COVERED_STATUS = TestPageEl("TP_COVERED_STATUS", "#covered-status", require_visible=False)
CANVAS = TestPageEl("TP_CANVAS", "#target-canvas")
TO_PAGE2 = TestPageEl("TP_TO_PAGE2", "#to-page2")
BOTTOM_BTN = TestPageEl("TP_BOTTOM_BTN", "#bottom-btn")
BOTTOM_STATUS = TestPageEl("TP_BOTTOM_STATUS", "#bottom-status")
P2_TITLE = TestPageEl("TP_P2_TITLE", "#p2-title")
HEADING_TXT = TestPageTxt("TP_HEADING_TXT", "Browser Engine Test Page")
INCREMENT_TXT = TestPageTxt("TP_INCREMENT_TXT", "Increment", exact=True)
SUBMITTED_TXT = TestPageTxt("TP_SUBMITTED_TXT", "Submitted:")
NEVER_TXT = TestPageTxt("TP_NEVER_TXT", "this text is not on the page")


def until(predicate, *, timeout: float = 3.0, poll: float = 0.05, message: str = "") -> None:
    """Poll ``predicate()`` until truthy, else ``AssertionError(message)``."""
    deadline = time.monotonic() + timeout
    last_exc = None
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception as exc:  # noqa: BLE001 - keep polling
            last_exc = exc
        time.sleep(poll)
    raise AssertionError(message or f"condition not met within {timeout}s"
                         + (f" (last error: {last_exc})" if last_exc else ""))


@contextlib.contextmanager
def capture_logs(name: str = "browser_engine"):
    """Collect log records from logger ``name`` (and children) in a block."""
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Collect(level=logging.DEBUG)
    lg = logging.getLogger(name)
    lg.addHandler(handler)
    try:
        yield records
    finally:
        lg.removeHandler(handler)


# ── the checks ────────────────────────────────────────────────────────────────

@dataclass
class Ctx:
    b: object
    srv: AssetServer
    tmp: Path
    headed: bool
    extra: dict = field(default_factory=dict)

    def home(self) -> None:
        if not self.b.current_url().startswith(self.srv.url("test_page.html")):
            assert self.b.goto(self.srv.url("test_page.html")), "could not (re)load the test page"


def chk_navigate(ctx: Ctx) -> str:
    b = ctx.b
    assert b.goto(ctx.srv.url("test_page.html")), "goto() did not report the page ready"
    assert b.title() == "Browser Engine Test Page", f"unexpected title {b.title()!r}"
    b.evaluate("window.__marker = 42")
    assert b.reload(), "reload() did not finish"
    assert b.evaluate("window.__marker === undefined"), "reload() returned before the new document"
    return b.current_url()


def chk_read_page(ctx: Ctx) -> str:
    page = ctx.b.read_page()
    selectors = [it.get("selector") or "" for it in page.get("interactive", [])]
    assert any("inc" in s for s in selectors), f"increment button missing from outline: {selectors[:8]}"
    assert any(h["text"] == "Browser Engine Test Page" for h in page.get("headings", []))
    assert "Count:" in page.get("text", "")
    assert "Increment" in ctx.b.text(), "page text read-out is missing the button label"
    return (f"{len(page['interactive'])} interactive elements, "
            f"{len(page['headings'])} headings, {page['text_length']} chars of text")


def chk_match(ctx: Ctx) -> str:
    b = ctx.b
    m = b.match(INC_BTN, HEADING_TXT, INCREMENT_TXT, NEVER_TXT)
    assert m.has(INC_BTN).has(HEADING_TXT).has(INCREMENT_TXT).without(NEVER_TXT), m
    rect, dpr = m.raw(INC_BTN), b.device_pixel_ratio()
    assert abs(m[INC_BTN][0] - rect["cx"] * dpr) < 1 and abs(m[INC_BTN][1] - rect["cy"] * dpr) < 1
    assert b.wait_for_element([NEVER_TXT, INC_BTN], timeout=2) is INC_BTN
    return f"frame point {[round(v) for v in m[INC_BTN]]} at dpr {dpr}"


def chk_click(ctx: Ctx) -> str:
    b = ctx.b
    before = int(b.text(COUNT))
    assert b.touch(INC_BTN), "touch() did not resolve the button"
    until(lambda: int(b.text(COUNT)) == before + 1, message="the click did not reach the page")
    assert b.text(LAST_CLICK) == "trusted=true", f"click was not trusted: {b.text(LAST_CLICK)!r}"
    assert b.touch(INCREMENT_TXT), "touch(TextElement) failed"
    until(lambda: int(b.text(COUNT)) == before + 2, message="the TextElement click did not register")
    return "trusted clicks via Element and TextElement"


def chk_fill(ctx: Ctx) -> str:
    b = ctx.b
    assert b.fill(NAME_INPUT, "Ada Lovelace"), f"name field holds {b.value(NAME_INPUT)!r}"
    assert b.fill(NAME_INPUT, "Grace Hopper"), f"refill did not clear: {b.value(NAME_INPUT)!r}"
    assert b.fill(NOTES, "single line note"), f"textarea holds {b.value(NOTES)!r}"
    return "typed + cleared an input and a multi-line textarea"


def chk_select_and_check(ctx: Ctx) -> str:
    b = ctx.b
    assert b.select_option(SIZE, label="Large") == "l", f"size is {b.value(SIZE)!r}"
    assert b.set_checked(AGREE, True), "checkbox did not become checked"
    assert b.attr(AGREE, "checked") is True
    assert b.set_checked(AGREE, False) and b.set_checked(AGREE, True)
    return "select_option + set_checked"


def chk_submit(ctx: Ctx) -> str:
    b = ctx.b
    assert b.touch(SUBMIT_BTN)
    until(lambda: b.has_text(SUBMITTED_TXT), message="form result never appeared")
    text = b.text(RESULT)
    for want in ("name=Grace Hopper", "size=l", "agree=true", "notes=single line note"):
        assert want in text, f"{want!r} missing from {text!r}"
    return text


def chk_keyboard(ctx: Ctx) -> str:
    b = ctx.b
    assert b.touch(KEYS_INPUT)
    b.type_text("Hi!", delay=0.01, jitter=0.0)
    b.press("ArrowLeft")
    b.press("Backspace")                       # removes the "i" -> "H!"
    until(lambda: b.value(KEYS_INPUT) == "H!", message=f"keys input holds {b.value(KEYS_INPUT)!r}")
    keys = b.evaluate("window.__keys") or []
    for want in ("Shift+H", "ArrowLeft", "Backspace"):
        assert want in keys, f"{want} not seen by the page: {keys}"
    b.select_all()
    b.press("Backspace")
    until(lambda: b.value(KEYS_INPUT) == "", message="select_all + Backspace did not clear")
    return "typing, arrows, Backspace, Cmd/Ctrl+A chord"


def chk_hover(ctx: Ctx) -> str:
    b = ctx.b
    assert b.hover(HOVER_BOX)
    until(lambda: b.text(HOVER_STATUS) == "Hovered!", message="mouseenter never fired")
    return "mouseenter fired"


def chk_waits(ctx: Ctx) -> str:
    b = ctx.b
    t0 = time.monotonic()
    assert b.touch(DELAY_BTN)
    assert b.wait_for_element(SPINNER, timeout=2) is SPINNER, "spinner never showed"
    m = b.wait_for(LATE_BANNER, timeout=5)
    assert m.has(LATE_BANNER), "late banner never appeared"
    assert b.wait_until_gone(SPINNER, timeout=3), "spinner never went away"
    return f"banner after {time.monotonic() - t0:.1f}s; spinner gone"


def chk_occlusion(ctx: Ctx) -> str:
    b = ctx.b
    with capture_logs() as records:
        b.touch(COVERED_BTN)
    until(lambda: b.text(COVERED_STATUS) == "overlay got the click")
    assert any("covered" in r.getMessage() for r in records), "no occlusion warning was logged"
    return "warned that an overlay covers the target"


def chk_scroll(ctx: Ctx) -> str:
    b = ctx.b
    b.scroll_to_top()
    assert not b.in_viewport(BOTTOM_BTN), "bottom button unexpectedly visible"
    assert b.touch(BOTTOM_BTN), "touch() did not reach the bottom button"
    until(lambda: b.text(BOTTOM_STATUS).startswith("clicked"), message="bottom click not seen")
    y = b.evaluate("Math.round(scrollY)")
    assert y > 300, f"page only scrolled to {y}"
    b.scroll_to_top()
    assert b.evaluate("scrollY") <= 15, f"scroll_to_top left scrollY={b.evaluate('scrollY')}"
    return f"wheel-scrolled to y={y} to click, then back to top"


def chk_template(ctx: Ctx) -> str:
    import cv2

    from browser_engine.templates import Template

    b = ctx.b
    b.scroll_into_view(CANVAS)
    frame = b.capture_frame()
    rect, dpr = b.find_element(CANVAS), b.device_pixel_ratio()
    # red circle centre is canvas (200, 60); +1 for the canvas border
    cx, cy = (rect["x"] + 1 + 200) * dpr, (rect["y"] + 1 + 60) * dpr
    half = int(38 * dpr)
    crop = frame[int(cy - half):int(cy + half), int(cx - half):int(cx + half)]
    path = ctx.tmp / "selftest_red_x.png"
    cv2.imwrite(str(path), crop)
    tmpl = Template("SELFTEST_RED_X_TMPL", str(path), threshold=0.95)
    m = b.match(tmpl)
    assert m.has(tmpl), "template not found in a fresh capture"
    px, py = m[tmpl]
    assert abs(px - cx) <= 3 * dpr and abs(py - cy) <= 3 * dpr, f"found at {m[tmpl]}, expected {cx:.0f},{cy:.0f}"
    b.evaluate("window.__canvasClick = null")
    assert b.touch(m[tmpl])
    until(lambda: b.evaluate("window.__canvasClick"), message="canvas never saw the click")
    hit = b.evaluate("window.__canvasClick")
    assert abs(hit["x"] - 200) <= 3 and abs(hit["y"] - 60) <= 3, f"click landed at {hit}"
    return f"cut + matched + clicked a template (frame {round(px)},{round(py)})"


def chk_navigation(ctx: Ctx) -> str:
    b = ctx.b
    b.scroll_into_view(TO_PAGE2)
    with b.expect_navigation() as nav:
        assert b.touch(TO_PAGE2)
    assert nav.ok, "clicking the link did not load page 2"
    assert b.wait_for_element(P2_TITLE, timeout=5) is P2_TITLE
    assert b.text("#came-from") == "from=test"
    rows = b.table("#data")
    assert rows and rows[0] == ["Item", "Price", "Stock"] and len(rows) == 4, rows
    assert b.back(), "back() did not finish"
    assert b.current_url_is(ctx.srv.url("test_page.html")), b.current_url()
    return f"link -> page 2 (table {len(rows)} rows) -> back"


def chk_screenshots(ctx: Ctx) -> str:
    import cv2

    b = ctx.b
    path = b.screenshot(ctx.tmp / "viewport.png")
    img = cv2.imread(path)
    vp = b.dom.viewport()
    want_w = round(vp["w"] * vp["dpr"])
    assert img is not None and abs(img.shape[1] - want_w) <= 2, f"{img.shape if img is not None else None} vs {want_w}"
    files = b.debug_dump("doctor", out_dir=ctx.tmp)
    assert Path(files.get("html", "")).is_file() and Path(files.get("image", "")).is_file(), files
    return f"viewport {img.shape[1]}x{img.shape[0]} px; debug dump written"


def chk_tasks(ctx: Ctx) -> str:
    from browser_engine.tasks import TaskSpec, _params_of, coerce_params, discover_tasks, run_task

    def form_flow(b, name: str = "Tess", agree: bool = True, size: str = "m") -> dict:
        if not b.fill(NAME_INPUT, name):
            return {"ok": False, "reason": "name_not_filled"}
        b.select_option(SIZE, value=size)
        b.set_checked(AGREE, agree)
        b.touch(SUBMIT_BTN)
        if not b.wait_for_text("Submitted:", timeout=3):
            return {"ok": False, "reason": "no_result"}
        return {"ok": True, "result": b.text(RESULT)}

    ctx.home()
    spec = TaskSpec("selftest.form", form_flow, "", None, __name__, _params_of(form_flow))
    params = coerce_params(spec, {"name": "Tess Task", "agree": "false", "size": "s"})
    assert params == {"name": "Tess Task", "agree": False, "size": "s"}, params
    result = run_task(spec, ctx.b, params=params, history=False, dump_on_failure=False)
    assert result.get("ok"), result
    assert "name=Tess Task" in result["result"] and "agree=false" in result["result"], result
    tasks = discover_tasks()
    from browser_engine.tasks import import_errors
    errors = import_errors()
    assert not errors, f"flows/ import errors: {errors}"
    return f"run_task ok in {result['elapsed']}s; {len(tasks)} task(s) discovered in flows/"


def chk_session(ctx: Ctx) -> str:
    from browser_engine.session import BrowserSession

    ctx.home()
    b = ctx.b
    b.evaluate("var x=document.getElementById('late-banner'); if (x) x.remove();")
    fired = {"dom": 0, "periodic": 0, "url": 0}

    def bump(key):
        return lambda _session, _matched: fired.__setitem__(key, fired[key] + 1)

    s = BrowserSession("doctor", browser=b, poll_interval=0.25, log_page_changes=False,
                       debug_dir=ctx.tmp / "session")
    s.add_dom_listener(LATE_BANNER, bump("dom"), cooldown=60)
    s.add_periodic_task("tick", 0.5, bump("periodic"), initial_delay=0)
    s.add_url_listener(lambda url: "page2" in url, bump("url"))
    s.start()
    try:
        s.run_exclusive(lambda sess, _m: sess.browser.touch(DELAY_BTN))
        until(lambda: fired["dom"] >= 1, timeout=6, message="DOM listener never fired")
        until(lambda: fired["periodic"] >= 2, timeout=4, message="periodic task did not repeat")
        s.run_exclusive(lambda sess, _m: sess.browser.goto(ctx.srv.url("page2.html")))
        until(lambda: fired["url"] >= 1, timeout=4, message="URL listener never fired")
    finally:
        s.stop()
    return f"dom x{fired['dom']}, periodic x{fired['periodic']}, url x{fired['url']}"


def chk_window(ctx: Ctx) -> str:
    b = ctx.b
    before = b.window_bounds()
    want = (70, 70, 70 + 1180, 70 + 760)
    after = b.set_window_bounds(want)
    assert abs(after["width"] - 1180) <= 20 and abs(after["height"] - 760) <= 20, after
    return (f"{before['width']}x{before['height']} -> {after['width']}x{after['height']} "
            f"at ({after['left']},{after['top']})")


def chk_os_input(ctx: Ctx) -> str:
    from browser_engine.inputs import ACCESSIBILITY_HELP, accessibility_trusted

    if accessibility_trusted() is False:
        raise AssertionError(ACCESSIBILITY_HELP)
    b = ctx.b
    ctx.home()
    b.set_input_method("os")
    try:
        b.scroll_to_top()
        before = int(b.text(COUNT))
        assert b.touch(INC_BTN)
        until(lambda: int(b.text(COUNT)) == before + 1, message="Quartz click did not reach the page")
        assert b.fill(NAME_INPUT, "Typed by Quartz"), f"name holds {b.value(NAME_INPUT)!r}"
        cal = getattr(b.input, "calibration", None) or {}
    finally:
        b.set_input_method("cdp")
    measured = cal.get("measured")
    return f"click + typing via CGEventPost; map {tuple(round(v, 3) for v in measured) if measured else 'estimated'}"


CHECKS = [
    ("navigate + reload", chk_navigate),
    ("read the page", chk_read_page),
    ("match elements + text", chk_match),
    ("click (trusted)", chk_click),
    ("fill inputs", chk_fill),
    ("select + checkbox", chk_select_and_check),
    ("submit form", chk_submit),
    ("keyboard", chk_keyboard),
    ("hover", chk_hover),
    ("wait for / until gone", chk_waits),
    ("occlusion warning", chk_occlusion),
    ("scroll + scroll into view", chk_scroll),
    ("template match + click", chk_template),
    ("link navigation + back", chk_navigation),
    ("screenshots + debug dump", chk_screenshots),
    ("task runner", chk_tasks),
    ("session watcher", chk_session),
]


# ── report ───────────────────────────────────────────────────────────────────

class Report:
    def __init__(self, stream=None):
        self.rows: list[tuple[str, str, str, float]] = []
        self.stream = stream or sys.stdout

    def add(self, name: str, status: str, detail: str = "", seconds: float = 0.0) -> None:
        self.rows.append((name, status, detail, seconds))
        timing = f"{seconds:5.1f}s " if seconds else "       "
        print(f"  [{status}] {timing}{name}: {detail}", file=self.stream, flush=True)

    def check(self, name: str, fn, ctx: Ctx | None, *, verbose: bool = False) -> bool:
        started = time.perf_counter()
        try:
            detail = fn(ctx) or ""
            self.add(name, "PASS", str(detail), time.perf_counter() - started)
            return True
        except Exception as exc:  # noqa: BLE001 - report, keep going
            msg = str(exc) if isinstance(exc, AssertionError) and str(exc) else f"{type(exc).__name__}: {exc}"
            self.add(name, "FAIL", msg, time.perf_counter() - started)
            if verbose:
                traceback.print_exc()
            if ctx is not None:
                with contextlib.suppress(Exception):
                    files = ctx.b.debug_dump(label=name.replace(" ", "-"),
                                             out_dir=log_root() / "doctor")
                    if files:
                        print(f"           debug dump: {files.get('image')}", file=self.stream)
            return False

    @property
    def failures(self) -> list[str]:
        return [r[0] for r in self.rows if r[1] == "FAIL"]

    def summary(self) -> str:
        n_pass = sum(1 for r in self.rows if r[1] == "PASS")
        if self.failures:
            return f"{n_pass} passed, {len(self.failures)} FAILED: {', '.join(self.failures)}"
        return f"all {n_pass} checks passed"


def _env_checks(report: Report, input_method: str) -> bool:
    """Interpreter / packages / Chrome / permissions. Returns False if fatal."""
    fatal = False
    ok_py = sys.version_info >= (3, 10)
    report.add("python", "PASS" if ok_py else "FAIL",
               f"{platform.python_version()} at {sys.executable}"
               + ("" if ok_py else " -- need 3.10+ (macOS: brew install python@3.12)"))
    fatal |= not ok_py
    for module, pip_name, needed in (("websocket", "websocket-client", True),
                                     ("psutil", "psutil", True),
                                     ("numpy", "numpy", True),
                                     ("cv2", "opencv-python", True)):
        try:
            mod = importlib.import_module(module)
            report.add(f"import {module}", "PASS", str(getattr(mod, "__version__", "")))
        except Exception as exc:  # noqa: BLE001
            report.add(f"import {module}", "FAIL", f"{exc} -- pip install {pip_name}")
            fatal |= needed and module == "websocket"
    if sys.platform == "darwin":
        from browser_engine.inputs import accessibility_trusted
        try:
            importlib.import_module("Quartz")
            importlib.import_module("AppKit")
            report.add("import pyobjc (Quartz, AppKit)", "PASS", "for input_method='os'")
        except Exception as exc:  # noqa: BLE001
            status = "FAIL" if input_method == "os" else "WARN"
            report.add("import pyobjc (Quartz, AppKit)", status,
                       f"{exc} -- pip install pyobjc-framework-Quartz pyobjc-framework-Cocoa "
                       "(only needed for input_method='os')")
        trusted = accessibility_trusted()
        if trusted is True:
            report.add("macOS Accessibility", "PASS", "this terminal may post input events")
        else:
            status = "FAIL" if input_method == "os" else "INFO"
            report.add("macOS Accessibility", status,
                       "not granted -- only needed for input_method='os' (see docs/SETUP_MAC.md)")
    from browser_engine.launcher import CHROME_NOT_FOUND_HELP, find_chrome
    chrome = find_chrome()
    report.add("find Chrome", "PASS" if chrome else "FAIL", chrome or CHROME_NOT_FOUND_HELP)
    fatal |= chrome is None
    try:
        from browser_engine.dom_reader import endpoint_up
        from browser_engine.launcher import user_data_dir_for_port
        from browser_engine.profiles import list_profiles, same_path
        for prof in list_profiles():
            if "error" in prof:
                report.add(f"profile {prof['name']}", "WARN", prof["error"])
                continue
            state = "not running"
            status = "INFO"
            if endpoint_up(prof["port"]):
                owner = user_data_dir_for_port(prof["port"])
                if owner and not same_path(owner, prof["user_data_dir"]):
                    state, status = f"port taken by another Chrome ({owner})", "WARN"
                else:
                    state = "running"
            report.add(f"profile {prof['name']}", status,
                       f"port {prof['port']}, {prof['user_data_dir']} -- {state}")
    except Exception as exc:  # noqa: BLE001
        report.add("profiles", "WARN", f"could not read profiles: {exc}")
    return not fatal


def run_doctor(*, headed: bool = False, input_method: str = "cdp", keep_open: bool = False,
               verbose: bool = False, only: list[str] | None = None) -> int:
    """Run every check; print a report; return the process exit code."""
    from browser_engine.launcher import launch_temp_browser

    if input_method == "os" and not headed:
        print("note: --input os needs a visible window -- running headed", flush=True)
        headed = True
    print(f"browser_engine doctor -- {platform.system()} {platform.release()} "
          f"({platform.machine()}), {'headed' if headed else 'headless'}", flush=True)
    report = Report()
    print("Environment:", flush=True)
    if not _env_checks(report, input_method):
        print(f"\nRESULT: {report.summary()} -- fix the environment first.", flush=True)
        return 1

    print("Engine (offline test page, throw-away Chrome profile):", flush=True)
    tmp = Path(tempfile.mkdtemp(prefix="browser-engine-doctor-"))
    try:
        with AssetServer() as srv:
            started = time.perf_counter()
            try:
                b = launch_temp_browser(headless=not headed, name="doctor",
                                        bounds=(60, 60, 60 + 1280, 60 + 860) if headed else None)
            except Exception as exc:  # noqa: BLE001
                report.add("launch Chrome", "FAIL", f"{type(exc).__name__}: {exc}",
                           time.perf_counter() - started)
                print(f"\nRESULT: {report.summary()}", flush=True)
                return 1
            from browser_engine.dom_reader import browser_version
            version = browser_version(b.port).get("Browser", "?")
            report.add("launch Chrome", "PASS",
                       f"{version}, pid {b.process.pid}, port {b.port}",
                       time.perf_counter() - started)
            ctx = Ctx(b=b, srv=srv, tmp=tmp, headed=headed)
            try:
                checks = list(CHECKS)
                if headed:
                    checks.append(("window bounds", chk_window))
                if input_method == "os":
                    checks.append(("os input (Quartz)", chk_os_input))
                for name, fn in checks:
                    if only and not any(o.lower() in name.lower() for o in only):
                        continue
                    report.check(name, fn, ctx, verbose=verbose)
            finally:
                if keep_open:
                    print(f"\nbrowser left open: port {b.port}, pid {b.process.pid} "
                          f"(temporary profile {b.process.user_data_dir})", flush=True)
                else:
                    b.quit()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\nRESULT: {report.summary()}", flush=True)
    return 0 if not report.failures else 1
