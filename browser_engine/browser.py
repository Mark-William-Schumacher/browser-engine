"""``Browser`` -- one Chrome tab, driven: navigate, click, type, scroll, match, read.

A ``Browser`` ties together

* a :class:`~browser_engine.dom_reader.DomReader` -- a raw DevTools websocket on
  one tab, used to **read** (rendered DOM, geometry, text, screenshots) without
  ever enabling a CDP domain, and
* an **input backend** (:mod:`browser_engine.inputs`) that delivers mouse /
  keyboard input: ``"cdp"`` (default -- trusted ``Input.dispatch*Event``
  events, no OS permissions, works in the background) or ``"os"`` (macOS: real
  Quartz events that move the cursor; needs Accessibility permission).

Typical use (see ``docs/ENGINE.md``)::

    from browser_engine import open_browser, Element, TextElement

    SEARCH_ELE = Element("SEARCH_ELE", "input[name='q']")
    RESULTS_TXT = TextElement("RESULTS_TXT", "results for")

    b = open_browser("default", url="https://example.com")
    b.fill(SEARCH_ELE, "hello")
    b.press("Enter")
    if b.wait_for(RESULTS_TXT, timeout=10).has(RESULTS_TXT):
        print(b.text())

Coordinate spaces
-----------------
* **viewport CSS px** -- what ``getBoundingClientRect`` returns and what every
  input backend takes. Element / rect-dict targets are clicked here.
* **frame px** -- device pixels of the viewport screenshot
  (``CSS px * devicePixelRatio``; ``2x`` on a Retina Mac). ``m[X]`` from
  :meth:`Browser.match` is always a frame ``[x, y]``, for template *and*
  element hits, so ``b.touch(m[X])`` works for both.
"""
from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from websocket import WebSocketException

from browser_engine import keys as K
from browser_engine.debug import PACKAGE_DIR, dump_stem, library_logger, log_root
from browser_engine.dom_reader import (
    DomReader, DomReaderError, activate_target, browser_command, close_target,
    endpoint_up, list_targets, open_new_tab, wait_for_endpoint,
)
from browser_engine.elements import (
    Element, ElementMatches, TextElement, coerce, coerce_all, element_js,
)
from browser_engine.inputs import (
    InputBackend, activate_pid_macos, describe_backend, make_input, normalise_method,
)
from browser_engine.matching import Matches
from browser_engine.page_reader import format_outline, read_page_js
from browser_engine.templates import (
    Template, TemplateMatches, find_template_in_frame, load_template_image,
    match_templates, resolve_template_path,
)

log = library_logger("browser_engine.browser")


def norm_url(url: str) -> str:
    """Canonical form for comparing two page URLs: ``scheme://host[:port]/path``
    with the ``?query`` and ``#fragment`` dropped, any trailing ``/`` on the
    path removed, and the whole thing case-folded.

    ``norm_url("https://WWW.Example.com/?ref=abc#top") == "https://www.example.com"``
    ``== norm_url("https://www.example.com/")``.

    The one place URL identity is decided -- shared by ``BrowserSession``'s
    refresh rules and :meth:`Browser.current_url_is`, so a flow and its watcher
    never disagree about "am I on that page".
    """
    parts = urlsplit((url or "").strip())
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}".casefold()
    # relative URL / junk: best-effort strip of query + fragment + trailing slash
    return (url or "").split("#", 1)[0].split("?", 1)[0].rstrip("/").casefold()


_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def normalise_nav_url(url: str) -> str:
    """``"example.com/x"`` -> ``"https://example.com/x"``; anything with a
    scheme (``https:``, ``file:``, ``about:``, ``data:``) or a relative
    reference (``/path``, ``#frag``, ``?q``, ``./x``) is left alone."""
    url = (url or "").strip()
    if not url or _SCHEME_RE.match(url) or url.startswith(("/", "#", "?", ".")):
        return url
    return "https://" + url


class WaitTimeout(RuntimeError):
    """A ``wait_*`` call with ``required=True`` hit its timeout before the
    target(s) appeared."""


class NavigationWait:
    """Yielded by :meth:`Browser.expect_navigation`; ``ok`` / ``url`` are filled
    in when the ``with`` block exits. Truthy when the navigation completed."""

    def __init__(self):
        self.ok: bool | None = None
        self.url: str | None = None

    def __bool__(self) -> bool:
        return bool(self.ok)

    def __repr__(self) -> str:
        return f"<NavigationWait ok={self.ok} url={self.url!r}>"


@functools.lru_cache(maxsize=512)
def _in_engine(filename: str) -> bool:
    """Is ``filename`` part of the ``browser_engine`` package (an internal frame
    for :meth:`Browser._caller_ref`)?"""
    try:
        here = os.path.normcase(os.path.realpath(filename))
    except (OSError, ValueError):
        return False
    return here.startswith(os.path.normcase(os.path.realpath(PACKAGE_DIR)) + os.sep)


class Browser:
    """One Chrome tab on a DevTools port, plus an input backend.

    Build one with :func:`browser_engine.open_browser` (profile-aware: attaches
    or launches), :func:`browser_engine.launch_temp_browser` (throw-away
    profile), or :meth:`Browser.attach` (a Chrome you started yourself with
    ``--remote-debugging-port``).
    """

    # These LOG_* / SCROLL_* / CHECK_* flags are read as ``self.FLAG``, so
    # ``b.LOG_MATCHES = True`` on one instance overrides the class default for
    # *that browser only*; ``Browser.LOG_MATCHES = True`` moves the global
    # default. ``b.set_logging(matches=True, touches=True)`` sets several.
    # Precedence (most local wins): per-call kwarg > ``with b.log_matches():``
    # (transient) > instance attr > class attr.

    # Match-call logging: the targets asked for, a screenshot + DOM dump, and
    # the hits with frame coords + elapsed time, to ``self.log``.
    LOG_MATCHES = False

    # Touch-call logging: what ``touch()`` was handed, the resolved ``[x, y]`` +
    # its coordinate space, elapsed time, and the caller ``[file:line]``.
    LOG_TOUCHES = False

    # Scroll-call logging: a one-line before -> after ``scrollY``.
    LOG_SCROLLS = False

    # ``touch()`` wheel-scrolls an off-viewport Element / TextElement / selector
    # onto the visible surface before clicking. Per call: ``scroll_into_view=``.
    SCROLL_TOUCH_INTO_VIEW = True

    # Match-log screenshots get a green box + name tag on every found target and
    # a found/not-found legend. False -> the bare screenshot.
    LOG_MATCH_OUTLINES = True

    # ``touch()`` on an Element checks what is actually under the click point
    # and logs a WARNING when something else (cookie banner, sticky header,
    # modal backdrop) covers it. The click still happens.
    CHECK_OCCLUSION = True

    # goto()/reload() with wait=True: how many times to RE-ISSUE the navigation
    # when the readiness wait times out or the CDP socket errors (rebuilding the
    # socket first). 0 = one shot. Per call: goto(..., retries=, retry_backoff=).
    NAV_RETRIES = 2
    NAV_RETRY_BACKOFF = 1.0

    # Navigation-call failures worth retrying: a CDP timeout / error surfaced as
    # DomReaderError, the raw websocket timeout/close, or a plain socket error.
    _NAV_ERRORS = (DomReaderError, WebSocketException, OSError)

    def __init__(self, port: int, *, input_method: str = "cdp", logger=None,
                 url_contains: str | None = None, target_id: str | None = None,
                 name: str | None = None):
        self.port = int(port)
        self.name = name or f"port-{self.port}"
        # Where Browser chatter goes. Defaults to a module logger that prints on
        # its own until the app configures logging (then it just propagates).
        self.log = logger or log
        self._log_matches: bool | None = None
        self._log_touches: bool | None = None
        self._log_scrolls: bool | None = None
        # "cdp" (default) or "os" (macOS Quartz). Assign directly or call
        # set_input_method(); the backend is (re)built lazily by .input.
        self.input_method = normalise_method(input_method)
        self._input: InputBackend | None = None
        self._url_contains = url_contains
        self._target_id = target_id
        self._dom: DomReader | None = None
        self._override_script_id: str | None = None
        self._pid: int | None = None
        # Set by BrowserSession.start(): debug_dump() then defers to the session.
        self.session = None
        # Default folder for session-less debug_dump()s (None -> <logs>/debug_dumps).
        self.debug_dir: Path | None = None
        # The ChromeProcess when this Browser's Chrome was launched by the
        # launcher (quit() then also cleans up a temp profile); else None.
        self.process = None
        # The resolved profile dict when opened through open_browser(profile).
        self.profile: dict | None = None

    def __repr__(self) -> str:
        return (f"<Browser {self.name} port={self.port} tab={self._target_id} "
                f"input={self.input_method}>")

    # ── construction / lifecycle ─────────────────────────────────────────────

    @classmethod
    def attach(cls, port: int, *, wait_endpoint: float = 0.0, input_method: str = "cdp",
               url_contains: str | None = None, target_id: str | None = None,
               logger=None, name: str | None = None) -> "Browser":
        """Attach to a Chrome already running with ``--remote-debugging-port=port``
        (its visible tab, or the one matching ``url_contains`` / ``target_id``).
        Raises :class:`DomReaderError` if nothing answers."""
        browser = cls(port, input_method=input_method, logger=logger,
                      url_contains=url_contains, target_id=target_id, name=name)
        browser.attach_dom(wait_endpoint=wait_endpoint)
        return browser

    def attach_dom(self, *, wait_endpoint: float = 0.0,
                   target_id: str | None = None) -> DomReader:
        """(Re)open the DevTools websocket. Cheap; call again after a crash.

        Re-attaches to the same tab as before when it still exists (the tab is
        pinned by id after the first attach), else to the visible tab."""
        if wait_endpoint:
            wait_for_endpoint(self.port, wait_endpoint)
        want = target_id or self._target_id
        if self._dom is not None:
            with contextlib.suppress(Exception):
                self._dom.close()
            self._dom = None
        dom = None
        if want:
            try:
                dom = DomReader(self.port, target_id=want)
            except DomReaderError:
                if target_id:            # explicitly requested -> surface it
                    raise
                self.log.info("tab %s is gone -- attaching to the visible tab", want)
        if dom is None:
            dom = DomReader(self.port, url_contains=self._url_contains)
        self._dom = dom
        self._target_id = dom.target_id
        if self._input is not None:
            self._input.reset()
        return dom

    @property
    def dom(self) -> DomReader:
        if self._dom is None or self._dom.closed:
            self.attach_dom()
        return self._dom  # type: ignore[return-value]

    @property
    def target_id(self) -> str | None:
        return self._target_id

    def close(self) -> None:
        """Close the DevTools socket. Does NOT close the tab or Chrome
        (:meth:`quit` does)."""
        if self._dom is not None:
            with contextlib.suppress(Exception):
                self._dom.close()
            self._dom = None

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def quit(self, *, timeout: float = 10.0) -> bool:
        """Close this Chrome entirely (every window/tab of the profile) via the
        CDP ``Browser.close`` command; if this Browser launched it, also reap the
        process and delete a temporary profile. Returns whether the DevTools
        port went down."""
        port = self.port
        self.close()
        with contextlib.suppress(Exception):
            browser_command(port, "Browser.close", timeout=5.0)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and endpoint_up(port):
            time.sleep(0.2)
        if self.process is not None:
            with contextlib.suppress(Exception):
                self.process.stop(timeout=max(1.0, deadline - time.monotonic()))
        return not endpoint_up(port)

    # ── input backend ────────────────────────────────────────────────────────

    @property
    def input(self) -> InputBackend:
        """The active input backend (built lazily from ``input_method``)."""
        want = normalise_method(self.input_method)
        if self._input is None or self._input.name != want:
            self._input = make_input(want, self)
        return self._input

    def set_input_method(self, method: str) -> "Browser":
        """Switch between ``"cdp"`` and ``"os"`` input. Returns ``self``."""
        self.input_method = normalise_method(method)
        self._input = None
        return self

    def describe_input(self) -> str:
        return describe_backend(self.input)

    def _prepare_input(self) -> InputBackend:
        backend = self.input
        backend.prepare()
        return backend

    # ── navigation ──────────────────────────────────────────────────────────

    def current_url(self) -> str:
        return self.dom.current_url()

    def title(self) -> str:
        return self.dom.title()

    def page_state(self) -> dict:
        """``{url, title, ready}`` in one round trip."""
        return self.dom.call("return {url:location.href, title:document.title,"
                             " ready:document.readyState};")

    # Project-wide URL identity (see module-level norm_url).
    norm_url = staticmethod(norm_url)

    def current_url_is(self, *urls: str) -> bool:
        """``True`` when the tab's URL matches any of ``urls`` after
        :func:`norm_url` on both sides (``?query`` / ``#fragment`` / trailing
        ``/`` / case ignored)."""
        here = norm_url(self.current_url())
        return any(here == norm_url(u) for u in urls)

    def wait_for_url(self, *urls: str, timeout: float = 15.0, poll: float = 0.3) -> bool:
        """Block until the URL matches any of ``urls`` under
        :meth:`current_url_is`, or ``timeout`` passes. Returns whether it did.
        The URL flips before the page paints -- follow a hit with
        :meth:`wait_ready` / :meth:`wait_for` for "the page is usable"."""
        deadline = time.monotonic() + timeout
        while True:
            with contextlib.suppress(*self._NAV_ERRORS):
                if self.current_url_is(*urls):
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)

    def wait_for_url_contains(self, *fragments: str, timeout: float = 15.0,
                              poll: float = 0.3) -> str | None:
        """Block until the raw URL contains any of ``fragments``; returns the
        URL (or ``None`` on timeout)."""
        deadline = time.monotonic() + timeout
        while True:
            with contextlib.suppress(*self._NAV_ERRORS):
                url = self.current_url()
                if any(f in url for f in fragments):
                    return url
            if time.monotonic() >= deadline:
                return None
            time.sleep(poll)

    def wait_ready(self, ready=None, *, timeout: float = 15.0) -> bool:
        """Block until ``document.readyState == 'complete'`` (and ``ready`` --
        a selector / Element / list -- is present, if given)."""
        specs = coerce_all(ready, require_visible=False) if ready is not None else None
        deadline = time.monotonic() + timeout
        while True:
            with contextlib.suppress(*self._NAV_ERRORS):
                if self.dom.ready_state() == "complete" and (
                        specs is None or self.dom.first_present(specs) is not None):
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)

    _DOC_MARKER_JS = "[performance.timeOrigin, location.href]"

    def _doc_marker(self, attempts: int = 3) -> tuple:
        """``(performance.timeOrigin, location.href)`` of the current document
        -- a new document always has a new timeOrigin. Retried briefly: an
        unreadable marker makes the navigation wait fall back to readyState
        alone, which cannot tell the old document from a new one."""
        for attempt in range(attempts):
            try:
                origin, href = self.dom.evaluate(self._DOC_MARKER_JS)
                return origin, href
            except self._NAV_ERRORS + (TypeError, ValueError) as exc:
                if attempt + 1 < attempts:
                    time.sleep(0.1)
                else:
                    self.log.debug("navigation: could not read the document marker (%s) "
                                   "-- falling back to readyState", exc)
        return None, None

    def _wait_navigated(self, before: tuple, *, timeout: float, specs=None) -> bool:
        """Wait for a navigation that started after ``before`` was read to
        commit (new timeOrigin, or a same-document href change) and the new
        document to reach ``readyState == 'complete'`` (+ ``specs`` present).

        Checking the commit first avoids the classic race where the OLD
        document still answers ``readyState == 'complete'`` right after
        ``location.assign`` -- without touching the page."""
        deadline = time.monotonic() + timeout
        committed = before == (None, None)    # couldn't read it: readyState only
        while True:
            try:
                if not committed:
                    origin, href = self.dom.evaluate(self._DOC_MARKER_JS)
                    committed = origin != before[0] or href != before[1]
                if committed and self.dom.ready_state() == "complete" and (
                        specs is None or self.dom.first_present(specs) is not None):
                    return True
            except self._NAV_ERRORS:
                pass                           # mid-navigation: poll again
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.15)

    def goto(self, url: str, *, wait: bool = True, timeout: float = 20.0,
             ready=None, ready_selector=None, retries: int | None = None,
             retry_backoff: float | None = None) -> bool:
        """Navigate the tab with ``location.assign`` (indistinguishable from an
        in-page navigation). A URL without a scheme gets ``https://``.

        ``wait=True`` blocks until the NEW document is ``complete`` (and
        ``ready`` -- a selector / Element / list -- is present). On a timeout or
        a socket error mid-wait the navigation is re-issued up to ``retries``
        times (default :attr:`NAV_RETRIES`), rebuilding the CDP socket first.
        Returns ``True`` once ready, ``False`` if every attempt failed (never
        raises). A navigation that never commits a new document (a 204, a
        download) counts as a failure."""
        url = normalise_nav_url(url)
        return self._navigate(
            f"location.assign({json.dumps(url)})", label=url, wait=wait,
            timeout=timeout, ready=ready if ready is not None else ready_selector,
            retries=retries, retry_backoff=retry_backoff)

    def reload(self, *, wait: bool = True, timeout: float = 20.0,
               ready=None, retries: int | None = None,
               retry_backoff: float | None = None) -> bool:
        """Reload the tab. Same wait/retry semantics as :meth:`goto`."""
        return self._navigate("location.reload()", label="<reload>", wait=wait,
                              timeout=timeout, ready=ready, retries=retries,
                              retry_backoff=retry_backoff)

    def back(self, *, wait: bool = True, timeout: float = 15.0) -> bool:
        """``history.back()``; with ``wait`` blocks for the previous entry to load."""
        return self._navigate("history.back()", label="<back>", wait=wait,
                              timeout=timeout, ready=None, retries=0, retry_backoff=0)

    def forward(self, *, wait: bool = True, timeout: float = 15.0) -> bool:
        return self._navigate("history.forward()", label="<forward>", wait=wait,
                              timeout=timeout, ready=None, retries=0, retry_backoff=0)

    def _navigate(self, nav_js: str, *, label: str, wait: bool, timeout: float,
                  ready, retries: int | None, retry_backoff: float | None) -> bool:
        backoff = self.NAV_RETRY_BACKOFF if retry_backoff is None else retry_backoff
        n_retries = 0 if not wait else (
            self.NAV_RETRIES if retries is None else max(0, retries))
        specs = coerce_all(ready, require_visible=False) if ready is not None else None

        for attempt in range(1, n_retries + 2):
            try:
                before = self._doc_marker()
                self.dom.evaluate(nav_js)
                if not wait:
                    return True
                if self._wait_navigated(before, timeout=timeout, specs=specs):
                    if attempt > 1:
                        self.log.info("goto %s: ready on attempt %d/%d",
                                      label, attempt, n_retries + 1)
                    return True
                reason = f"not ready after {timeout:.0f}s"
            except self._NAV_ERRORS as exc:
                reason = f"{type(exc).__name__}: {exc}"

            if attempt >= n_retries + 1:
                self.log.warning("goto %s: %s -- giving up after %d attempt(s)",
                                 label, reason, attempt)
                return False
            self.log.warning("goto %s: %s -- rebuilding CDP socket, retrying (%d/%d)",
                             label, reason, attempt, n_retries)
            try:
                self.attach_dom()
            except Exception:  # noqa: BLE001
                self.log.debug("goto %s: attach_dom during retry failed", label,
                               exc_info=True)
            time.sleep(backoff)
        return False

    @contextlib.contextmanager
    def expect_navigation(self, *, timeout: float = 20.0, ready=None):
        """Wrap an action that should load a new page (a submit click, a link)
        and wait for that new document to be ready::

            with b.expect_navigation() as nav:
                b.touch(SUBMIT_ELE)
            if not nav.ok:
                return {"ok": False, "reason": "submit_did_not_navigate"}

        Never raises on timeout; ``nav.ok`` / ``nav.url`` say what happened."""
        nav = NavigationWait()
        specs = coerce_all(ready, require_visible=False) if ready is not None else None
        before = self._doc_marker()
        yield nav
        nav.ok = self._wait_navigated(before, timeout=timeout, specs=specs)
        with contextlib.suppress(*self._NAV_ERRORS):
            nav.url = self.current_url()

    # ── debug: fake network responses ───────────────────────────────────────
    #
    # DEBUG TOOLING. Patches ``window.fetch`` + ``XMLHttpRequest`` (+
    # ``navigator.sendBeacon``) in the page so matching requests get a synthetic
    # response instead of hitting the network -- e.g. force an API call to 500 so
    # the page renders its real error state and you can read the selectors.

    _OVERRIDE_SHIM_JS = r"""
(function(){
  var RULES_JSON = __RULES_JSON__;
  if (window.__installBrowserOverrides){ window.__installBrowserOverrides(RULES_JSON); return; }
  var RULES = [];
  window.__browserOverrideHits = window.__browserOverrideHits || [];
  window.__installBrowserOverrides = function(rules){
    RULES = rules || [];
    try { console.warn('[override] active for: ' + RULES.map(function(r){return r.match;}).join(', ')); } catch(e){}
  };
  window.__clearBrowserOverrides = function(){ RULES = []; try{console.warn('[override] cleared');}catch(e){} };
  function pick(url, method){
    for (var i=0;i<RULES.length;i++){
      var r = RULES[i];
      if (r.method && method && String(r.method).toUpperCase() !== String(method).toUpperCase()) continue;
      if (url && url.indexOf(r.match) !== -1) return r;
    }
    return null;
  }
  function bodyText(r){
    if (typeof r.body === 'string') return r.body;
    if (r.json !== undefined && r.json !== null){ try { return JSON.stringify(r.json); } catch(e){ return '{}'; } }
    if ((r.status || 200) >= 400) return JSON.stringify({errors:[{message:'forced ' + (r.status||200) + ' by Browser.override()'}]});
    return '';
  }
  function hdrs(r){
    var h = {'content-type':'application/json'};
    if (r.headers) for (var k in r.headers) h[String(k).toLowerCase()] = r.headers[k];
    return h;
  }
  function note(r, url, kind){
    try {
      window.__browserOverrideHits.push({url:url, match:r.match, status:(r.spy?null:(r.status||200)), via:kind, spy:!!r.spy, t:Date.now()});
      console.warn('[override] ' + (r.spy ? 'SPY ' : 'faked ') + kind + ' ' + url + (r.spy ? '' : ' -> ' + (r.status||200)));
    } catch(e){}
  }
  var _fetch = window.fetch;
  window.fetch = function(input, init){
    try {
      var url = (typeof input === 'string') ? input : (input && input.url) || '';
      var method = (init && init.method) || (input && input.method) || 'GET';
      var r = pick(url, method);
      if (r){
        note(r, url, 'fetch');
        if (r.spy) return _fetch.apply(this, arguments);   // observe only, real request goes out
        var make = function(){
          var resp = new Response(bodyText(r), {status: r.status||200, statusText: r.statusText||'', headers: hdrs(r)});
          try { Object.defineProperty(resp, 'url', {value:url}); } catch(e){}
          return resp;
        };
        if (r.delayMs) return new Promise(function(res){ setTimeout(function(){res(make());}, r.delayMs); });
        return Promise.resolve(make());
      }
    } catch(e){ try{console.error('[override] fetch shim error', e);}catch(_){} }
    return _fetch.apply(this, arguments);
  };
  var _open = XMLHttpRequest.prototype.open;
  var _send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url){
    this.__ov_method = method; this.__ov_url = url;
    return _open.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function(){
    var r = null;
    try { r = pick(this.__ov_url || '', this.__ov_method || 'GET'); } catch(e){}
    if (!r) return _send.apply(this, arguments);
    note(r, this.__ov_url, 'xhr');
    if (r.spy) return _send.apply(this, arguments);   // observe only
    var xhr = this, text = bodyText(r);
    var fire = function(){
      try {
        Object.defineProperty(xhr, 'readyState',   {value:4, configurable:true});
        Object.defineProperty(xhr, 'status',       {value:r.status||200, configurable:true});
        Object.defineProperty(xhr, 'responseText', {value:text, configurable:true});
        Object.defineProperty(xhr, 'response',     {value:text, configurable:true});
        Object.defineProperty(xhr, 'responseURL',  {value:xhr.__ov_url, configurable:true});
      } catch(e){}
      try { if (xhr.onreadystatechange) xhr.onreadystatechange(); } catch(e){}
      try { xhr.dispatchEvent(new Event('readystatechange')); } catch(e){}
      try { xhr.dispatchEvent(new Event('load')); } catch(e){}
      try { xhr.dispatchEvent(new Event('loadend')); } catch(e){}
    };
    setTimeout(fire, r.delayMs || 0);
  };
  if (navigator.sendBeacon){
    var _beacon = navigator.sendBeacon.bind(navigator);
    navigator.sendBeacon = function(url, data){
      try { var r = pick(url || '', 'POST'); if (r){ note(r, url, 'beacon'); if (!r.spy) return true; } } catch(e){}
      return _beacon(url, data);
    };
  }
  window.__installBrowserOverrides(RULES_JSON);
})();
"""

    @staticmethod
    def _normalise_override_rules(rules) -> list[dict]:
        """Accept ``{match: spec}`` or ``[spec, ...]`` -> list of ``{match, ...}``.
        A spec that is a bare int is shorthand for ``{"status": <int>}``."""
        out: list[dict] = []
        items = rules.items() if isinstance(rules, dict) else [(None, r) for r in rules]
        for key, spec in items:
            if isinstance(spec, int):
                spec = {"status": spec}
            spec = dict(spec)
            if key is not None:
                spec.setdefault("match", key)
            if not spec.get("match"):
                raise ValueError(f"override rule needs a 'match' substring: {spec!r}")
            out.append(spec)
        return out

    def override(self, rules, *, persist: bool = True) -> list[dict]:
        """Install fake-response rules over ``fetch`` / ``XHR`` / ``sendBeacon``.

        ``rules`` is ``{url_substring: spec}`` or a list of specs (each with its
        own ``match``). ``spec`` fields: ``match`` (URL substring, required),
        ``status`` (default 200; >=400 with no body auto-fills a GraphQL-style
        ``{"errors":[...]}``), ``json``, ``body`` (raw string, wins over json),
        ``headers``, ``method``, ``delayMs``, ``spy`` (``True`` = observe only:
        record the hit in :meth:`override_hits` and let the real request go).
        A bare int spec is shorthand for ``{"status": <int>}``::

            b.override({"/api/cart": 500}); b.reload(); print(b.dialog_text())
            b.clear_overrides()

        ``persist=True`` also installs the shim at document-start for later
        navigations (catches requests fired during page load) -- that enables
        the CDP ``Page`` domain, which is **detectable**: debugging only.
        ``persist=False`` patches only the current document. Returns the rules.
        """
        norm = self._normalise_override_rules(rules)
        shim = self._OVERRIDE_SHIM_JS.replace("__RULES_JSON__", json.dumps(norm))
        if persist:
            if self._override_script_id:
                self.dom.remove_init_script(self._override_script_id)
            self._override_script_id = self.dom.add_init_script(shim)
        self.dom.evaluate(shim)
        self.log.info("override: %d rule(s) active%s - %s", len(norm),
                      "" if persist else " (this document only)",
                      ", ".join(r["match"] for r in norm))
        return norm

    def clear_overrides(self) -> None:
        """Remove every :meth:`override` rule (current page + future documents)
        and turn the ``Page`` domain back off."""
        if self._override_script_id:
            self.dom.remove_init_script(self._override_script_id)
            self._override_script_id = None
        with contextlib.suppress(Exception):
            self.dom.evaluate("window.__clearBrowserOverrides && window.__clearBrowserOverrides()")
        self.dom.disable_page()
        self.log.info("override: cleared")

    def override_hits(self) -> list[dict]:
        """Every faked / spied request since the shim was installed."""
        return self.dom.evaluate("window.__browserOverrideHits || []") or []

    # ── coordinates + the input dispatch points ─────────────────────────────

    def device_pixel_ratio(self) -> float:
        return self.dom.device_pixel_ratio()

    def frame_of_viewport(self, css_x: float, css_y: float) -> tuple[float, float]:
        """Viewport CSS px -> frame px (device px of the viewport screenshot)."""
        dpr = self.dom.device_pixel_ratio()
        return css_x * dpr, css_y * dpr

    def viewport_of_frame(self, fx: float, fy: float) -> tuple[float, float]:
        """Frame px -> viewport CSS px."""
        dpr = self.dom.device_pixel_ratio() or 1.0
        return fx / dpr, fy / dpr

    def click_viewport(self, x: float, y: float, *, button: str = "left",
                       double: bool = False, clicks: int | None = None,
                       modifiers=None) -> None:
        """Click a point in **viewport CSS px** -- the single dispatch point for
        every click. ``clicks=3`` = triple click; ``modifiers`` e.g.
        ``["Shift"]`` / ``"primary"`` (Cmd on macOS, Ctrl elsewhere)."""
        n = int(clicks) if clicks else (2 if double else 1)
        backend = self._prepare_input()
        backend.click(float(x), float(y), button=button, click_count=n,
                      modifiers=K.modifiers_from(modifiers))

    def click_frame(self, fx: float, fy: float, **kwargs) -> None:
        """Click a point in **frame px** (a template hit / ``m[X]``)."""
        x, y = self.viewport_of_frame(fx, fy)
        self.click_viewport(x, y, **kwargs)

    def move_mouse(self, x: float, y: float) -> None:
        """Move the pointer to viewport CSS ``(x, y)`` (fires mousemove/over)."""
        self._prepare_input().move(float(x), float(y))

    def hover(self, target, *, scroll_into_view: bool | None = None) -> bool:
        """Move the pointer onto ``target`` (anything :meth:`touch` accepts)
        without clicking -- for hover menus / tooltips. Returns whether it
        resolved."""
        point, space, ok = self._resolve_touch_point(target)
        want_siv = (self.SCROLL_TOUCH_INTO_VIEW if scroll_into_view is None
                    else scroll_into_view)
        if ok and want_siv and isinstance(target, (Element, str)):
            if self.scroll_into_view(target) != 0.0:
                point, space, ok = self._resolve_touch_point(target)
        if not ok:
            return False
        x, y = point if space == "viewport" else self.viewport_of_frame(*point)
        self._prepare_input().move(x, y)
        return True

    def touch(self, target, *, log_touches: bool | None = None,
              caller_ref: str | None = None, scroll_into_view: bool | None = None,
              retry: bool = False, retries: int = 3, retry_seconds: float = 0.75,
              **click_kwargs) -> bool:
        """Click a target. ``target`` may be:

        * a frame ``[x, y]`` -- e.g. ``m[X]`` from :meth:`match` (template *or*
          element hit);
        * a ``Template`` -- matched fresh, clicked in frame space;
        * an ``Element`` / ``TextElement`` / CSS selector string -- located fresh
          via the DOM and clicked at its centre (viewport space);
        * a rect dict with ``cx``/``cy`` (e.g. :meth:`find_element` output);
        * ``None`` -- no-op, returns ``False``.

        ``scroll_into_view`` (default :attr:`SCROLL_TOUCH_INTO_VIEW`): an
        Element / selector that resolves off-screen is wheel-scrolled just onto
        the visible surface first, then re-resolved.

        ``retry=True`` (Element / selector / Template targets): after clicking,
        wait ``retry_seconds`` and re-resolve; if the target is still there,
        click again -- up to ``retries`` clicks. The return value then means
        "the target is gone" (``True``) vs "still present" (``False``).
        Without ``retry`` it returns whether a click was dispatched.

        ``click_kwargs`` go to :meth:`click_viewport` (``button``, ``double``,
        ``clicks``, ``modifiers``). Logging: ``log_touches=True`` per call,
        ``with b.log_touches():`` per block, or :attr:`LOG_TOUCHES`.
        """
        on = self._touch_logging_on(log_touches)
        ref = (caller_ref or self._caller_ref()) if on else ""
        started = time.perf_counter() if on else None

        point, space, ok = self._resolve_touch_point(target)
        relocatable = isinstance(target, (Element, str))

        scrolled = False
        want_siv = (self.SCROLL_TOUCH_INTO_VIEW if scroll_into_view is None
                    else scroll_into_view)
        if ok and want_siv and relocatable:
            # A fast no-op (one DOM read) when the click point is already inside.
            if self.scroll_into_view(target,
                                     caller_ref=caller_ref or self._caller_ref()) != 0.0:
                scrolled = True
                point, space, ok = self._resolve_touch_point(target)

        if ok and relocatable and self.CHECK_OCCLUSION and space == "viewport":
            self._warn_if_covered(target, point)

        def _do_click(pt, sp):
            if sp == "viewport":
                self.click_viewport(pt[0], pt[1], **click_kwargs)
            else:
                self.click_frame(pt[0], pt[1], **click_kwargs)

        if ok:
            _do_click(point, space)

        retryable = bool(retry) and isinstance(target, (Element, Template, str))
        if retryable and ok:
            name = getattr(target, "name", target)
            n = max(1, int(retries))
            for attempt in range(1, n + 1):
                time.sleep(retry_seconds)
                pt, sp, still = self._resolve_touch_point(target)
                if not still:
                    ok = True
                    break
                ok = False
                if attempt >= n:
                    self.log.warning("touch: %s still present after %d click(s) "
                                     "-- retry exhausted", name, n)
                    break
                self.log.info("touch: %s still present -- re-click %d/%d",
                              name, attempt + 1, n)
                _do_click(pt, sp)
        elif retry and not retryable:
            self.log.warning("touch(retry=True) ignored -- needs an Element / "
                             "TextElement / selector / Template target to verify "
                             "(got %s)", type(target).__name__)

        if started is not None:
            self._touch_log_end(target, point, space, started, ok=ok, ref=ref,
                                note="scrolled into view" if scrolled else "")
        return ok

    click = touch     # b.click(SIGN_IN_ELE) reads naturally too

    def _resolve_touch_point(self, target):
        """``(point | None, space, ok)`` for a :meth:`touch` target -- ``space``
        is ``"frame"`` / ``"viewport"`` / ``"-"``."""
        if target is None:
            return None, "-", False
        if isinstance(target, (Element, str)):
            rect = self.find_element(target)
            if not rect:
                return None, "viewport", False
            return (rect["cx"], rect["cy"]), "viewport", True
        if isinstance(target, dict) and "cx" in target and "cy" in target:
            return (target["cx"], target["cy"]), "viewport", True
        if isinstance(target, Template):
            point = self.find(target)
            if point is None:
                return None, "frame", False
            return (point[0], point[1]), "frame", True
        if isinstance(target, (list, tuple)) and len(target) == 2:
            return (target[0], target[1]), "frame", True
        raise TypeError("touch() expects a Template, Element, selector str, [x, y], "
                        f"rect dict, or None -- got {target!r}")

    def _warn_if_covered(self, target, point) -> None:
        try:
            covered = self.dom.covers(element_js(target), point[0], point[1])
            if covered is not False:
                return
            hit = self.dom.hit_test(point[0], point[1]) or {}
        except Exception:  # noqa: BLE001 - diagnostics must never break a click
            return
        self.log.warning(
            "touch: %s is covered at (%d, %d) by <%s id=%r class=%r> %r -- the click "
            "lands on that instead (cookie banner / modal / sticky header?)",
            getattr(target, "name", target), round(point[0]), round(point[1]),
            hit.get("tag"), hit.get("id"), hit.get("cls"), hit.get("text"))

    # ── keyboard ─────────────────────────────────────────────────────────────

    def type_text(self, text: str, *, delay: float | None = None,
                  jitter: float | None = None) -> None:
        """Type into whatever has focus, one real key event per character
        (``delay`` + random ``jitter`` seconds between keys). Characters with
        no US-layout key go through :meth:`insert_text`."""
        self._prepare_input().type_text(str(text), delay=delay, jitter=jitter)

    def insert_text(self, text: str) -> None:
        """Insert ``text`` at the caret in one shot (like a paste / IME commit
        -- fires ``input`` but no per-key events)."""
        self._prepare_input().insert_text(str(text))

    # macOS routes editing shortcuts through the app's key bindings, which
    # synthetic CDP key events bypass -- so the editing command is named
    # explicitly (Chrome's ``commands`` field), as Puppeteer does.
    _MAC_EDIT_COMMANDS = {
        ("a", K.META): "selectAll", ("c", K.META): "copy", ("x", K.META): "cut",
        ("v", K.META): "paste", ("z", K.META): "undo", ("z", K.META | K.SHIFT): "redo",
    }
    _MODIFIER_ORDER = (("Control", K.CTRL), ("Alt", K.ALT), ("Meta", K.META),
                       ("Shift", K.SHIFT))

    def press(self, key, *, modifiers=None, times: int = 1,
              interval: float = 0.06) -> None:
        """Press (down + up) one key, ``times`` times.

        ``key``: a name (``"Enter"``, ``"Tab"``, ``"Escape"``, ``"ArrowDown"``,
        ``"PageDown"``, ``"F5"``...), a single character, or a Windows VK int
        (``keys.VK_TAB``) for code ported from the Windows engine.
        ``modifiers``: ``"Shift"`` / ``["Control", "Shift"]`` / ``"primary"``
        (Cmd on macOS, Ctrl elsewhere); the modifier keys are pressed around
        the key like a real chord."""
        kd = K.key_def(key)
        mods = K.modifiers_from(modifiers)
        backend = self._prepare_input()
        commands = None
        if K.IS_MAC and backend.name == "cdp":
            cmd = self._MAC_EDIT_COMMANDS.get((kd.key.lower(), mods))
            if cmd:
                commands = [cmd]
        mod_keys = [K.key_def(n) for n, bit in self._MODIFIER_ORDER if mods & bit]
        for i in range(max(1, int(times))):
            held = 0
            for mk in mod_keys:
                held |= K.modifier_bit(mk)
                backend.key_down(mk, modifiers=held)
            backend.press(kd, modifiers=mods, commands=commands)
            for mk in reversed(mod_keys):
                held &= ~K.modifier_bit(mk)
                backend.key_up(mk, modifiers=held)
            if i + 1 < times:
                time.sleep(interval)

    def hotkey(self, *keys) -> None:
        """Chord shortcut: ``b.hotkey("primary", "a")`` / ``b.hotkey("Shift", "Tab")``."""
        if not keys:
            raise ValueError("hotkey() needs at least one key")
        *mods, last = keys
        self.press(last, modifiers=mods or None)

    def select_all(self) -> None:
        """Cmd+A (macOS) / Ctrl+A in the focused field."""
        self.press("a", modifiers="primary")

    # Typeahead widgets (Wikipedia, many React / Vue search boxes) REPLACE the
    # field with a new node when it gains focus, so the original target is gone
    # by the time we check it: fall back to the focused editable element.
    _FOCUSED_FIELD_JS = (
        "function __beEditable(e){return !!e&&(e.isContentEditable||e.tagName==='INPUT'"
        "||e.tagName==='TEXTAREA'||e.tagName==='SELECT');}"
        "var __beSwapped=false;if(!el&&__beEditable(document.activeElement)){"
        "el=document.activeElement;__beSwapped=true;}"
    )

    _FIELD_VALUE_JS = (
        "var el=(__EXPR__);" + _FOCUSED_FIELD_JS + "if(!el)return null;"
        "function val(e){if(!e)return null;if(e.isContentEditable)return e.innerText;"
        "if('value' in e && e.tagName!=='BUTTON' && e.tagName!=='LI')return String(e.value);"
        "return null;}"
        "var t=el;var v=val(el);"
        "if(v===null){var a=document.activeElement;if(a&&el.contains(a)){t=a;v=val(a);}}"
        "return {value:v, type:(t.type||'').toLowerCase(), swapped:__beSwapped};"
    )

    def _field_value(self, target) -> dict | None:
        return self.dom.call(self._FIELD_VALUE_JS.replace("__EXPR__", element_js(target)))

    _JS_CLEAR = (
        "var el=(__EXPR__);" + _FOCUSED_FIELD_JS + "if(!el)return false;"
        "var a=document.activeElement;if(!('value' in el)&&a&&el.contains(a))el=a;"
        "if(el.isContentEditable){el.innerText='';}"
        "else{var proto=el.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;"
        "var d=Object.getOwnPropertyDescriptor(proto,'value');"
        "if(d&&d.set){d.set.call(el,'');}else{el.value='';}}"
        "el.dispatchEvent(new Event('input',{bubbles:true}));"
        "el.dispatchEvent(new Event('change',{bubbles:true}));return true;"
    )

    def fill(self, target, text: str, *, clear: bool = True, verify: bool = True,
             delay: float | None = None, timeout: float = 5.0) -> bool:
        """Click into a field, clear it, and type ``text`` with real key events.

        ``target``: Element / TextElement / selector. Clearing = triple-click
        (selects an input's text) + Backspace, then Cmd/Ctrl+A + Backspace if
        anything is left (textareas), then a JS clear as a last resort.

        Returns whether the field ended up holding ``text`` (``verify=True``,
        whitespace-trimmed compare); pass ``verify=False`` for fields that
        reformat what you type (card numbers, phone masks) -- it then returns
        whether the field was found and typed into. Field values are never
        logged for password inputs."""
        name = getattr(target, "name", target)
        if self.wait_for_element(target, timeout=timeout) is None:
            self.log.warning("fill: %s not found within %.0fs", name, timeout)
            return False
        if not self.touch(target, clicks=3 if clear else 1):
            self.log.warning("fill: could not click %s", name)
            return False
        time.sleep(0.05)
        if clear:
            state = self._field_value(target) or {}
            if state.get("value"):
                self.press("Backspace")
                state = self._field_value(target) or {}
            if state.get("value"):
                self.select_all()
                self.press("Backspace")
                state = self._field_value(target) or {}
            if state.get("value"):
                self.log.info("fill: %s did not clear with keys -- clearing via JS", name)
                self.dom.call(self._JS_CLEAR.replace("__EXPR__", element_js(target)))
        if text:
            self.type_text(str(text), delay=delay)
        if not verify:
            return True
        state = self._field_value(target) or {}
        if state.get("swapped"):
            self.log.debug("fill: %s was replaced on focus -- checked the focused field", name)
        got = state.get("value")
        ok = (got or "").strip() == str(text).strip()
        if not ok:
            if state.get("type") == "password":
                self.log.warning("fill: %s value mismatch after typing (password "
                                 "field -- values not logged)", name)
            else:
                self.log.warning("fill: %s holds %r after typing %r", name, got, text)
        return ok

    _SET_VALUE_JS = (
        "var el=(__EXPR__);if(!el)return null;"
        "var protos=[HTMLInputElement.prototype,HTMLTextAreaElement.prototype,"
        "HTMLSelectElement.prototype];var d=null;"
        "for(var i=0;i<protos.length&&!d;i++){if(protos[i].isPrototypeOf(el))"
        "d=Object.getOwnPropertyDescriptor(protos[i],'value');}"
        "if(d&&d.set){d.set.call(el,__VALUE__);}else{el.value=__VALUE__;}"
        "el.dispatchEvent(new Event('input',{bubbles:true}));"
        "el.dispatchEvent(new Event('change',{bubbles:true}));return String(el.value);"
    )

    def set_value(self, target, value) -> str | None:
        """Set a field's value in page JS (React-safe native setter + ``input``
        / ``change`` events) -- for ``date`` / ``time`` / ``color`` / ``range``
        inputs whose typed form depends on the OS locale. Prefer :meth:`fill`
        (real key events) for text. Returns the value the field reports."""
        return self.dom.call(self._SET_VALUE_JS.replace("__EXPR__", element_js(target))
                             .replace("__VALUE__", json.dumps(str(value))))

    _SELECT_OPTION_JS = r"""
var el=(__EXPR__); var WANT_VALUE=__VALUE__, WANT_LABEL=__LABEL__, WANT_INDEX=__INDEX__;
if(!el || el.tagName!=='SELECT') return {err:'not a <select>'};
var opts=Array.prototype.slice.call(el.options), pick=null;
function t(o){ return (o.text||'').replace(/\s+/g,' ').trim(); }
if(WANT_VALUE!==null) pick=opts.find(function(o){return o.value===WANT_VALUE;})||null;
if(!pick && WANT_LABEL!==null){
  pick=opts.find(function(o){return t(o)===WANT_LABEL;})
    || opts.find(function(o){return t(o).toLowerCase().indexOf(WANT_LABEL.toLowerCase())!==-1;}) || null;
}
if(!pick && WANT_INDEX!==null) pick=opts[WANT_INDEX]||null;
if(!pick) return {err:'no such option', options:opts.slice(0,40).map(t)};
el.focus();
var d=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value');
if(d&&d.set){d.set.call(el,pick.value);}else{el.value=pick.value;}
el.dispatchEvent(new Event('input',{bubbles:true}));
el.dispatchEvent(new Event('change',{bubbles:true}));
return {value:el.value, text:t(pick)};
"""

    def select_option(self, target, value: str | None = None, *, label: str | None = None,
                      index: int | None = None) -> str | None:
        """Choose an option of a native ``<select>`` by ``value``, visible
        ``label`` (exact, then case-insensitive substring) or ``index``, and fire
        ``input`` + ``change``. Returns the selected value, or ``None``.

        Done in page JS on purpose: a native select's dropdown is drawn by the
        OS outside the page, where no page coordinate can reach it. Custom
        (div-based) dropdowns are ordinary elements -- ``touch`` them."""
        if value is None and label is None and index is None:
            raise ValueError("select_option() needs value=, label= or index=")
        body = (self._SELECT_OPTION_JS
                .replace("__EXPR__", element_js(target))
                .replace("__VALUE__", json.dumps(value))
                .replace("__LABEL__", json.dumps(label))
                .replace("__INDEX__", json.dumps(index)))
        res = self.dom.call(body) or {}
        if res.get("err"):
            self.log.warning("select_option(%s): %s%s", getattr(target, "name", target),
                             res["err"], f" -- options: {res['options']}" if res.get("options") else "")
            return None
        return res.get("value")

    def set_checked(self, target, checked: bool = True) -> bool:
        """Make a checkbox / radio ``checked`` (clicking it -- or its ``<label>``
        when the input itself is visually hidden). Returns whether it ended up
        in the wanted state."""
        expr = element_js(target)
        read = f"var el=({expr});return el ? !!el.checked : null;"
        state = self.dom.call(read)
        if state is None:
            return False
        if state == bool(checked):
            return True
        if not self.touch(target):
            self.click_dom(f"(function(){{var el=({expr});"
                           "return el && ((el.labels && el.labels[0]) || el.closest('label'));})()")
        time.sleep(0.05)
        return self.dom.call(read) == bool(checked)

    # ── window ───────────────────────────────────────────────────────────────

    def window_info(self) -> tuple[int, dict]:
        """``(windowId, bounds)`` from CDP ``Browser.getWindowForTarget``."""
        res = browser_command(self.port, "Browser.getWindowForTarget",
                              {"targetId": self.dom.target_id})
        return int(res["windowId"]), res.get("bounds", {})

    def window_bounds(self) -> dict:
        """``{window_id, left, top, width, height, right, bottom, state}`` in
        screen points (``state``: normal / minimized / maximized / fullscreen)."""
        wid, b = self.window_info()
        left, top = int(b.get("left", 0)), int(b.get("top", 0))
        width, height = int(b.get("width", 0)), int(b.get("height", 0))
        return {"window_id": wid, "left": left, "top": top, "width": width,
                "height": height, "right": left + width, "bottom": top + height,
                "state": b.get("windowState", "normal")}

    def set_window_bounds(self, bounds) -> dict:
        """Move/resize the window. ``bounds`` is ``(left, top, right, bottom)``
        (the Windows engine's convention) or a dict with ``left/top/width/height``.
        Leaves maximized/fullscreen first. Returns the new :meth:`window_bounds`."""
        if isinstance(bounds, dict):
            left, top = bounds.get("left", 0), bounds.get("top", 0)
            width, height = bounds["width"], bounds["height"]
        else:
            left, top, right, bottom = bounds
            width, height = right - left, bottom - top
        wid, cur = self.window_info()
        if cur.get("windowState", "normal") != "normal":
            browser_command(self.port, "Browser.setWindowBounds",
                            {"windowId": wid, "bounds": {"windowState": "normal"}})
            time.sleep(0.2)
        browser_command(self.port, "Browser.setWindowBounds", {
            "windowId": wid, "bounds": {"left": int(left), "top": int(top),
                                        "width": int(width), "height": int(height)}})
        time.sleep(0.15)
        return self.window_bounds()

    resize = set_window_bounds

    def _set_window_state(self, state: str) -> None:
        wid, _ = self.window_info()
        browser_command(self.port, "Browser.setWindowBounds",
                        {"windowId": wid, "bounds": {"windowState": state}})

    def maximize(self) -> None:
        self._set_window_state("maximized")

    def minimize(self) -> None:
        self._set_window_state("minimized")

    def restore(self) -> None:
        self._set_window_state("normal")

    def browser_pid(self) -> int | None:
        """PID of this Chrome's browser process (launched or attached)."""
        if self.process is not None and getattr(self.process, "pid", None):
            return self.process.pid
        if self._pid is None:
            from browser_engine.launcher import pid_for_port   # lazy: launcher imports us
            self._pid = pid_for_port(self.port)
        return self._pid

    def bring_to_front(self) -> bool:
        """Make this tab the active tab and its window the frontmost, focused
        window (un-minimising it). Needed only for ``input_method="os"``.
        Returns ``document.hasFocus()`` afterwards."""
        with contextlib.suppress(*self._NAV_ERRORS):
            if self.dom.evaluate("document.hasFocus() && document.visibilityState==='visible'"):
                return True
        with contextlib.suppress(Exception):
            if self.window_bounds()["state"] == "minimized":
                self.restore()
        with contextlib.suppress(Exception):
            self.dom.send("Page.bringToFront")
        if sys.platform == "darwin":
            pid = self.browser_pid()
            if pid:
                activate_pid_macos(pid)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            with contextlib.suppress(*self._NAV_ERRORS):
                if self.dom.evaluate("document.hasFocus()"):
                    return True
            time.sleep(0.1)
        return False

    focus = bring_to_front

    # ── tabs ─────────────────────────────────────────────────────────────────

    def tabs(self) -> list[dict]:
        """Every page tab: ``[{id, url, title, current}]``."""
        return [{"id": t.get("id"), "url": t.get("url"), "title": t.get("title"),
                 "current": t.get("id") == self._target_id}
                for t in list_targets(self.port)]

    def new_tab(self, url: str = "about:blank", *, switch: bool = True,
                wait: bool = True, timeout: float = 20.0) -> str:
        """Open a tab at ``url``; with ``switch`` this Browser drives it from now
        on. Returns the new tab id."""
        url = normalise_nav_url(url) or "about:blank"
        tid = open_new_tab(self.port, url).get("id")
        if switch and tid:
            self.switch_tab(tid)
            if wait and url != "about:blank":
                self.wait_ready(timeout=timeout)
        return tid

    def switch_tab(self, which) -> DomReader:
        """Drive another tab: ``which`` = a tab id, an index into :meth:`tabs`,
        or a substring of its URL / title. Activates it (brings it to front)."""
        targets = list_targets(self.port)
        chosen = None
        if isinstance(which, int):
            chosen = targets[which] if -len(targets) <= which < len(targets) else None
        else:
            chosen = next((t for t in targets if t.get("id") == which), None) or next(
                (t for t in targets if which in t.get("url", "")
                 or which in t.get("title", "")), None)
        if chosen is None:
            raise DomReaderError(f"no tab matching {which!r} on port {self.port}")
        with contextlib.suppress(Exception):
            activate_target(self.port, chosen["id"])
        return self.attach_dom(target_id=chosen["id"])

    def close_tab(self, target_id: str | None = None) -> None:
        """Close a tab (default: the current one -- then re-attach to whichever
        tab is showing). Closing a window's last tab closes the window."""
        tid = target_id or self._target_id
        if not tid:
            return
        close_target(self.port, tid)
        if tid == self._target_id:
            self.close()
            self._target_id = None
            time.sleep(0.3)
            with contextlib.suppress(Exception):
                self.attach_dom()

    def close_extra_tabs(self) -> int:
        """Close every tab except the one this Browser drives. Returns the count."""
        if self._target_id is None:
            self.attach_dom()
        closed = 0
        for t in list_targets(self.port):
            if t.get("id") != self._target_id and close_target(self.port, t["id"]):
                closed += 1
        return closed

    # ── scrolling (real wheel input + scrollY feedback) ──────────────────────

    def _scroll_metrics(self) -> dict:
        """``{y, x, vh, vw, sh, sw}`` -- scroll offset, viewport size, full
        scrollable size (CSS px), in one round trip."""
        return self.dom.call(
            "var e=document.scrollingElement||document.documentElement;"
            "return {y:(e&&e.scrollTop)||window.scrollY||0,"
            " x:(e&&e.scrollLeft)||window.scrollX||0,"
            " vh:window.innerHeight, vw:window.innerWidth,"
            " sh:(e&&e.scrollHeight)||0, sw:(e&&e.scrollWidth)||0};")

    def _settle_scroll(self, before: float, *, timeout: float = 1.2,
                       min_wait: float = 0.25) -> float:
        """Poll ``scrollY`` until a (possibly smooth-animated) scroll stops."""
        start = time.monotonic()
        last, stable = None, 0
        while True:
            y = float(self._scroll_metrics()["y"])
            elapsed = time.monotonic() - start
            stable = stable + 1 if (last is not None and abs(y - last) < 0.5) else 0
            last = y
            if stable >= 2 and (abs(y - before) >= 0.5 or elapsed >= min_wait):
                return y
            if elapsed >= timeout:
                return y
            time.sleep(0.04)

    def scroll_by(self, dy: float, *, tol: float = 12.0, max_iters: int = 10,
                  log_scrolls: bool | None = None, caller_ref: str | None = None,
                  _action: str | None = None) -> float:
        """Scroll the page vertically by ``dy`` CSS px (``+`` = down) with real
        mouse-wheel input aimed at the viewport centre, correcting against
        ``scrollY`` each step. Stops within ``tol`` px, at the top/bottom, when
        the wheel stops moving the page, or after ``max_iters``. Returns the px
        actually moved.

        The page must scroll at the document level; a wheel over an inner
        scroll container moves that container instead (scrollY then stays put
        and this returns ~0)."""
        m0 = self._scroll_metrics()
        start_y = float(m0["y"])
        max_y = max(0.0, float(m0["sh"]) - float(m0["vh"]))
        target_y = min(max(start_y + dy, 0.0), max_y)
        cx, cy = float(m0["vw"]) / 2.0, float(m0["vh"]) / 2.0
        backend = self._prepare_input()

        gain = 1.0              # page px per wheel px, re-measured every step
        y, last_dir, flipped = start_y, 0, False
        for _ in range(max_iters):
            remaining = target_y - y
            if abs(remaining) <= tol:
                break
            this_dir = 1 if remaining > 0 else -1
            if last_dir and this_dir != last_dir and abs(remaining) < 60:
                break                       # overshot by a hair: as close as it gets
            delta = max(-3000.0, min(3000.0, remaining / gain))
            if abs(delta) < 20:
                delta = 20.0 * this_dir
            steps = max(1, min(8, int(abs(delta) // 150) + 1))
            before = y
            backend.wheel(cx, cy, delta, steps=steps)
            y = self._settle_scroll(before)
            moved = y - before
            if abs(moved) < 1.0:
                break                       # an edge / nothing scrolls under the pointer
            if moved * this_dir < 0 and hasattr(backend, "invert_wheel") and not flipped:
                backend.invert_wheel = not backend.invert_wheel
                flipped = True
                self.log.warning("scroll: the wheel moved the page the wrong way -- "
                                 "inverting wheel direction for this backend")
                continue
            last_dir = this_dir
            gain = max(0.2, min(5.0, abs(moved) / abs(delta)))

        if self._scroll_logging_on(log_scrolls):
            self._scroll_log(_action or f"by {int(dy):+d}", start_y, y,
                             viewport_h=m0["vh"], caller=caller_ref)
        return y - start_y

    def scroll_page(self, pages: float = 1, *, direction: str = "down", **kw) -> float:
        """Scroll ``pages`` x 90% of the viewport height (10% overlap)."""
        vh = self._scroll_metrics()["vh"]
        sign = -1.0 if direction == "up" else 1.0
        kw.setdefault("_action", f"page {direction}" + ("" if pages == 1 else f" x{pages}"))
        return self.scroll_by(sign * 0.9 * vh * pages, **kw)

    def scroll_to(self, y: float, **kw) -> float:
        """Scroll so ``scrollY`` lands at ``y`` CSS px (clamped)."""
        cur = self._scroll_metrics()["y"]
        kw.setdefault("_action", f"to {int(y)}")
        return self.scroll_by(y - cur, **kw)

    def scroll_to_top(self, **kw) -> float:
        kw.setdefault("_action", "to top")
        return self.scroll_by(-self._scroll_metrics()["y"], **kw)

    def scroll_to_bottom(self, **kw) -> float:
        m = self._scroll_metrics()
        kw.setdefault("_action", "to bottom")
        return self.scroll_by(m["sh"] - m["vh"] - m["y"], **kw)

    def _viewport_rect_of(self, target, *, margin: float = 0) -> dict | None:
        """Viewport rect + intersection facts for a re-resolvable target
        (Element / TextElement / selector / rect dict), else ``None``."""
        if isinstance(target, Element):
            _key, sel_or_expr, is_js, _rv = coerce(target)
            return self.dom.viewport_rect(sel_or_expr, margin=margin, is_js=is_js)
        if isinstance(target, str):
            return self.dom.viewport_rect(target, margin=margin)
        if isinstance(target, dict) and "cx" in target and "cy" in target:
            if "iv" in target and "vh" in target:
                return target
            m = self._scroll_metrics()
            vw, vh = m["vw"], m["vh"]
            r = dict(target)
            x, y = r.get("x", r["cx"]), r.get("y", r["cy"])
            w, h = r.get("w", 0), r.get("h", 0)
            r["above"], r["below"] = (y + h) <= margin, y >= vh - margin
            r["left"], r["right"] = (x + w) <= margin, x >= vw - margin
            r["iv"] = not (r["above"] or r["below"] or r["left"] or r["right"])
            r.setdefault("visible", True)
            r["vw"], r["vh"] = vw, vh
            return r
        return None

    def in_viewport(self, target, *, margin: float = 0, fully: bool = False) -> bool:
        """Is ``target`` on the visible surface right now? ``target``: Element /
        TextElement / selector / rect dict / frame ``[x, y]`` / Template.
        ``margin`` shrinks every edge; ``fully`` requires the whole rect inside."""
        rect = self._viewport_rect_of(target, margin=margin)
        if rect is None:
            pt = self.find(target) if isinstance(target, Template) else (
                target if isinstance(target, (list, tuple)) and len(target) == 2 else None)
            if pt is None:
                return False
            cssx, cssy = self.viewport_of_frame(pt[0], pt[1])
            m = self._scroll_metrics()
            return (margin <= cssx <= m["vw"] - margin
                    and margin <= cssy <= m["vh"] - margin)
        self.log.debug("in_viewport(%s) -> %s", self._touch_descr(target), rect)
        if not rect.get("visible"):
            return False
        if fully:
            vw, vh = rect.get("vw"), rect.get("vh")
            return (rect["x"] >= margin and rect["y"] >= margin
                    and rect["x"] + rect["w"] <= vw - margin
                    and rect["y"] + rect["h"] <= vh - margin)
        return bool(rect.get("iv"))

    def scroll_into_view(self, target, *, margin: float = 24,
                         log_scrolls: bool | None = None,
                         caller_ref: str | None = None) -> float:
        """Bring a re-resolvable target onto the visible surface with the LEAST
        scrolling (not centred). No-op (``0.0``) when its centre is already at
        least ``margin`` px inside, or when it can't be resolved. Returns the
        px scrolled (``+`` = down)."""
        rect = self._viewport_rect_of(target)
        if rect is None:
            return 0.0
        vh = rect.get("vh") or self._scroll_metrics()["vh"]
        cy = rect["cy"]
        if margin <= cy <= vh - margin:
            return 0.0
        inset = min(140.0, vh * 0.4)
        dy = (cy - inset) if cy < margin else (cy - (vh - inset))
        name = getattr(target, "name", "target")
        return self.scroll_by(dy, log_scrolls=log_scrolls, caller_ref=caller_ref,
                              _action=f"into view: {name}")

    # ── templates ────────────────────────────────────────────────────────────

    def capture_frame(self):
        """The viewport as a BGR numpy array in **frame px** (one CDP
        ``Page.captureScreenshot`` -- works with the window covered or in the
        background; not while minimised on some systems)."""
        return self.dom.screenshot_bgr()

    def find_template(self, template, *, threshold: float | None = None,
                      timeout: float = 0.0, poll: float = 0.4):
        """Frame ``[x, y]`` centre of a template (``Template`` or file name), or
        ``None``. ``timeout > 0`` polls until it appears."""
        file_name = getattr(template, "fileName", template)
        thr = threshold if threshold is not None else getattr(template, "threshold", 0.9)
        deadline = time.monotonic() + timeout
        while True:
            point = find_template_in_frame(self.capture_frame(), file_name, thr)
            if point is not None or time.monotonic() >= deadline:
                return point
            time.sleep(poll)

    def click_template(self, template, *, threshold: float | None = None,
                       timeout: float = 0.0, **click_kwargs) -> bool:
        """Template-match in a fresh capture and click its centre."""
        point = self.find_template(template, threshold=threshold, timeout=timeout)
        if point is None:
            return False
        self.click_frame(point[0], point[1], **click_kwargs)
        return True

    # ── unified matching (templates + elements + text) ───────────────────────

    def _probe_elements(self, items, require_visible) -> ElementMatches:
        """ONE DOM round trip -> ``ElementMatches`` with frame ``[x, y]``
        values (CSS centre x devicePixelRatio) and the CSS rect via ``.raw``."""
        specs = coerce_all(items, require_visible=require_visible)
        result = ElementMatches()
        if not specs:
            return result
        rects = self.dom.present_map(specs)
        dpr = self.dom.device_pixel_ratio() if any(rects.values()) else 1.0
        for key, *_ in specs:
            rect = rects.get(key)
            point = [rect["cx"] * dpr, rect["cy"] * dpr] if rect else None
            result.set(key, point, raw=rect)
        return result

    # -- logging switches ----------------------------------------------------

    @contextlib.contextmanager
    def log_matches(self, enabled: bool = True):
        """Scope match logging to a block (reverts on exit, nests)::

            with b.log_matches():
                m = b.match(SIGN_IN_ELE, ACCOUNT_TXT)   # logged + outlined dump
        """
        prev = self._log_matches
        self._log_matches = enabled
        try:
            yield self
        finally:
            self._log_matches = prev

    def _match_logging_on(self, override: bool | None) -> bool:
        if override is not None:
            return override
        if self._log_matches is not None:
            return self._log_matches
        return self.LOG_MATCHES

    @contextlib.contextmanager
    def log_touches(self, enabled: bool = True):
        """Scope :meth:`touch` logging to a block (reverts on exit, nests)."""
        prev = self._log_touches
        self._log_touches = enabled
        try:
            yield self
        finally:
            self._log_touches = prev

    def _touch_logging_on(self, override: bool | None) -> bool:
        if override is not None:
            return override
        if self._log_touches is not None:
            return self._log_touches
        return self.LOG_TOUCHES

    @contextlib.contextmanager
    def log_scrolls(self, enabled: bool = True):
        """Scope scroll logging to a block (reverts on exit, nests)."""
        prev = self._log_scrolls
        self._log_scrolls = enabled
        try:
            yield self
        finally:
            self._log_scrolls = prev

    def _scroll_logging_on(self, override: bool | None) -> bool:
        if override is not None:
            return override
        if self._log_scrolls is not None:
            return self._log_scrolls
        return self.LOG_SCROLLS

    def set_logging(self, *, matches: bool | None = None, touches: bool | None = None,
                    scrolls: bool | None = None, outlines: bool | None = None) -> "Browser":
        """Set this instance's debug-log flags (``None`` leaves one as is).
        Returns ``self``: ``b = open_browser().set_logging(matches=True)``."""
        if matches is not None:
            self.LOG_MATCHES = matches
        if touches is not None:
            self.LOG_TOUCHES = touches
        if scrolls is not None:
            self.LOG_SCROLLS = scrolls
        if outlines is not None:
            self.LOG_MATCH_OUTLINES = outlines
        return self

    _MATCH_LOG_VERBS = {
        "match": ("Looking for matching elements", "Found these matches"),
        "wait_for": ("Waiting for", "wait_for matched"),
    }

    def _caller_ref(self) -> str:
        """``"<file>:<line>"`` of the first frame outside the engine package --
        the flow code that called ``match`` / ``touch`` etc."""
        frame = sys._getframe(1)
        while frame is not None and _in_engine(frame.f_code.co_filename):
            frame = frame.f_back
        if frame is None:
            return "?"
        return f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}"

    def _match_log_start(self, items, *, action: str = "match", label: str | None = None,
                         caller: str | None = None) -> tuple[float, dict]:
        names = [getattr(it, "name", it) for it in items]
        verb = label or self._MATCH_LOG_VERBS.get(action, (action, action))[0]
        ref = caller or self._caller_ref()
        files: dict[str, str] = {}
        try:
            files = self.debug_dump(label=action)
        except Exception as error:  # noqa: BLE001 - tracing must never break a match
            self.log.debug("match logging: debug_dump failed: %s", error)
        self.log.info("%s [%s] %s  in - screenshot: %s , html dom: %s",
                      verb, ref, names, files.get("image", "<none>"),
                      files.get("html", "<none>"))
        return time.perf_counter(), files

    def _match_log_end(self, result: Matches, started: float, *, action: str = "match",
                       label: str | None = None, polls: int | None = None, frame=None,
                       items=(), files: dict | None = None) -> None:
        elapsed = time.perf_counter() - started
        head = label or self._MATCH_LOG_VERBS.get(action, (action, action))[1]
        hits = {k: [round(c) for c in v] for k, v in result.asDict().items() if v is not None}
        misses = [k for k, v in result.asDict().items() if v is None]
        tail = f"  (no match: {misses})" if misses else ""
        poll_note = f" over {polls} poll(s)" if polls else ""
        self.log.info("%s %s  in %.3f seconds%s%s", head, hits, elapsed, poll_note, tail)
        self._outline_match_screenshot(result, items, frame, files)

    # -- match-log screenshot outlining (frame px throughout) ------------------

    @staticmethod
    def _draw_tag(canvas, text: str, x: int, y: int, colour) -> None:
        import cv2
        font, scale, thick = cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1
        (tw, th), base = cv2.getTextSize(text, font, scale, thick)
        _h, w = canvas.shape[:2]
        x = max(0, min(int(x), w - tw - 6))
        top = int(y) - th - base - 4
        if top < 0:
            top = int(y) + 4
        cv2.rectangle(canvas, (x, top), (x + tw + 6, top + th + base + 4), colour, -1)
        cv2.putText(canvas, text, (x + 3, top + th + 2), font, scale,
                    (255, 255, 255), thick, cv2.LINE_AA)

    def _match_box_frame(self, item, result, dpr: float):
        """``(x0, y0, x1, y1)`` frame px around a *found* target, else ``None``."""
        if not result.found(item):
            return None
        point = result.get(item)
        if isinstance(item, Element):
            rect = result.raw(item)
            if isinstance(rect, dict) and "w" in rect and "h" in rect:
                return (rect["x"] * dpr, rect["y"] * dpr,
                        (rect["x"] + rect["w"]) * dpr, (rect["y"] + rect["h"]) * dpr)
            if point is None:
                return None
            return point[0] - 8, point[1] - 8, point[0] + 8, point[1] + 8
        if point is None:
            return None
        half_w = half_h = 18.0
        try:
            tmpl = load_template_image(resolve_template_path(getattr(item, "fileName", item)))
            th, tw = tmpl.shape[:2]
            half_w, half_h = tw / 2.0, th / 2.0
        except Exception:  # noqa: BLE001
            pass
        return point[0] - half_w, point[1] - half_h, point[0] + half_w, point[1] + half_h

    _OUTLINE_GREEN = (0, 200, 0)      # BGR
    _OUTLINE_RED = (40, 40, 220)
    _LEGEND_MAX_ROWS = 24

    def _draw_match_legend(self, canvas, result, items) -> None:
        import cv2
        import numpy as np

        if not items:
            return
        font, scale, thick = cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1
        (_, th0), base = cv2.getTextSize("Ag", font, scale, thick)
        lh = th0 + base + 6
        pad = 8
        n_found = sum(1 for it in items if result.found(it))
        rows: list[tuple[str, tuple]] = [(f"match  {n_found}/{len(items)} found", (255, 255, 255))]
        shown = list(items)[: self._LEGEND_MAX_ROWS]
        for it in shown:
            found = result.found(it)
            rows.append((("+ " if found else "- ") + str(getattr(it, "name", it)),
                         self._OUTLINE_GREEN if found else self._OUTLINE_RED))
        if len(items) > len(shown):
            rows.append((f"... (+{len(items) - len(shown)} more)", (200, 200, 200)))
        H, W = canvas.shape[:2]
        text_w = max(cv2.getTextSize(t, font, scale, thick)[0][0] for t, _ in rows)
        box_w = min(text_w + pad * 2, W - 16)
        box_h = min(lh * len(rows) + pad * 2 - 6, H - 16)
        x0, y0 = 8, 8
        x1, y1 = x0 + box_w, y0 + box_h
        roi = canvas[y0:y1, x0:x1]
        if roi.size:
            dark = np.full_like(roi, 20)
            cv2.addWeighted(dark, 0.6, roi, 0.4, 0, roi)
        cv2.rectangle(canvas, (x0, y0), (x1, y1), (70, 70, 70), 1)
        ty = y0 + pad + th0
        for text, col in rows:
            if ty > y1:
                break
            cv2.putText(canvas, text, (x0 + pad, ty), font, scale, col, thick, cv2.LINE_AA)
            ty += lh

    def _render_match_overlay(self, frame, result, items):
        try:
            import cv2
            import numpy as np
        except Exception:  # noqa: BLE001
            return None
        if frame is None or not hasattr(frame, "shape") or not items:
            return None
        canvas = np.ascontiguousarray(frame).copy()
        h, w = canvas.shape[:2]
        dpr = 1.0
        with contextlib.suppress(Exception):
            dpr = self.dom.device_pixel_ratio()
        green = self._OUTLINE_GREEN
        for it in items:
            box = self._match_box_frame(it, result, dpr)
            if box is None:
                continue
            x0, y0, x1, y1 = (max(0, min(int(round(v)), lim - 1))
                              for v, lim in zip(box, (w, h, w, h)))
            cv2.rectangle(canvas, (x0, y0), (x1, y1), green, 2)
            point = result.get(it)
            if point is not None:
                cv2.circle(canvas, (int(point[0]), int(point[1])), 3, green, -1)
            self._draw_tag(canvas, str(getattr(it, "name", it)), x0, y0, green)
        try:
            self._draw_match_legend(canvas, result, items)
        except Exception as error:  # noqa: BLE001
            self.log.debug("match legend: %s", error)
        return canvas

    def _outline_match_screenshot(self, result, items, frame, files) -> None:
        if not (files and files.get("image") and self.LOG_MATCH_OUTLINES and items):
            return
        try:
            import cv2
            base = frame if frame is not None else self.capture_frame()
            overlay = self._render_match_overlay(base, result, items)
            if overlay is not None:
                cv2.imwrite(files["image"], overlay)
        except Exception as error:  # noqa: BLE001
            self.log.debug("match outline: %s", error)

    @staticmethod
    def _touch_descr(target) -> str:
        name = getattr(target, "name", None)
        if name is not None:
            return f"{name} ({type(target).__name__})"
        if isinstance(target, dict) and "cx" in target and "cy" in target:
            return f"rect(cx={target['cx']}, cy={target['cy']})"
        if isinstance(target, (list, tuple)) and len(target) == 2:
            return f"point{[target[0], target[1]]}"
        return repr(target)

    def _touch_log_end(self, target, point, space: str, started: float, *,
                       ok: bool, ref: str, note: str = "") -> None:
        elapsed = time.perf_counter() - started
        descr = self._touch_descr(target)
        tail = f"  ({note})" if note else ""
        if ok and point is not None:
            xy = [round(float(point[0]), 1), round(float(point[1]), 1)]
            self.log.info("Touched [%s] %s at %s %s  in %.3f seconds%s",
                          ref, descr, space, xy, elapsed, tail)
        else:
            self.log.info("touch [%s] %s -> no target resolved  in %.3f seconds%s",
                          ref, descr, elapsed, tail)

    def _scroll_log(self, action: str, y_before: float, y_after: float, *,
                    viewport_h: float | None = None, caller: str | None = None) -> None:
        ref = caller or self._caller_ref()
        vp = f", viewport {round(viewport_h)}px" if viewport_h else ""
        self.log.info("Scrolled [%s] %s  scrollY %d -> %d  (%+d px%s)", ref, action,
                      round(y_before), round(y_after), round(y_after - y_before), vp)

    # -- the matchers ----------------------------------------------------------

    def match(self, *targets, threshold: float | None = None,
              require_visible: bool | None = None, log_matches: bool | None = None,
              log_label: str | None = None, caller_ref: str | None = None) -> Matches:
        """Probe a mix of ``Template``, ``Element`` and ``TextElement`` objects
        and return ONE result::

            m = b.match(CART_TMPL, SIGN_IN_ELE, GREETING_TXT)
            if m.has(SIGN_IN_ELE).without(GREETING_TXT):
                b.touch(m[SIGN_IN_ELE])

        Templates -> one screenshot + OpenCV; elements -> one DOM round trip.
        ``m[X]`` is always a frame ``[x, y]`` (or ``None``); ``m.raw(E)`` is an
        element's CSS rect. Accepts positional args or one list. Bare strings
        raise ``TypeError`` (ambiguous: selector or template file? -- use
        :meth:`find_element` / :meth:`find_template`). Duplicate names raise
        ``ValueError``. ``threshold`` overrides every template's own.

        Logging (``log_matches=True`` / ``with b.log_matches():`` /
        :attr:`LOG_MATCHES`): caller ``[file:line]``, targets, a screenshot + DOM
        dump (outlined with what was found), the hits and elapsed time."""
        items = (list(targets[0]) if len(targets) == 1
                 and isinstance(targets[0], (list, tuple)) else list(targets))
        tmpls, elems = [], []
        for it in items:
            if isinstance(it, Template):
                tmpls.append(it)
            elif isinstance(it, Element):
                elems.append(it)
            else:
                raise TypeError(
                    "match() takes Template / Element / TextElement objects only -- "
                    f"got {it!r}. Use find_element() / find_template() for raw strings.")
        keys = [getattr(it, "name", it) for it in items]
        dupes = sorted({k for k in keys if keys.count(k) > 1})
        if dupes:
            raise ValueError(f"match(): two targets share a name: {dupes}")

        log_files: dict = {}
        started = None
        if items and self._match_logging_on(log_matches):
            started, log_files = self._match_log_start(
                items, action="match", label=log_label, caller=caller_ref)

        frame = None
        tmpl_matches = None
        if tmpls:
            frame = self.capture_frame()
            tmpl_matches = match_templates(tmpls, frame, threshold=threshold)
        elem_matches = self._probe_elements(elems, require_visible) if elems else None

        if elem_matches is None:
            result = tmpl_matches if tmpl_matches is not None else Matches()
        elif tmpl_matches is None:
            result = elem_matches
        else:
            result = Matches()
            for src in (tmpl_matches, elem_matches):
                for key in src.asDict():
                    result.set(key, src.get(key), raw=src.raw(key))

        if started is not None:
            self._match_log_end(result, started, action="match", label=log_label,
                                frame=frame, items=items, files=log_files)
        return result

    def find(self, target, *, threshold: float | None = None, timeout: float = 0.0,
             poll: float = 0.4):
        """Frame ``[x, y]`` of one ``Template`` / ``Element`` / ``TextElement``,
        or ``None``. ``timeout > 0`` re-probes until it appears."""
        deadline = time.monotonic() + timeout
        while True:
            point = self.match(target, threshold=threshold).get(target)
            if point is not None or time.monotonic() >= deadline:
                return point
            time.sleep(poll)

    def sees(self, target, *, threshold: float | None = None) -> bool:
        """``True`` if ``target`` is on screen now."""
        return self.find(target, threshold=threshold) is not None

    def wait_for(self, targets, *, timeout: float = 10.0, poll: float = 0.4,
                 threshold: float | None = None, required: bool = False,
                 log_label: str | None = None, caller_ref: str | None = None) -> Matches:
        """Block until ANY of ``targets`` (Template / Element / TextElement, one
        or a list) is on screen; return the :class:`Matches` (test with
        ``m.has(X)``). On timeout returns the all-miss result, or raises
        :class:`WaitTimeout` with ``required=True``. Logs once (start + end),
        not per poll."""
        items = [targets] if isinstance(targets, (Template, Element)) else list(targets)
        started, log_files = None, {}
        if items and self._match_logging_on(None):
            started, log_files = self._match_log_start(
                items, action="wait_for", label=log_label, caller=caller_ref)
        deadline = time.monotonic() + timeout
        polls = 0
        result: Matches = Matches()
        while items:
            polls += 1
            try:
                result = self.match(*items, threshold=threshold, log_matches=False)
            except self._NAV_ERRORS:
                result = Matches()           # mid-navigation; poll again
            if result.foundNames() or time.monotonic() >= deadline:
                break
            time.sleep(poll)
        if started is not None:
            self._match_log_end(result, started, action="wait_for", label=log_label,
                                polls=polls, items=items, files=log_files)
        if not result.foundNames() and required:
            names = ", ".join(str(getattr(t, "name", t)) for t in items)
            raise WaitTimeout(f"none of [{names}] appeared within {timeout}s")
        return result

    def wait_until_gone(self, targets, *, timeout: float = 10.0, poll: float = 0.25) -> bool:
        """Block until NONE of ``targets`` (Element / TextElement / selector /
        Template) is present -- e.g. a spinner or an overlay. Returns whether
        they all went away in time."""
        items = [targets] if isinstance(targets, (Template, Element, str)) else list(targets)
        dom_only = all(isinstance(t, (Element, str)) for t in items)
        specs = coerce_all(items) if dom_only else None
        deadline = time.monotonic() + timeout
        while True:
            try:
                if dom_only:
                    gone = self.dom.first_present(specs) is None
                else:
                    gone = not self.match(*items, log_matches=False).foundNames()
            except self._NAV_ERRORS:
                gone = False
            if gone:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)

    def find_element(self, target, *, require_visible: bool | None = None) -> dict | None:
        """CSS-px rect ``{x,y,w,h,cx,cy,visible}`` of one Element / TextElement /
        selector, or ``None`` (absent, or hidden unless ``require_visible=False``)."""
        key, sel_or_expr, is_js, rv = coerce(target, require_visible=require_visible)
        return self.dom.present_map([(key, sel_or_expr, is_js, rv)]).get(key)

    def match_elements(self, *targets, require_visible: bool | None = None) -> ElementMatches:
        """One DOM round trip over Elements / selectors -> ``ElementMatches``
        (``m[E]`` frame point, ``m.rect(E)`` CSS rect, ``m.visible(E)``)."""
        items = (list(targets[0]) if len(targets) == 1
                 and isinstance(targets[0], (list, tuple)) else list(targets))
        return self._probe_elements(items, require_visible)

    def wait_for_element(self, targets, *, timeout: float = 15.0, poll: float = 0.15,
                         require_visible: bool | None = None, required: bool = False):
        """Block until the FIRST of ``targets`` (Element / TextElement / selector,
        one or a list) is present; return that target (the object you passed).
        On timeout ``None`` -- or :class:`WaitTimeout` with ``required=True``.
        One ``Runtime.evaluate`` per poll for the whole list."""
        originals = [targets] if isinstance(targets, (Element, str)) else list(targets)
        specs = coerce_all(originals, require_visible=require_visible)
        by_key = {spec[0]: original for spec, original in zip(specs, originals)}
        deadline = time.monotonic() + timeout
        while True:
            try:
                key = self.dom.first_present(specs)
            except self._NAV_ERRORS:
                key = None
            if key is not None:
                return by_key[key]
            if time.monotonic() >= deadline:
                if required:
                    names = ", ".join(str(getattr(o, "name", o)) for o in originals)
                    raise WaitTimeout(f"none of [{names}] appeared within {timeout}s")
                return None
            time.sleep(poll)

    def exists(self, target) -> bool:
        """Is the element in the DOM at all (visible or not)?"""
        return self.find_element(target, require_visible=False) is not None

    def has_text(self, text: "str | TextElement", *, within: str | None = None,
                 ignore_case: bool = False, visible_only: bool = True) -> bool:
        """``True`` when ``text`` appears in the page's rendered text (or inside
        ``within``). Whitespace-collapsed; ``visible_only`` reads ``innerText``.
        ``text`` may be a ``TextElement`` (its settings are used)."""
        if isinstance(text, TextElement):
            within = text.within if within is None else within
            ignore_case, visible_only = text.ignore_case, text.visible_only
            text = text.text
        return self.dom.has_text(text, within=within, ignore_case=ignore_case,
                                 visible_only=visible_only)

    def wait_for_text(self, text: "str | TextElement", *, timeout: float = 10.0,
                      poll: float = 0.25, within: str | None = None,
                      ignore_case: bool = False) -> bool:
        """Block until :meth:`has_text` is true (or ``timeout``)."""
        deadline = time.monotonic() + timeout
        while True:
            with contextlib.suppress(*self._NAV_ERRORS):
                if self.has_text(text, within=within, ignore_case=ignore_case):
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)

    def click_element(self, selector, *, wait: bool = True, timeout: float = 10.0,
                      require_visible: bool = True, **click_kwargs) -> bool:
        """Wait for ``selector`` (or Element) and click its centre. False if it
        never resolves. (Prefer :meth:`touch`, which also scrolls it into view.)"""
        if wait and self.wait_for_element(selector, timeout=timeout,
                                          require_visible=require_visible) is None:
            return False
        rect = self.find_element(selector, require_visible=require_visible)
        if not rect:
            return False
        self.click_viewport(rect["cx"], rect["cy"], **click_kwargs)
        return True

    def click_dom(self, element_expr: str, *, require_visible: bool = True,
                  **click_kwargs) -> bool:
        """Click the element an arbitrary JS expression yields -- for when the
        thing you can select isn't the thing to click::

            b.click_dom("document.querySelector('i.cart-icon').closest('a,button')")
        """
        rect = self.dom.query_geometry_js(element_expr)
        if not rect or (require_visible and not rect.get("visible")):
            return False
        self.click_viewport(rect["cx"], rect["cy"], **click_kwargs)
        return True

    # ── reading the page ─────────────────────────────────────────────────────

    def text(self, target=None, *, max_chars: int | None = None) -> str | None:
        """Rendered text: the whole page (no ``target``) or one element's
        ``innerText`` (``None`` if it's missing)."""
        if target is None:
            return self.dom.inner_text(max_chars=max_chars)
        value = self.dom.text_of_js(element_js(target))
        return value[:max_chars] if (value and max_chars) else value

    def texts(self, selector: str, *, limit: int = 500) -> list[str]:
        """``innerText`` of every element matching ``selector``, in order."""
        return self.dom.texts(selector, limit=limit)

    def attr(self, target, name: str) -> Any:
        """An attribute -- or live property (``value``, ``checked``, ``href``) --
        of an element; ``None`` if missing."""
        return self.dom.attr_of_js(element_js(target), name)

    def value(self, target) -> Any:
        return self.attr(target, "value")

    def count(self, selector: str) -> int:
        return self.dom.count(selector)

    def html(self, *, stripped: bool = True) -> str:
        """Rendered DOM (script/style bodies emptied when ``stripped``)."""
        return self.dom.stripped_html() if stripped else self.dom.outer_html()

    def links(self, *, within: str | None = None, limit: int = 300) -> list[dict]:
        """``[{text, href}]`` for the visible links (absolute hrefs)."""
        root = f"document.querySelector({json.dumps(within)})" if within else "document"
        return self.dom.call(
            f"var root={root};if(!root)return [];var out=[];"
            "root.querySelectorAll('a[href]').forEach(function(a){"
            f"if(out.length>={int(limit)})return;var r=a.getBoundingClientRect();"
            "if(r.width<=0||r.height<=0)return;"
            "out.push({text:(a.innerText||a.getAttribute('aria-label')||'').replace(/\\s+/g,' ').trim(),"
            " href:a.href});});return out;") or []

    def table(self, selector: str = "table", *, limit: int = 2000) -> list[list[str]]:
        """A ``<table>`` (first match of ``selector``) as rows of cell texts,
        header row included."""
        return self.dom.call(
            f"var t=document.querySelector({json.dumps(selector)});if(!t)return [];"
            "var rows=[];var trs=t.querySelectorAll('tr');"
            f"for(var i=0;i<trs.length&&rows.length<{int(limit)};i++){{"
            "var cells=trs[i].querySelectorAll('th,td');var row=[];"
            "for(var j=0;j<cells.length;j++){row.push((cells[j].innerText||'')"
            ".replace(/\\s+/g,' ').trim());}rows.push(row);}return rows;") or []

    _EXTRACT_JS = r"""
var ROWS=__ROWS__, FIELDS=__FIELDS__, LIMIT=__LIMIT__, VIS=__VIS__;
function clean(t){ return String(t==null?'':t).replace(/\s+/g,' ').trim(); }
function vis(el){ var r=el.getBoundingClientRect(); return r.width>0 && r.height>0; }
function prop(el, name){
  if (name in el && typeof el[name] !== 'function' && typeof el[name] !== 'object') return el[name];
  var v = el.getAttribute(name); return v;
}
function one(row, spec){
  var many = spec.slice(-1) === '*'; if (many) spec = spec.slice(0, -1);
  var at = spec.lastIndexOf('@'), sel = at >= 0 ? spec.slice(0, at).trim() : spec.trim();
  var attr = at >= 0 ? spec.slice(at + 1).trim() : null;
  var nodes = (sel === '' || sel === '.') ? [row] : Array.prototype.slice.call(row.querySelectorAll(sel));
  var vals = nodes.map(function(n){ return attr ? prop(n, attr) : clean(n.innerText || n.textContent); });
  return many ? vals : (vals.length ? vals[0] : null);
}
var out = [];
var rows = document.querySelectorAll(ROWS);
for (var i = 0; i < rows.length && out.length < LIMIT; i++){
  if (VIS && !vis(rows[i])) continue;
  var rec = {};
  for (var k in FIELDS){ try { rec[k] = one(rows[i], FIELDS[k]); } catch(e) { rec[k] = null; } }
  out.push(rec);
}
return out;
"""

    def extract(self, rows: str, fields: dict[str, str] | None = None, *, limit: int = 500,
                visible_only: bool = False) -> list:
        """Scrape repeated items in ONE round trip: for every element matching
        ``rows``, a dict built from ``fields`` (name -> sub-selector spec)::

            b.extract("div.quote", {
                "text": "span.text",          # innerText of the first match
                "author": "small.author",
                "tags": "a.tag*",             # '*' -> list of every match
                "about": "a@href",            # '@attr' -> attribute / property
                "id": "@data-id",             # on the row element itself
            })

        Without ``fields`` returns each row's text. Text is whitespace-
        collapsed; missing sub-elements give ``None`` (or ``[]`` with ``*``)."""
        if not fields:
            return [r["text"] for r in self.extract(rows, {"text": "."}, limit=limit,
                                                     visible_only=visible_only)]
        body = (self._EXTRACT_JS.replace("__ROWS__", json.dumps(rows))
                .replace("__FIELDS__", json.dumps(fields))
                .replace("__LIMIT__", str(int(limit)))
                .replace("__VIS__", "true" if visible_only else "false"))
        return self.dom.call(body) or []

    def read_page(self, *, max_items: int = 150, max_text: int = 4000,
                  include_hidden: bool = False) -> dict:
        """Structured outline in ONE evaluate: url / title / viewport / headings
        / every visible interactive element with a suggested selector / forms /
        a text excerpt. See :mod:`browser_engine.page_reader`."""
        return self.dom.evaluate(read_page_js(max_items=max_items, max_text=max_text,
                                              include_hidden=include_hidden)) or {}

    def outline(self, *, max_items: int = 150, max_text: int = 1500,
                include_hidden: bool = False) -> str:
        """:meth:`read_page` rendered as human-readable text."""
        page = self.read_page(max_items=max_items, max_text=max_text,
                              include_hidden=include_hidden)
        return format_outline(page, max_text=max_text)

    def dialog_text(self, selectors: tuple[str, ...] | None = None) -> list[str]:
        """Visible text of on-page alert / error containers (deduped)."""
        return self.dom.dialog_text(selectors)

    def evaluate(self, expression: str, *, await_promise: bool = False) -> Any:
        """Evaluate a JS expression in the page, returned by value."""
        return self.dom.evaluate(expression, await_promise=await_promise)

    def run_js(self, body: str, *, await_promise: bool = False) -> Any:
        """Evaluate a JS function body (may ``return``) in the page."""
        return self.dom.call(body, await_promise=await_promise)

    def screenshot(self, path: str | os.PathLike | None = None, *, full_page: bool = False,
                   fmt: str | None = None, quality: int = 80):
        """Viewport (or ``full_page``) screenshot. With ``path`` writes the file
        (format from the suffix: .jpg/.jpeg -> JPEG, else PNG) and returns the
        path; without, returns the PNG bytes."""
        if fmt is None:
            fmt = "jpeg" if path and str(path).lower().endswith((".jpg", ".jpeg")) else "png"
        data = self.dom.screenshot(fmt=fmt, quality=quality, full_page=full_page)
        if path is None:
            return data
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return str(out)

    def locate(self, target, *, js: bool = False, outline: bool = False,
               screenshot: str | None = None) -> dict | None:
        """Where an element is, in every coordinate space -- without clicking.

        ``target``: Element / selector (or a JS element expression with
        ``js=True``). ``outline`` draws a red outline in the live page (debug
        only -- it mutates the page). ``screenshot`` saves a frame with a
        crosshair on the click point. Returns ``{selector, visible, dpr, css,
        frame[, screen]}`` -- ``screen`` only with the calibrated ``os`` input."""
        expr = target if js else element_js(target)
        rect = self.dom.query_geometry_js(expr)
        if not rect:
            return None
        dpr = self.dom.device_pixel_ratio()
        info = {"selector": getattr(target, "name", target), "visible": rect.get("visible"),
                "dpr": dpr, "css": rect,
                "frame": (round(rect["cx"] * dpr), round(rect["cy"] * dpr))}
        to_screen = getattr(self._input, "to_screen", None)
        if to_screen is not None:
            with contextlib.suppress(Exception):
                sx, sy = to_screen(rect["cx"], rect["cy"])
                info["screen"] = (round(sx), round(sy))
        if outline:
            self.dom.evaluate(
                f"(function(){{var e=({expr});if(e){{e.style.outline='3px solid red';"
                "e.style.outlineOffset='2px';}})()")
        if screenshot:
            import cv2
            frame = self.capture_frame()
            x, y = info["frame"]
            cv2.drawMarker(frame, (x, y), (0, 0, 255), cv2.MARKER_CROSS, 40, 3)
            cv2.rectangle(frame, (int(rect["x"] * dpr), int(rect["y"] * dpr)),
                          (int((rect["x"] + rect["w"]) * dpr), int((rect["y"] + rect["h"]) * dpr)),
                          (0, 200, 255), 2)
            Path(screenshot).parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(screenshot), frame)
            info["screenshot"] = str(screenshot)
        return info

    def snapshot(self, out_dir, *, label: str | None = None, html: bool = True,
                 image: bool = True, stem: str | None = None) -> dict[str, str]:
        """Write a rendered-DOM ``.html`` and/or a viewport ``.jpg`` into
        ``out_dir`` as ``capture-<YYYYMMDD>-<HHMMSS>[-<label>][-a..]`` and return
        ``{"html": path, "image": path}`` for what was written. Best-effort."""
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        name = dump_stem(out, base=stem, label=label)
        written: dict[str, str] = {}
        if html:
            path = out / f"{name}.html"
            try:
                path.write_text(self.dom.stripped_html() or "", encoding="utf-8")
                written["html"] = str(path)
            except Exception as error:  # noqa: BLE001
                self.log.warning("snapshot HTML failed: %s", error)
        if image:
            path = out / f"{name}.jpg"
            try:
                path.write_bytes(self.dom.screenshot(fmt="jpeg", quality=80))
                written["image"] = str(path)
            except Exception as error:  # noqa: BLE001
                self.log.warning("snapshot image failed: %s", error)
        return written

    def debug_dump(self, label: str | None = None, *, out_dir=None) -> dict[str, str]:
        """Named ``.html`` + ``.jpg`` dump -- call it from a flow when a branch
        or timeout is hit. Goes to the owning session's folder when there is a
        session, else ``out_dir`` / ``self.debug_dir`` /
        ``<logs>/debug_dumps``."""
        if self.session is not None and out_dir is None:
            return self.session.debug_dump(label=label)
        target = Path(out_dir) if out_dir is not None else (
            Path(self.debug_dir) if self.debug_dir is not None else log_root() / "debug_dumps")
        return self.snapshot(target, label=label)

    # ── camelCase aliases (the Windows engine's / the user's spellings) ──────

    currentUrlIs = current_url_is
    waitForUrl = wait_for_url
    clearOverrides = clear_overrides
    overrideHits = override_hits
    logMatches = log_matches
    logTouches = log_touches
    logScrolls = log_scrolls
    setLogging = set_logging
    findElement = find_element
    matchElements = match_elements
    waitForElement = wait_for_element
    hasText = has_text
    waitForText = wait_for_text
    readPage = read_page
    debug_dumps = debug_dump
