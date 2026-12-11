r"""``BrowserSession`` -- a long-running watcher over one Chrome window.

One session owns one :class:`~browser_engine.browser.Browser` and runs on a
single daemon thread that, every ``poll_interval`` seconds:

* logs URL / title / readyState changes,
* fires **URL listeners** (address bar starts matching a predicate),
* fires **DOM listeners** (an Element / TextElement / selector appears),
* fires **periodic tasks** that are due (each on its own clock, optionally
  wall-clock aligned -- "every hour on the hour"),
* runs an **idle refresh** rule after ``idle_refresh_after`` s with no action.

Every action runs under one lock, so actions on a session never overlap, and
there is only ever one caller on the DevTools socket. Two sessions (two
profiles / windows) run fully independently, a thread each.

An action is ``action(session, matched) -> None`` -- or a **task name** (see
:mod:`browser_engine.tasks`), which runs through ``run_task`` with history,
timing and failure dumps::

    from browser_engine import BrowserSession, align_hourly
    from flows.quotes import NEXT_ELE

    s = BrowserSession("default", url="https://quotes.toscrape.com/")
    s.add_periodic_task("scrape", 3600, "quotes.scrape", align_fn=align_hourly(5))
    s.add_dom_listener(NEXT_ELE, lambda sess, el: sess.logger.info("next link is up"))
    s.add_refresh_action(when_url_matches="https://quotes.toscrape.com/")
    s.run_forever()            # Ctrl+C to stop (the Chrome window stays open)
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable

from browser_engine.browser import Browser, norm_url as _norm_url
from browser_engine.debug import library_logger, log_root
from browser_engine.dom_reader import DomReader, DomReaderError
from browser_engine.elements import Element, coerce_all

# action(session, matched) -> None ; matched is the Element/str for a DOM
# listener, the URL for a URL listener, or None for refresh / periodic tasks.
Action = Callable[["BrowserSession", object], None]


def _as_action(action, params: dict | None = None) -> Action:
    """A callable action as-is; a task name -> run it through ``run_task``."""
    if callable(action):
        return action
    if isinstance(action, str):
        task_name = action

        def run_named(session: "BrowserSession", _matched=None) -> None:
            from browser_engine.tasks import run_task
            result = run_task(task_name, session.browser, params=params,
                              logger=session.logger)
            session.last_results[task_name] = result

        run_named.__name__ = f"task:{task_name}"
        return run_named
    raise TypeError(f"action must be a callable or a task name, got {action!r}")


class _DomListener:
    def __init__(self, targets, action: Action, *, name: str, cooldown: float,
                 use_mutation_observer: bool):
        originals = [targets] if isinstance(targets, (Element, str)) else list(targets)
        self.specs = coerce_all(originals)
        self._by_key = {spec[0]: original for spec, original in zip(self.specs, originals)}
        self.action = action
        self.name = name
        self.cooldown = cooldown
        self.use_mutation_observer = use_mutation_observer
        self.present = False
        self._last_run = 0.0
        self._mo_url: str | None = None

    def element_for(self, key: str):
        return self._by_key.get(key, key)

    def on_cooldown(self, now: float) -> bool:
        return self.cooldown > 0 and (now - self._last_run) < self.cooldown


class _UrlListener:
    """Edge-triggered: fires when ``predicate(url)`` goes False -> True."""

    def __init__(self, predicate, action: Action, *, name: str, cooldown: float):
        self.predicate = predicate
        self.action = action
        self.name = name
        self.cooldown = cooldown
        self.present = False
        self._last_run = 0.0

    def match(self, url: str) -> bool:
        try:
            return bool(self.predicate(url or ""))
        except Exception:  # noqa: BLE001
            return False

    def on_cooldown(self, now: float) -> bool:
        return self.cooldown > 0 and (now - self._last_run) < self.cooldown


class _RefreshRule:
    def __init__(self, action: Action, when_url_matches, name: str):
        self.action = action
        self.name = name
        self._match = when_url_matches
        self._last_run = 0.0

    def matches(self, url: str) -> bool:
        rule = self._match
        if rule is None:
            return True
        if callable(rule):
            try:
                return bool(rule(url))
            except Exception:  # noqa: BLE001
                return False
        candidates = [rule] if isinstance(rule, str) else list(rule)
        return _norm_url(url) in {_norm_url(c) for c in candidates}


class PeriodicTask:
    """A named action firing every ``interval`` s on its OWN clock (independent
    of the idle refresh and of other tasks), under the session's action lock.

    ``align_fn`` (``() -> time.monotonic() deadline``, see
    ``tasks.align_hourly`` / ``align_daily`` / ``align_every``) makes it
    wall-clock aligned: every reschedule asks it for the next fire instead of
    drifting by ``interval``. ``initial_delay`` overrides only the FIRST fire.
    ``when_url_matches`` (str / list / callable) skips a due run unless the tab
    is on that page. ``run_now`` / ``add_time`` / ``reset`` / ``seconds_until``
    are the knobs a UI would drive.
    """

    def __init__(self, action: Action, when_url_matches, name: str, interval: float, *,
                 initial_delay: float | None = None,
                 align_fn: Callable[[], float] | None = None):
        self.action = action
        self.name = name
        self.interval = float(interval)
        self.enabled = True
        self.runs = 0
        self._last_run = 0.0
        self._match = when_url_matches
        self.align_fn = align_fn
        if initial_delay is not None:
            self.next_fire = time.monotonic() + max(0.0, initial_delay)
        elif align_fn is not None:
            self.next_fire = float(align_fn())
        else:
            self.next_fire = time.monotonic()

    def matches(self, url: str) -> bool:
        return _RefreshRule.matches(self, url)  # type: ignore[arg-type]

    def due(self, now: float) -> bool:
        return self.enabled and now >= self.next_fire

    def schedule_next(self, *, now: float | None = None) -> None:
        if self.align_fn is not None:
            try:
                self.next_fire = float(self.align_fn())
                return
            except Exception:  # noqa: BLE001 - fall back to interval scheduling
                pass
        self.next_fire = (now or time.monotonic()) + self.interval

    def run_now(self) -> None:
        """Fire on the session's next poll tick."""
        self.next_fire = time.monotonic()

    def add_time(self, seconds: float) -> None:
        """Push the next fire ``seconds`` later."""
        self.next_fire = max(self.next_fire, time.monotonic()) + float(seconds)

    def reset(self) -> None:
        """Restart the countdown from a full ``interval``."""
        self.next_fire = time.monotonic() + self.interval

    def seconds_until(self) -> float:
        return max(0.0, self.next_fire - time.monotonic())

    def __repr__(self) -> str:
        return (f"<PeriodicTask {self.name} every {self.interval:.0f}s, next in "
                f"{self.seconds_until():.0f}s, runs={self.runs}>")


class BrowserSession:
    """See the module docstring. Exactly one browser source:

    * ``browser=``           -- an already-open :class:`Browser` (any origin);
    * ``profile=``           -- a profile name / dict for ``open_browser``;
    * ``port=`` + ``user_data_dir=`` -- an ad-hoc profile;
    * none of these          -- the profile called ``name``.
    """

    def __init__(self, name: str, *, profile: str | dict | None = None,
                 browser: Browser | None = None, port: int | None = None,
                 user_data_dir: str | None = None, url: str | None = None,
                 bounds: tuple[int, int, int, int] | None = None,
                 headless: bool | None = None,
                 poll_interval: float = 5.0,
                 idle_refresh_after: float = 80 * 60,
                 input_method: str | None = None,
                 log_page_changes: bool = True,
                 debug_logging: bool = False,
                 debug_interval: float = 5.0,
                 debug_dir: str | Path | None = None,
                 logger: logging.Logger | None = None):
        if (port is None) != (user_data_dir is None):
            raise ValueError("BrowserSession: pass port= and user_data_dir= together")
        self.name = name
        self.profile = profile
        self.port = port
        self.user_data_dir = user_data_dir
        self.url = url
        self.bounds = bounds
        self.headless = headless
        self.poll_interval = poll_interval
        self.idle_refresh_after = idle_refresh_after
        self.input_method = input_method
        self.log_page_changes = log_page_changes
        self.debug_logging = debug_logging
        self.debug_interval = debug_interval
        self.debug_dir = Path(debug_dir) if debug_dir else log_root() / "sessions" / name
        self.logger = logger or library_logger(f"browser_engine.session.{name}")

        self.browser: Browser | None = browser
        self.actions_taken = 0
        self.last_results: dict[str, dict] = {}
        self._page_state: tuple | None = None
        self._last_debug_dump = 0.0
        self._dom_listeners: list[_DomListener] = []
        self._url_listeners: list[_UrlListener] = []
        self._refresh_rules: list[_RefreshRule] = []
        self._periodic_tasks: list[PeriodicTask] = []
        self._action_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_action = 0.0

    # -- registration -------------------------------------------------------

    def add_dom_listener(self, targets, action, *, name: str | None = None,
                         cooldown: float = 0.0, use_mutation_observer: bool = False,
                         params: dict | None = None) -> "BrowserSession":
        """Run ``action(self, matched_target)`` (or a task name) whenever the
        first of ``targets`` (Element / TextElement / selector / list) is
        present. ``cooldown`` s suppress re-fires after it runs. Every
        appear/clear edge is logged even during a cooldown. One coalesced
        ``Runtime.evaluate`` per poll; ``use_mutation_observer=True`` keeps the
        answer fresh in-page instead (still no CDP domain enabled)."""
        self._dom_listeners.append(_DomListener(
            targets, _as_action(action, params),
            name=name or f"listener{len(self._dom_listeners) + 1}",
            cooldown=cooldown, use_mutation_observer=use_mutation_observer))
        return self

    def add_url_listener(self, predicate, action, *, name: str | None = None,
                         cooldown: float = 0.0, params: dict | None = None) -> "BrowserSession":
        """Run ``action(self, url)`` the tick the URL first satisfies
        ``predicate(url)`` (edge-triggered). Costs no extra CDP call."""
        self._url_listeners.append(_UrlListener(
            predicate, _as_action(action, params),
            name=name or f"url_listener{len(self._url_listeners) + 1}", cooldown=cooldown))
        return self

    def add_refresh_action(self, action=None, *, when_url_matches=None,
                           name: str = "refresh", params: dict | None = None) -> "BrowserSession":
        """After ``idle_refresh_after`` s with zero actions, and when the URL
        matches (``None`` = always; str / list under ``norm_url``; or a
        predicate), run ``action`` -- default ``browser.reload()``. Any action
        resets the idle clock."""
        if action is None:
            def action(session, _matched=None):
                session.browser.reload()
        self._refresh_rules.append(_RefreshRule(_as_action(action, params),
                                                when_url_matches, name))
        return self

    def add_periodic_task(self, name: str, interval: float, action=None, *,
                          initial_delay: float | None = None,
                          align_fn: Callable[[], float] | None = None,
                          when_url_matches=None, params: dict | None = None) -> PeriodicTask:
        """Run ``action`` (a callable or a task name -- default: the task called
        ``name``) every ``interval`` s on its own clock. Returns the
        :class:`PeriodicTask` (``run_now()`` / ``add_time()`` / ...)."""
        task = PeriodicTask(_as_action(action if action is not None else name, params),
                            when_url_matches, name, interval,
                            initial_delay=initial_delay, align_fn=align_fn)
        self._periodic_tasks.append(task)
        return task

    def periodic_task(self, name: str) -> PeriodicTask | None:
        return next((t for t in self._periodic_tasks if t.name == name), None)

    @property
    def periodic_tasks(self) -> list[PeriodicTask]:
        return list(self._periodic_tasks)

    # -- lifecycle --------------------------------------------------------

    @property
    def dom(self) -> DomReader:
        return self.browser.dom

    def _open_browser(self) -> Browser:
        from browser_engine.launcher import open_browser
        if self.port is not None:
            spec = {"name": self.name, "port": self.port, "user_data_dir": self.user_data_dir,
                    "url": None, "bounds": self.bounds, "headless": bool(self.headless),
                    "input_method": self.input_method or "cdp", "extra_args": []}
            return open_browser(spec, url=self.url, logger=self.logger)
        return open_browser(self.profile or self.name, url=self.url, headless=self.headless,
                            bounds=self.bounds, input_method=self.input_method,
                            logger=self.logger)

    def start(self) -> "BrowserSession":
        """Open (or adopt) the browser and start the watcher thread."""
        if self._thread is not None:
            raise RuntimeError(f"session {self.name} already started")
        if self.browser is None:
            self.logger.info("opening %s", self.name)
            self.browser = self._open_browser()
        elif self.url:
            self.browser.goto(self.url)
        self.browser.session = self
        if self.debug_logging:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            self.logger.info("debug_logging ON -> screenshot + DOM every %.0fs into %s",
                             self.debug_interval, self.debug_dir)
        self._last_action = time.monotonic()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=f"session-{self.name}",
                                        daemon=True)
        self._thread.start()
        return self

    def prime_initial_refresh(self, delay: float = 10.0) -> "BrowserSession":
        """Make the first idle refresh fire ~``delay`` s from now."""
        self._last_action = time.monotonic() - max(0.0, self.idle_refresh_after - delay)
        return self

    def run_exclusive(self, action, *, name: str = "external",
                      params: dict | None = None) -> "BrowserSession":
        """Run ``action(self, None)`` (or a task name) NOW on the calling thread,
        holding the session's action lock -- so a one-off flow fired from
        elsewhere never overlaps the watcher's own actions."""
        self._run_action(_RefreshRule(_as_action(action, params), None, name), None)
        return self

    def run_task(self, task_name: str, **params) -> dict:
        """Run a registered task now (under the action lock) and return its
        result dict."""
        self.run_exclusive(task_name, name=f"task:{task_name}", params=params)
        return self.last_results.get(task_name, {"ok": False, "reason": "not_run"})

    def stop(self, *, timeout: float = 10.0, close_browser: bool = False) -> None:
        """Stop the watcher. The Chrome window stays open unless
        ``close_browser=True``."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        if self.browser is not None:
            self.browser.session = None
            if close_browser:
                self.browser.quit()
            else:
                self.browser.close()
        self.logger.info("stopped (%d actions taken)", self.actions_taken)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def run_forever(self, *, close_browser: bool = False) -> None:
        """``start()`` (if needed) and block until Ctrl+C / :meth:`stop`."""
        if self._thread is None:
            self.start()
        try:
            while self.running and not self._stop.is_set():
                time.sleep(0.5)
        except KeyboardInterrupt:
            self.logger.info("Ctrl+C -- stopping")
        finally:
            self.stop(close_browser=close_browser)

    # -- run loop --------------------------------------------------------

    def _loop(self) -> None:
        self.logger.info("watching: %d dom listener(s), %d url listener(s), %d periodic "
                         "task(s), %d refresh rule(s), poll %.1fs",
                         len(self._dom_listeners), len(self._url_listeners),
                         len(self._periodic_tasks), len(self._refresh_rules),
                         self.poll_interval)
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                self.logger.exception("tick failed")
            self._stop.wait(self.poll_interval)

    def _tick(self) -> None:
        now = time.monotonic()
        state = self._poll_page_state()
        if state is None:
            # Socket dead (tab closed / Chrome restarted)? Try to re-attach.
            try:
                self.browser.attach_dom()
                state = self._poll_page_state()
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("page unreadable (%s) -- will retry", exc)
        if state is not None and self.log_page_changes:
            self._log_page_change(state)

        if self._url_listeners:
            url = (state or {}).get("url") or ""
            for ul in self._url_listeners:
                if self._stop.is_set():
                    return
                hit = ul.match(url)
                if hit != ul.present:
                    ul.present = hit
                    self.logger.info("url: %s %s (%s)", ul.name,
                                     "matched" if hit else "cleared", url)
                    if hit and not ul.on_cooldown(now):
                        self._run_action(ul, url)

        if self.debug_logging and now - self._last_debug_dump >= self.debug_interval:
            self._last_debug_dump = now
            self.debug_dump()

        for listener in self._dom_listeners:
            if self._stop.is_set():
                return
            try:
                key = self._detect(listener)
            except DomReaderError:
                self.logger.debug("listener %s probe failed", listener.name, exc_info=True)
                continue
            present = key is not None
            if present != listener.present:
                listener.present = present
                if present:
                    self.logger.info("dom: %s appeared (matched %s)", listener.name, key)
                else:
                    self.logger.info("dom: %s cleared", listener.name)
            if present and not listener.on_cooldown(now):
                self._run_action(listener, listener.element_for(key))

        for task in list(self._periodic_tasks):
            if self._stop.is_set():
                return
            if not task.due(time.monotonic()):
                continue
            url = (state or {}).get("url") or ""
            if task._match is not None and not task.matches(url):
                self.logger.info("periodic: %s due but the tab is on %s -- skipped this time",
                                 task.name, url or "<unknown>")
            else:
                self.logger.info("periodic: %s due (every %gs)", task.name, task.interval)
                self._run_action(task, None)
                task.runs += 1
            task.schedule_next()

        if time.monotonic() - self._last_action >= self.idle_refresh_after:
            self._maybe_refresh(state["url"] if state else None)

    def _detect(self, listener: _DomListener) -> str | None:
        if not listener.use_mutation_observer:
            return self.dom.first_present(listener.specs)
        return self._mo_detect(listener)

    def _poll_page_state(self) -> dict | None:
        try:
            return self.browser.page_state()
        except Exception:  # noqa: BLE001
            return None

    def _log_page_change(self, state: dict) -> None:
        key = (state.get("url"), state.get("title"), state.get("ready"))
        if key == self._page_state:
            return
        prev, self._page_state = self._page_state, key
        if prev is None:
            self.logger.info("page: %s (title=%r ready=%s)", key[0], key[1], key[2])
        elif key[0] != prev[0]:
            self.logger.info("dom: url changed  %s  ->  %s  (title=%r ready=%s)",
                             prev[0], key[0], key[1], key[2])
        else:
            self.logger.info("dom: page changed  title=%r ready=%s  (url unchanged)",
                             key[1], key[2])

    def debug_dump(self, label: str | None = None) -> dict[str, str]:
        """Screenshot + stripped DOM into ``debug_dir`` now; returns the paths.
        Call it from an action to freeze the moment a branch / timeout hit."""
        return self.browser.snapshot(self.debug_dir, label=label)

    debug_dumps = debug_dump

    def _maybe_refresh(self, url: str | None = None) -> None:
        if not self._refresh_rules:
            return
        if url is None:
            url = self._safe(self.browser.current_url)
        for rule in self._refresh_rules:
            if rule.matches(url or ""):
                self.logger.info("idle %.0fs on %s -> %s", self.idle_refresh_after,
                                 url or "<url unread>", rule.name)
                self._run_action(rule, None)
                return

    def _run_action(self, entry, matched) -> None:
        with self._action_lock:
            try:
                entry.action(self, matched)
                self.actions_taken += 1
            except Exception:  # noqa: BLE001
                self.logger.exception("action %s failed", entry.name)
            finally:
                now = time.monotonic()
                self._last_action = now
                entry._last_run = now

    # -- optional MutationObserver fast-path ------------------------------

    def _mo_detect(self, listener: _DomListener) -> str | None:
        url = self._safe(self.browser.current_url) or ""
        if listener._mo_url != url:
            self._mo_install(listener, url)
        probe = f"(window.__beHits && window.__beHits[{json.dumps(listener.name)}]) || null"
        hit = self.dom.evaluate(probe)
        if hit is None and listener._mo_url == url:
            self._mo_install(listener, url)      # same URL string, but a fresh document
            hit = self.dom.evaluate(probe)
        return hit

    def _mo_install(self, listener: _DomListener, url: str) -> None:
        name = json.dumps(listener.name)
        items = DomReader._probe_items_js(listener.specs)
        self.dom.evaluate(
            "(function(){var NAME=" + name + ";"
            "window.__beHits=window.__beHits||{};window.__beObs=window.__beObs||{};"
            + DomReader._VISIBLE_FN
            + "var items=" + items + ";"
            "function calc(){for(var i=0;i<items.length;i++){var el=null;"
            "try{el=items[i].get();}catch(e){el=null;}"
            "if(!el)continue;if(items[i].rv&&!_vis(el))continue;return items[i].k;}return null;}"
            "if(window.__beObs[NAME]){try{window.__beObs[NAME].disconnect();}catch(e){}}"
            "var mo=new MutationObserver(function(){window.__beHits[NAME]=calc();});"
            "try{mo.observe(document.documentElement,{childList:true,subtree:true,attributes:true});}catch(e){}"
            "window.__beObs[NAME]=mo;window.__beHits[NAME]=calc();})()")
        listener._mo_url = url
        self.logger.debug("installed MutationObserver for %s on %s", listener.name, url)

    @staticmethod
    def _safe(fn: Callable[[], object]):
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return None
