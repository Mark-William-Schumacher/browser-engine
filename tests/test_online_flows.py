"""The sample flows against public sites. Skipped unless BE_ONLINE=1."""
from __future__ import annotations

import pytest

from browser_engine import discover_tasks, run_task

pytestmark = [pytest.mark.live, pytest.mark.online]


def _run(browser, task_name, **params):
    discover_tasks()
    return run_task(task_name, browser, params=params, history=False, dump_on_failure=False)


def test_quotes_scrape_two_pages(browser):
    r = _run(browser, "quotes.scrape", pages=2)
    assert r["ok"], r
    assert r["count"] == 20 and all(q["text"] and q["author"] for q in r["quotes"])


def test_quotes_author(browser):
    r = _run(browser, "quotes.author", name="Jane Austen")
    assert r["ok"], r
    assert r["name"] == "Jane Austen" and "1775" in r["born"]


def test_wikipedia_summary(browser):
    r = _run(browser, "wikipedia.summary", query="Ada Lovelace")
    assert r["ok"], r
    assert r["title"] == "Ada Lovelace" and "mathematician" in r["lead"][0]


def test_httpbin_form_dry_run(browser):
    r = _run(browser, "httpbin.pizza_form", size="large", toppings="bacon")
    assert r["ok"], r
    assert r["submitted"] is False and r["filled"]["topping"] == ["bacon"]
