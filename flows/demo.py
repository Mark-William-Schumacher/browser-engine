"""Sample flows against the bundled OFFLINE test page (browser_engine/assets/).

No internet needed: each task serves the page from 127.0.0.1 for the length of
the run. Handy for checking a new machine or trying the CLI::

    python -m browser_engine run demo.form --temp --headed -p "name=Ada" -p size=l
    python -m browser_engine run demo.counter --temp -p clicks=5
    python -m browser_engine run demo.table --temp
"""
from __future__ import annotations

from browser_engine import task
from browser_engine.selftest import (
    AGREE, COUNT, DELAY_BTN, INC_BTN, LATE_BANNER, NAME_INPUT, NOTES, P2_TITLE, RESULT,
    SIZE, SUBMIT_BTN, SUBMITTED_TXT, TO_PAGE2, AssetServer,
)


@task("demo.form", description="Fill and submit the offline test page's form, return the read-out")
def form(b, name: str = "Ada Lovelace", size: str = "m", agree: bool = True,
         notes: str = "typed by browser_engine") -> dict:
    with AssetServer() as srv:
        if not b.goto(srv.url("test_page.html"), ready=NAME_INPUT):
            return {"ok": False, "reason": "page_not_loaded"}
        if not b.fill(NAME_INPUT, name):
            return {"ok": False, "reason": "name_not_filled", "has": b.value(NAME_INPUT)}
        if not b.fill(NOTES, notes):
            return {"ok": False, "reason": "notes_not_filled"}
        if b.select_option(SIZE, value=size) != size:
            return {"ok": False, "reason": "bad_size", "choices": ["s", "m", "l"]}
        if not b.set_checked(AGREE, agree):
            return {"ok": False, "reason": "checkbox_failed"}
        b.touch(SUBMIT_BTN)
        if not b.wait_for_text(SUBMITTED_TXT, timeout=5):
            return {"ok": False, "reason": "no_result"}
        return {"ok": True, "result": b.text(RESULT)}


@task("demo.counter", description="Click the counter N times, then wait for the delayed banner")
def counter(b, clicks: int = 3) -> dict:
    with AssetServer() as srv:
        if not b.goto(srv.url("test_page.html"), ready=INC_BTN):
            return {"ok": False, "reason": "page_not_loaded"}
        start = int(b.text(COUNT) or 0)
        for _ in range(clicks):
            b.touch(INC_BTN)
        b.touch(DELAY_BTN)
        banner = b.wait_for(LATE_BANNER, timeout=5).has(LATE_BANNER)
        count = int(b.text(COUNT) or 0)
        ok = count == start + clicks and bool(banner)
        result = {"ok": ok, "count": count, "banner_seen": bool(banner),
                  "last_click": b.text("#last-click")}
        return result if ok else {**result, "reason": "count_or_banner_mismatch"}


@task("demo.table", description="Follow the link to page 2 and read its table")
def table(b) -> dict:
    with AssetServer() as srv:
        if not b.goto(srv.url("test_page.html"), ready=TO_PAGE2):
            return {"ok": False, "reason": "page_not_loaded"}
        with b.expect_navigation(ready=P2_TITLE) as nav:
            b.touch(TO_PAGE2)
        if not nav:
            return {"ok": False, "reason": "link_failed"}
        rows = b.table("#data")
        header, *body = rows or [[]]
        items = [dict(zip(header, row)) for row in body]
        in_stock = [it["Item"] for it in items if it.get("Stock", "0") != "0"]
        return {"ok": bool(items), "items": items, "in_stock": in_stock,
                "came_from": b.text("#came-from"),
                **({} if items else {"reason": "table_empty"})}
