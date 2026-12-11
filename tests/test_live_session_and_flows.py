"""Live tests: BrowserSession and the offline sample flows (demo.*)."""
from __future__ import annotations

import pytest

from browser_engine import BrowserSession, discover_tasks, run_task
from browser_engine import selftest as tp
from browser_engine.selftest import until

pytestmark = pytest.mark.live


def test_session_listeners_and_periodic(page, server, tmp_path):
    fired = {"dom": 0, "periodic": 0, "url": 0}

    def bump(key):
        return lambda _session, _matched: fired.__setitem__(key, fired[key] + 1)

    s = BrowserSession("pytest", browser=page, poll_interval=0.2, log_page_changes=False,
                       debug_dir=tmp_path)
    s.add_dom_listener(tp.LATE_BANNER, bump("dom"), cooldown=60)
    periodic = s.add_periodic_task("tick", 0.4, bump("periodic"), initial_delay=0)
    s.add_url_listener(lambda url: "page2" in url, bump("url"))
    s.start()
    try:
        s.run_exclusive(lambda sess, _m: sess.browser.touch(tp.DELAY_BTN))
        until(lambda: fired["dom"] == 1, timeout=6, message="DOM listener never fired")
        until(lambda: fired["periodic"] >= 2, timeout=4, message="periodic task did not repeat")
        s.run_exclusive(lambda sess, _m: sess.browser.goto(server.url("page2.html")))
        until(lambda: fired["url"] == 1, timeout=4, message="URL listener never fired")
        # edge-triggered: staying on page 2 does not fire it again
        before = periodic.runs
        until(lambda: periodic.runs >= before + 2, timeout=4)
        assert fired["url"] == 1
    finally:
        s.stop()
    assert not s.running


def test_session_runs_tasks_by_name(page):
    discover_tasks()
    s = BrowserSession("pytest-tasks", browser=page, poll_interval=0.5, log_page_changes=False)
    result = s.run_task("demo.table")
    assert result["ok"], result
    assert s.last_results["demo.table"]["in_stock"] == ["Widget", "Doohickey"]


@pytest.mark.parametrize("name,params,check", [
    ("demo.form", {"name": "Ada", "size": "l", "agree": False},
     lambda r: r["result"].startswith("Submitted: name=Ada, size=l, agree=false")),
    ("demo.counter", {"clicks": 2}, lambda r: r["count"] == 2 and r["banner_seen"]),
    ("demo.table", {}, lambda r: len(r["items"]) == 3),
])
def test_demo_flows(browser, name, params, check):
    discover_tasks()
    result = run_task(name, browser, params=params, history=False, dump_on_failure=False)
    assert result["ok"], result
    assert check(result), result


def test_failed_flow_gets_a_debug_dump(page, tmp_path):
    def flow(b):
        if not b.exists("#does-not-exist"):
            return {"ok": False, "reason": "element_missing"}
        return {"ok": True}

    previous, page.debug_dir = page.debug_dir, tmp_path
    try:
        result = run_task(flow, page, history=False)
    finally:
        page.debug_dir = previous
    assert result["reason"] == "element_missing"
    assert set(result["debug_dump"]) >= {"html", "image"}
