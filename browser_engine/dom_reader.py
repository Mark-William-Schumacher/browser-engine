"""Minimal Chrome DevTools Protocol (CDP) client.

Attaches to a Chrome launched with ``--remote-debugging-port`` (loopback only)
and talks to ONE page target over a raw websocket. This is the engine's eyes:
the rendered DOM, element geometry, readiness, page text, screenshots.

Posture (carried over from the Windows engine, keep it):

* **Never enable a CDP domain** (``Runtime.enable`` / ``Page.enable`` /
  ``DOM.enable`` / ``Network.enable``). An enabled ``Runtime`` domain is the
  signal common anti-bot CDP checks look for. Every read is a one-shot
  ``Runtime.evaluate`` (works without enabling anything); screenshots are a
  one-shot ``Page.captureScreenshot``. The only exception is the opt-in debug
  helper :meth:`DomReader.add_init_script` (used by ``Browser.override``).
* ``suppress_origin=True`` on the websocket upgrade, so Chrome accepts the
  connection without the fingerprintable ``--remote-allow-origins`` flag.

Input (mouse / keyboard) is dispatched by ``browser_engine.inputs`` -- the CDP
backend sends ``Input.dispatch*Event`` over this same socket via :meth:`send`.

Browser-level commands (window bounds, closing Chrome) go over the separate
browser endpoint: :func:`browser_command`.
"""
from __future__ import annotations

import base64
import contextlib
import http.client
import json
import threading
import time
from typing import Any
from urllib.parse import quote

from websocket import WebSocket, create_connection

CDP_HTTP_TIMEOUT = 5.0
CDP_WS_TIMEOUT = 10.0


class DomReaderError(RuntimeError):
    """Raised when a CDP call fails or a page evaluation throws."""


# ── HTTP endpoints (/json/*) ─────────────────────────────────────────────────

def _http(port: int, method: str, path: str) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=CDP_HTTP_TIMEOUT)
    try:
        conn.request(method, path)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _http_get_json(port: int, path: str) -> Any:
    status, body = _http(port, "GET", path)
    if status != 200:
        raise DomReaderError(f"CDP GET {path} -> HTTP {status}: {body[:200]!r}")
    return json.loads(body)


def list_targets(port: int) -> list[dict]:
    """The inspectable page targets (tabs) on ``port`` -- newest first."""
    targets = _http_get_json(port, "/json")
    return [
        target for target in targets
        if target.get("type") == "page"
        and target.get("webSocketDebuggerUrl")
        and not str(target.get("url", "")).startswith("devtools://")
    ]


def browser_version(port: int) -> dict:
    """``/json/version`` -- a cheap liveness probe for the debug port. Has
    ``Browser`` (e.g. ``Chrome/131.0...``) and ``webSocketDebuggerUrl``."""
    return _http_get_json(port, "/json/version")


def endpoint_up(port: int) -> bool:
    """``True`` when something answers ``/json/version`` on ``port``."""
    try:
        browser_version(port)
        return True
    except Exception:  # noqa: BLE001
        return False


def wait_for_endpoint(port: int, timeout: float, *, poll: float = 0.3) -> bool:
    """Poll ``/json/version`` until it answers or ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while True:
        if endpoint_up(port):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)


def close_target(port: int, target_id: str) -> bool:
    """Close one tab (``GET /json/close/<id>``). Returns success."""
    status, _ = _http(port, "GET", f"/json/close/{target_id}")
    return 200 <= status < 300


def open_new_tab(port: int, url: str = "about:blank") -> dict:
    """Open a new tab at ``url``; returns its target info dict.

    **Must be a PUT** -- since Chrome 111 ``/json/new`` answers GET with 405."""
    path = f"/json/new?{quote(url, safe='')}"
    status, body = _http(port, "PUT", path)
    if status != 200:
        raise DomReaderError(f"CDP PUT {path} -> HTTP {status}: {body[:200]!r}")
    return json.loads(body)


def activate_target(port: int, target_id: str) -> bool:
    """Bring one tab to the front of its window (``GET /json/activate/<id>``)."""
    status, _ = _http(port, "GET", f"/json/activate/{target_id}")
    return 200 <= status < 300


def _ws_connect(url: str, timeout: float) -> WebSocket:
    return create_connection(url, timeout=timeout, suppress_origin=True,
                             enable_multithread=True)


def _ws_call(ws: WebSocket, msg_id: int, method: str, params: dict | None,
             timeout: float) -> dict:
    ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DomReaderError(f"timed out waiting for CDP reply to {method}")
        ws.settimeout(remaining)
        frame = json.loads(ws.recv())
        if frame.get("id") != msg_id:
            continue          # an event or a stale reply -- we enable no domains
        if "error" in frame:
            raise DomReaderError(f"CDP {method} error: {frame['error']}")
        return frame.get("result", {})


def browser_command(port: int, method: str, params: dict | None = None, *,
                    timeout: float = CDP_WS_TIMEOUT) -> dict:
    """Send ONE command to the **browser** endpoint (not a tab) and return its
    result -- e.g. ``Browser.getWindowForTarget`` / ``Browser.setWindowBounds``
    / ``Browser.close``. Opens and closes its own short-lived websocket."""
    url = browser_version(port).get("webSocketDebuggerUrl")
    if not url:
        raise DomReaderError(f"no browser websocket on port {port}")
    ws = _ws_connect(url, timeout)
    try:
        return _ws_call(ws, 1, method, params, timeout)
    finally:
        with contextlib.suppress(Exception):
            ws.close()


def reload_target(target: dict, *, timeout: float = CDP_WS_TIMEOUT) -> None:
    """Reload one tab (as returned by :func:`list_targets`) with a one-shot
    ``location.reload()`` over its own websocket."""
    ws = _ws_connect(target["webSocketDebuggerUrl"], timeout)
    try:
        _ws_call(ws, 1, "Runtime.evaluate", {"expression": "location.reload()"}, timeout)
    finally:
        with contextlib.suppress(Exception):
            ws.close()


class DomReader:
    """A websocket attachment to one Chrome page target (tab).

    Usage::

        with DomReader(9250) as dom:
            if dom.wait_ready("[data-testid='add-to-cart']"):
                rect = dom.query_geometry("[data-testid='add-to-cart']")

    Tab choice (``_choose_target``): ``target_id`` pins an exact tab; otherwise
    ``url_contains`` / ``match_title`` filter, then the tab whose
    ``document.visibilityState`` is ``visible`` (the one actually showing) wins.
    ``list_targets()[0]`` is NOT reliably the active tab.

    Thread-safe: calls are serialised with a lock, so two threads can share one
    reader (one request/reply pair at a time).
    """

    # On-page containers that typically hold error / alert copy. Override per
    # site by passing ``selectors`` to :meth:`dialog_text`.
    DIALOG_SELECTORS = (
        "[role='alert']",
        "[aria-live='assertive']",
        ".error, .error-message, .alert-error, .alert-danger",
        "[data-testid*='error'], [data-automation-id*='error']",
        "[class*='ErrorMessage'], [class*='error-message']",
    )

    _page_enabled: bool = False

    def __init__(self, port: int, *, url_contains: str | None = None,
                 match_title: str | None = None, target_id: str | None = None,
                 prefer_visible: bool = True, ws_timeout: float = CDP_WS_TIMEOUT):
        self.port = port
        self._id = 0
        self._ws: WebSocket | None = None
        self._ws_timeout = ws_timeout
        self._lock = threading.RLock()

        targets = list_targets(port)
        if not targets:
            raise DomReaderError(f"no inspectable page target on 127.0.0.1:{port}")
        if target_id:
            pinned = [t for t in targets if t.get("id") == target_id]
            if not pinned:
                raise DomReaderError(f"tab {target_id} is not open on port {port}")
            targets = pinned
        if url_contains:
            targets = [t for t in targets if url_contains in t.get("url", "")] or targets
        self.target = self._choose_target(targets, match_title, prefer_visible)
        self._ws = self._connect(self.target)

    def _connect(self, target: dict) -> WebSocket:
        return _ws_connect(target["webSocketDebuggerUrl"], self._ws_timeout)

    @property
    def target_id(self) -> str:
        return self.target.get("id", "")

    def _visibility_state(self, target: dict) -> str | None:
        """Best-effort ``document.visibilityState`` for a target (own socket)."""
        try:
            probe = self._connect(target)
        except Exception:  # noqa: BLE001
            return None
        try:
            result = _ws_call(probe, 1, "Runtime.evaluate", {
                "expression": "document.visibilityState", "returnByValue": True}, 3.0)
            return result.get("result", {}).get("value")
        except Exception:  # noqa: BLE001
            return None
        finally:
            with contextlib.suppress(Exception):
                probe.close()

    def _choose_target(self, targets: list[dict], match_title: str | None,
                       prefer_visible: bool) -> dict:
        if len(targets) == 1:
            return targets[0]
        ordered = list(targets)
        if match_title:
            want = match_title.removesuffix(" - Google Chrome").strip()
            if want:
                exact = [t for t in ordered if t.get("title", "").strip() == want]
                if len(exact) == 1:
                    return exact[0]
                if exact:
                    ordered = exact + [t for t in ordered if t not in exact]
        if prefer_visible:
            for candidate in ordered:
                if self._visibility_state(candidate) == "visible":
                    return candidate
        return ordered[0]

    # -- lifecycle -------------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            if self._ws is not None:
                if self._page_enabled:
                    with contextlib.suppress(Exception):
                        self.send("Page.disable", timeout=2.0)
                    self._page_enabled = False
                try:
                    self._ws.close()
                finally:
                    self._ws = None

    @property
    def closed(self) -> bool:
        return self._ws is None

    def __enter__(self) -> "DomReader":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # -- raw CDP ------------------------------------------------------------------

    def send(self, method: str, params: dict | None = None,
             timeout: float | None = None) -> dict:
        """Send one CDP command on this tab's socket and return its ``result``."""
        with self._lock:
            if self._ws is None:
                raise DomReaderError("DomReader socket is closed")
            self._id += 1
            return _ws_call(self._ws, self._id, method, params,
                            timeout or self._ws_timeout)

    _send = send   # Windows-engine name

    # -- evaluation -------------------------------------------------------------

    def evaluate(self, expression: str, *, await_promise: bool = False,
                 timeout: float | None = None) -> Any:
        """Evaluate a JS *expression* in the page and return it by value."""
        result = self.send("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
        }, timeout=timeout)
        if "exceptionDetails" in result:
            detail = result["exceptionDetails"]
            message = (detail.get("exception", {}).get("description")
                       or detail.get("text") or "evaluation threw")
            raise DomReaderError(f"page evaluation failed: {message}")
        return result.get("result", {}).get("value")

    def call(self, body: str, *, await_promise: bool = False,
             timeout: float | None = None) -> Any:
        """Evaluate a JS *function body* (may contain ``return``)."""
        return self.evaluate(f"(function(){{{body}}})()",
                             await_promise=await_promise, timeout=timeout)

    # -- document-start injection (debug request overrides only) ------------
    # Chrome only runs an addScriptToEvaluateOnNewDocument script once the Page
    # domain is enabled -- exactly the anti-bot tell the rest of this client
    # avoids -- so this is opt-in debug tooling; disable_page()/close() undo it.

    def enable_page(self) -> None:
        """Enable the CDP ``Page`` domain. DETECTABLE -- debug use only."""
        if not self._page_enabled:
            self.send("Page.enable")
            self._page_enabled = True

    def disable_page(self) -> None:
        if self._page_enabled:
            with contextlib.suppress(DomReaderError):
                self.send("Page.disable")
            self._page_enabled = False

    def add_init_script(self, source: str, *, enable_page: bool = True) -> str:
        """Run ``source`` at document-start on every future navigation of this
        tab; returns an id for :meth:`remove_init_script`."""
        if enable_page:
            self.enable_page()
        result = self.send("Page.addScriptToEvaluateOnNewDocument", {"source": source})
        return result.get("identifier", "")

    def remove_init_script(self, identifier: str) -> None:
        if identifier:
            with contextlib.suppress(DomReaderError):
                self.send("Page.removeScriptToEvaluateOnNewDocument",
                          {"identifier": identifier})

    # -- convenience reads ----------------------------------------------------

    def outer_html(self) -> str:
        return self.evaluate("document.documentElement.outerHTML")

    # Rendered DOM with <script>/<style>/<noscript> bodies emptied and preload
    # <link>s dropped -- structure / attributes / text at ~1/3 the size.
    _STRIPPED_HTML_JS = (
        "(function(){var d=document.documentElement.cloneNode(true);"
        "d.querySelectorAll('script,style,noscript').forEach(function(n){n.textContent='';});"
        "d.querySelectorAll('link[rel=preload],link[rel=prefetch],link[rel=modulepreload]')"
        ".forEach(function(n){n.remove();});"
        "return '<!doctype html>'+d.outerHTML;})()"
    )

    def stripped_html(self) -> str:
        """Rendered DOM with script/style bodies emptied -- for debug snapshots."""
        return self.evaluate(self._STRIPPED_HTML_JS)

    def screenshot(self, *, fmt: str = "png", quality: int = 80,
                   full_page: bool = False) -> bytes:
        """One-shot ``Page.captureScreenshot`` -> raw image bytes (does NOT
        enable the Page domain).

        Viewport only by default, in device pixels (CSS px x devicePixelRatio).
        ``full_page=True`` captures the whole scrollable document instead
        (``captureBeyondViewport``) -- for reading, not for template matching.
        """
        params: dict = {"format": fmt, "fromSurface": True,
                        "captureBeyondViewport": bool(full_page)}
        if fmt == "jpeg":
            params["quality"] = int(quality)
        if full_page:
            size = self.call(
                "var e=document.scrollingElement||document.documentElement;"
                "return {w:Math.max(e.scrollWidth,innerWidth),"
                "h:Math.max(e.scrollHeight,innerHeight)};")
            params["clip"] = {"x": 0, "y": 0, "width": float(size["w"]),
                              "height": float(size["h"]), "scale": 1}
        data = self.send("Page.captureScreenshot", params, timeout=30.0).get("data")
        if not data:
            raise DomReaderError("Page.captureScreenshot returned no data")
        return base64.b64decode(data)

    def screenshot_bgr(self):
        """:meth:`screenshot` (PNG) decoded to a BGR numpy array -- the frame
        that template matching runs on."""
        import cv2
        import numpy as np

        img = cv2.imdecode(np.frombuffer(self.screenshot(fmt="png"), np.uint8),
                           cv2.IMREAD_COLOR)
        if img is None:
            raise DomReaderError("could not decode Page.captureScreenshot PNG")
        return img

    def ready_state(self) -> str:
        return self.evaluate("document.readyState")

    def current_url(self) -> str:
        return self.evaluate("location.href")

    def title(self) -> str:
        return self.evaluate("document.title")

    def time_origin(self) -> float | None:
        """``performance.timeOrigin`` -- unique per document, so a change means
        a new document has committed (how ``Browser.goto`` knows a navigation
        actually happened without touching the page)."""
        value = self.evaluate("performance.timeOrigin")
        return float(value) if value is not None else None

    def device_pixel_ratio(self) -> float:
        return float(self.evaluate("window.devicePixelRatio") or 1.0)

    def viewport(self) -> dict:
        """``{w, h, dpr, sx, sy}`` -- innerWidth/innerHeight (CSS px), dpr, scroll."""
        return self.call("return {w:innerWidth,h:innerHeight,"
                         "dpr:devicePixelRatio,sx:scrollX,sy:scrollY};")

    def exists(self, selector: str) -> bool:
        return bool(self.call(
            f"return !!document.querySelector({json.dumps(selector)});"))

    def count(self, selector: str) -> int:
        return int(self.call(
            f"return document.querySelectorAll({json.dumps(selector)}).length;") or 0)

    def text_of(self, selector: str) -> str | None:
        return self.call(
            f"var el=document.querySelector({json.dumps(selector)});"
            "return el ? (el.innerText || el.textContent || '').trim() : null;")

    def text_of_js(self, element_expr: str) -> str | None:
        return self.call(
            f"var el=({element_expr});"
            "return el ? (el.innerText || el.textContent || '').trim() : null;")

    def texts(self, selector: str, *, limit: int = 500) -> list[str]:
        """``innerText`` (trimmed) of every match of ``selector``, in order."""
        return self.call(
            f"var out=[];var els=document.querySelectorAll({json.dumps(selector)});"
            f"for(var i=0;i<els.length&&out.length<{int(limit)};i++){{"
            "out.push((els[i].innerText||els[i].textContent||'').trim());}"
            "return out;") or []

    def attr_of_js(self, element_expr: str, name: str) -> Any:
        """Attribute (or, for ``value`` / ``checked`` / ``href`` ..., the live
        property) of the element an expression yields; ``None`` if missing."""
        return self.call(
            f"var el=({element_expr});if(!el)return null;var n={json.dumps(name)};"
            "if(n in el && typeof el[n] !== 'function' && typeof el[n] !== 'object')"
            "return el[n];"
            "return el.getAttribute(n);")

    def attrs(self, selector: str, name: str, *, limit: int = 500) -> list:
        return self.call(
            f"var out=[];var n={json.dumps(name)};"
            f"var els=document.querySelectorAll({json.dumps(selector)});"
            f"for(var i=0;i<els.length&&out.length<{int(limit)};i++){{var el=els[i];"
            "out.push((n in el && typeof el[n]!=='function' && typeof el[n]!=='object')"
            " ? el[n] : el.getAttribute(n));}return out;") or []

    def inner_text(self, *, max_chars: int | None = None) -> str:
        """The whole page's rendered text (``document.body.innerText``)."""
        text = self.evaluate("document.body ? document.body.innerText : ''") or ""
        return text[:max_chars] if max_chars else text

    def has_text(self, text: str, *, within: str | None = None,
                 ignore_case: bool = False, visible_only: bool = True) -> bool:
        """``True`` when ``text`` appears in the page's rendered text.

        ``within`` scopes the search to the subtrees of every element matching
        that selector (none -> ``False``). ``visible_only`` reads ``innerText``
        (``display:none`` / closed drawers don't count); ``False`` scans
        ``textContent``. Whitespace is collapsed on both sides.
        """
        roots_js = (f"document.querySelectorAll({json.dumps(within)})" if within
                    else "[document.body]")
        prop = "innerText" if visible_only else "textContent"
        needle = " ".join(str(text).split())
        return bool(self.call(
            f"var roots={roots_js};"
            f"var needle={json.dumps(needle)};var lc={str(ignore_case).lower()};"
            "if(lc)needle=needle.toLowerCase();"
            "for(var i=0;i<roots.length;i++){"
            f"var hay=String(roots[i].{prop}||'').replace(/\\s+/g,' ');"
            "if(lc)hay=hay.toLowerCase();"
            "if(hay.indexOf(needle)!==-1)return true;}"
            "return false;"))

    # JS that turns a variable ``el`` (an Element or null) into the rect dict.
    _RECT_FROM_EL = (
        "if(!el) return null;"
        "var r=el.getBoundingClientRect();"
        "var cs=getComputedStyle(el);"
        "var visible = r.width>0 && r.height>0 && cs.visibility!=='hidden'"
        " && cs.display!=='none' && parseFloat(cs.opacity||'1')>0;"
        "return {x:r.x, y:r.y, w:r.width, h:r.height,"
        " cx:r.x + r.width/2, cy:r.y + r.height/2, visible:visible};"
    )

    # Same, plus viewport-intersection facts (uses a variable ``m`` = margin px).
    _RECT_FROM_EL_VP = (
        "if(!el) return null;"
        "var r=el.getBoundingClientRect();"
        "var cs=getComputedStyle(el);"
        "var visible = r.width>0 && r.height>0 && cs.visibility!=='hidden'"
        " && cs.display!=='none' && parseFloat(cs.opacity||'1')>0;"
        "var vw=window.innerWidth, vh=window.innerHeight;"
        "var above=r.bottom<=m, below=r.top>=vh-m;"
        "var left=r.right<=m, right=r.left>=vw-m;"
        "var iv = visible && !above && !below && !left && !right;"
        "return {x:r.x, y:r.y, w:r.width, h:r.height,"
        " cx:r.x + r.width/2, cy:r.y + r.height/2, visible:visible,"
        " iv:iv, above:above, below:below, left:left, right:right, vw:vw, vh:vh};"
    )

    def query_geometry(self, selector: str) -> dict | None:
        """Viewport-relative CSS-px rect + centre + visibility for the first
        ``document.querySelector(selector)`` match, or ``None``."""
        return self.call(
            f"var el=document.querySelector({json.dumps(selector)});"
            + self._RECT_FROM_EL)

    def query_geometry_js(self, element_expr: str) -> dict | None:
        """Same rect dict for an arbitrary JS expression yielding an Element::

            dom.query_geometry_js("document.querySelector('i.cart').closest('a,button')")
        """
        return self.call(f"var el=({element_expr});" + self._RECT_FROM_EL)

    def viewport_rect(self, selector: str, *, margin: float = 0,
                      is_js: bool = False) -> dict | None:
        """:meth:`query_geometry` plus ``iv`` (on the visible surface after
        shrinking every edge by ``margin``), ``above`` / ``below`` / ``left`` /
        ``right`` and ``vw`` / ``vh``. ``is_js=True`` treats ``selector`` as an
        element expression."""
        getter = (f"var el=({selector});" if is_js
                  else f"var el=document.querySelector({json.dumps(selector)});")
        return self.call(f"var m={float(margin)};" + getter + self._RECT_FROM_EL_VP)

    def hit_test(self, x: float, y: float) -> dict | None:
        """What is at viewport CSS point ``(x, y)`` -- ``{tag, id, cls, text}``
        of ``document.elementFromPoint``, or ``None``."""
        return self.call(
            f"var el=document.elementFromPoint({float(x)},{float(y)});"
            "if(!el)return null;"
            "return {tag:el.tagName.toLowerCase(), id:el.id||'',"
            " cls:(typeof el.className==='string'?el.className:'').slice(0,80),"
            " text:(el.innerText||'').trim().slice(0,60)};")

    def covers(self, element_expr: str, x: float, y: float) -> bool | None:
        """``True`` if the element at ``(x, y)`` is the target element, inside
        it, or contains it (i.e. a click there reaches it); ``False`` if
        something else covers the point; ``None`` if either is missing."""
        return self.call(
            f"var t=({element_expr});var h=document.elementFromPoint({float(x)},{float(y)});"
            "if(!t||!h)return null;"
            "return t===h||t.contains(h)||h.contains(t);")

    # -- multi-element probes (one round trip for a whole list) --------------

    @staticmethod
    def _probe_items_js(specs: list[tuple[str, str, bool, bool]]) -> str:
        """A JS array literal of ``{k, rv, get}`` entries for ``specs``
        (key, selector-or-expression, is_js, require_visible)."""
        parts = []
        for key, sel_or_expr, is_js, require_visible in specs:
            getter = (f"function(){{return ({sel_or_expr});}}" if is_js
                      else f"function(){{return document.querySelector({json.dumps(sel_or_expr)});}}")
            parts.append(
                f"{{k:{json.dumps(key)},rv:{'true' if require_visible else 'false'},get:{getter}}}")
        return "[" + ",".join(parts) + "]"

    _VISIBLE_FN = (
        "function _vis(el){if(!el)return false;"
        "var r=el.getBoundingClientRect();var cs=getComputedStyle(el);"
        "return r.width>0&&r.height>0&&cs.visibility!=='hidden'"
        "&&cs.display!=='none'&&parseFloat(cs.opacity||'1')>0;}"
    )

    def first_present(self, specs: list[tuple[str, str, bool, bool]]) -> str | None:
        """Key of the **first** spec whose element resolves right now (and is
        visible, when its ``require_visible`` is set), or ``None``. ONE
        ``Runtime.evaluate`` no matter how long the list is."""
        if not specs:
            return None
        return self.call(
            self._VISIBLE_FN
            + f"var items={self._probe_items_js(specs)};"
            "for(var i=0;i<items.length;i++){var el=null;"
            "try{el=items[i].get();}catch(e){el=null;}"
            "if(!el)continue;if(items[i].rv&&!_vis(el))continue;"
            "return items[i].k;}return null;")

    def present_map(self, specs: list[tuple[str, str, bool, bool]]) -> dict[str, dict | None]:
        """``{key: rect | None}`` for every spec, in one ``Runtime.evaluate``.
        A spec with ``require_visible`` reports ``None`` for a hidden element."""
        if not specs:
            return {}
        return self.call(
            self._VISIBLE_FN
            + f"var items={self._probe_items_js(specs)};var out={{}};"
            "for(var i=0;i<items.length;i++){var el=null;"
            "try{el=items[i].get();}catch(e){el=null;}"
            "var v=_vis(el);"
            "if(!el||(items[i].rv&&!v)){out[items[i].k]=null;continue;}"
            "var r=el.getBoundingClientRect();"
            "out[items[i].k]={x:r.x,y:r.y,w:r.width,h:r.height,"
            "cx:r.x+r.width/2,cy:r.y+r.height/2,visible:v};}"
            "return out;") or {}

    def wait_ready(self, selector: str | None = None, *, timeout: float = 15.0,
                   poll: float = 0.25) -> bool:
        """Block until ``document.readyState === 'complete'`` (and ``selector``
        is present, if given). Returns ``False`` on timeout rather than raising."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.ready_state() == "complete" and (
                        selector is None or self.exists(selector)):
                    return True
            except DomReaderError:
                pass
            time.sleep(poll)
        return False

    # -- error / dialog surfacing -------------------------------------------

    def dialog_text(self, selectors: tuple[str, ...] | None = None) -> list[str]:
        """Visible text from on-page alert/error containers (deduped)."""
        sel = json.dumps(list(selectors or self.DIALOG_SELECTORS))
        return self.call(
            f"var sels={sel};var out=[];var seen=new Set();"
            "sels.forEach(function(s){"
            "  try{document.querySelectorAll(s).forEach(function(el){"
            "    var r=el.getBoundingClientRect();"
            "    if(r.width<=0||r.height<=0) return;"
            "    var t=(el.innerText||el.textContent||'').trim();"
            "    if(t && !seen.has(t)){seen.add(t); out.push(t);}"
            "  });}catch(e){}"
            "});return out;") or []

    def install_error_collector(self) -> None:
        """Start capturing ``error`` / ``unhandledrejection`` events in the page."""
        self.call(
            "if(!window.__domReaderErrors){"
            "  window.__domReaderErrors=[];"
            "  window.addEventListener('error',function(e){"
            "    window.__domReaderErrors.push(String((e && (e.message||e.error)) || e));});"
            "  window.addEventListener('unhandledrejection',function(e){"
            "    window.__domReaderErrors.push('unhandledrejection: '+String(e.reason));});"
            "}")

    def collected_errors(self) -> list[str]:
        """Return (and clear) JS errors captured since :meth:`install_error_collector`."""
        return self.call(
            "var e=window.__domReaderErrors||[];"
            "window.__domReaderErrors=[];return e;") or []
