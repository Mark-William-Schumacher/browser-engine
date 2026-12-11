"""Live tests: a real (temporary, headless) Chrome against the bundled test page."""
from __future__ import annotations

import logging

import pytest

from browser_engine import Element, TextElement, WaitTimeout
from browser_engine import selftest as tp
from browser_engine.selftest import capture_logs, until

pytestmark = pytest.mark.live


def test_navigation_and_reload(page, server):
    assert page.title() == "Browser Engine Test Page"
    assert page.current_url_is(server.url("test_page.html"))
    page.evaluate("window.__marker = 1")
    assert page.reload()
    assert page.evaluate("window.__marker === undefined"), "reload returned on the old document"
    assert page.goto(server.url("page2.html?from=pytest"), ready=tp.P2_TITLE)
    assert page.text("#came-from") == "from=pytest"
    assert page.back() and page.current_url_is(server.url("test_page.html"))
    assert page.forward() and "page2" in page.current_url()


def test_expect_navigation_reports_no_navigation(page):
    with page.expect_navigation(timeout=1.5) as nav:
        page.touch(tp.INC_BTN)                    # clicking it doesn't navigate
    assert not nav


def test_read_page_outline(page):
    data = page.read_page()
    selectors = {it["selector"] for it in data["interactive"]}
    assert {"button[data-testid=\"inc\"]", "#name", "#size", "#agree"} <= selectors
    assert data["headings"][0]["text"] == "Browser Engine Test Page"
    outline = page.outline()
    assert "#submit-btn" in outline and "Interactive elements" in outline


def test_match_and_queries(page):
    m = page.match(tp.INC_BTN, tp.HEADING_TXT, tp.NEVER_TXT)
    assert m.has(tp.INC_BTN).has(tp.HEADING_TXT).without(tp.NEVER_TXT)
    assert m.hasAny(tp.NEVER_TXT, tp.INC_BTN) and not m.hasAll(tp.INC_BTN, tp.NEVER_TXT)
    dpr = page.device_pixel_ratio()
    rect = m.raw(tp.INC_BTN)
    assert m[tp.INC_BTN] == pytest.approx([rect["cx"] * dpr, rect["cy"] * dpr], abs=1)
    with pytest.raises(TypeError):
        page.match("#inc-btn")                    # bare strings are ambiguous in match()


def test_text_element_within_searches_every_match(page):
    form_h2 = TextElement("T_FORM_H2_TXT", "form", within="h2", ignore_case=True, register=False)
    assert page.exists(form_h2)                   # "Form" is the 2nd <h2>, not the 1st
    assert page.has_text("Form", within="h2") and not page.has_text("Nope", within="h2")


def test_trusted_clicks(page):
    page.touch(tp.INC_BTN)
    page.touch(tp.INCREMENT_TXT)
    until(lambda: page.text(tp.COUNT) == "2")
    assert page.text(tp.LAST_CLICK) == "trusted=true"


def test_fill_select_check_submit(page):
    assert page.fill(tp.NAME_INPUT, "Grace")
    assert page.fill(tp.NAME_INPUT, "Grace Hopper")          # clears first
    assert page.fill(tp.NOTES, "one line")                    # textarea had 2 lines
    assert page.select_option(tp.SIZE, label="medium") == "m"  # case-insensitive label
    assert page.select_option(tp.SIZE, value="nope") is None
    assert page.set_checked(tp.AGREE, True) and page.attr(tp.AGREE, "checked") is True
    page.touch(tp.SUBMIT_BTN)
    assert page.wait_for_text("Submitted:", timeout=5)
    assert page.text(tp.RESULT) == "Submitted: name=Grace Hopper, size=m, agree=true, notes=one line"


def test_fill_when_the_page_swaps_the_field_on_focus(page):
    # Like Wikipedia's search box: focusing the field replaces it with a new node.
    page.run_js("""
        var old = document.getElementById('name');
        old.addEventListener('focus', function () {
            var fresh = old.cloneNode(); fresh.id = ''; fresh.className = 'swapped';
            old.replaceWith(fresh); fresh.focus();
        }, {once: true});""")
    assert page.fill(tp.NAME_INPUT, "Swapped Field")
    assert page.value("input.swapped") == "Swapped Field"


def test_set_value_for_special_inputs(page):
    page.run_js("var i=document.createElement('input');i.type='time';i.id='t';"
                "document.body.prepend(i);")
    assert page.set_value("#t", "18:30") == "18:30"


def test_keyboard(page):
    page.touch(tp.KEYS_INPUT)
    page.type_text("Hello", delay=0.01, jitter=0)
    page.press("ArrowLeft", times=2)
    page.press("Backspace")
    assert page.value(tp.KEYS_INPUT) == "Helo"
    page.hotkey("primary", "a")
    page.press("Backspace")
    assert page.value(tp.KEYS_INPUT) == ""
    page.insert_text("ünïcödé ✓")
    assert page.value(tp.KEYS_INPUT) == "ünïcödé ✓"
    assert "Shift+H" in page.evaluate("window.__keys")


def test_hover(page):
    assert page.hover(tp.HOVER_BOX)
    until(lambda: page.text(tp.HOVER_STATUS) == "Hovered!")


def test_waits(page):
    assert page.wait_for_element(tp.LATE_BANNER, timeout=0.3) is None
    with pytest.raises(WaitTimeout):
        page.wait_for(tp.LATE_BANNER, timeout=0.3, required=True)
    page.touch(tp.DELAY_BTN)
    first = page.wait_for_element([tp.LATE_BANNER, tp.SPINNER], timeout=3)
    assert first is tp.SPINNER                     # the spinner shows before the banner
    assert page.wait_for(tp.LATE_BANNER, timeout=5).has(tp.LATE_BANNER)
    assert page.wait_until_gone(tp.SPINNER, timeout=3)


def test_occlusion_warning(page):
    with capture_logs() as records:
        page.touch(tp.COVERED_BTN)
    until(lambda: page.text(tp.COVERED_STATUS) == "overlay got the click")
    warnings = [r for r in records if r.levelno >= logging.WARNING and "covered" in r.getMessage()]
    assert warnings, "touch() should warn when something covers the target"


def test_scrolling(page):
    assert not page.in_viewport(tp.BOTTOM_BTN)
    page.touch(tp.BOTTOM_BTN)                     # scrolls it into view first
    until(lambda: (page.text(tp.BOTTOM_STATUS) or "").startswith("clicked"))
    assert page.in_viewport(tp.BOTTOM_BTN)
    page.scroll_to_top()
    assert page.evaluate("scrollY") <= 15
    y = page.scroll_page(1)
    assert y > 300


def test_reading_helpers(page, server):
    assert page.goto(server.url("page2.html"), ready=tp.P2_TITLE)
    assert page.table("#data")[1] == ["Widget", "$4.99", "12"]
    rows = page.extract("#data tr:has(td)",
                        {"item": "td:nth-child(1)", "price": "td:nth-child(2)",
                         "cells": "td*", "missing": ".nope"})
    assert rows[0] == {"item": "Widget", "price": "$4.99", "cells": ["Widget", "$4.99", "12"],
                       "missing": None}
    assert page.extract("#data td:first-child") == ["Widget", "Gadget", "Doohickey"]
    assert page.texts("#data td:first-child") == ["Widget", "Gadget", "Doohickey"]
    assert page.count("#data tr") == 4
    assert page.links()[0]["href"].endswith("test_page.html")


def test_tabs(page, server):
    start = page.target_id
    page.new_tab(server.url("page2.html"))
    assert page.target_id != start and page.wait_for_element(tp.P2_TITLE, timeout=5)
    assert len(page.tabs()) >= 2
    page.switch_tab("test_page")
    assert page.target_id == start
    assert page.close_extra_tabs() >= 1 and len(page.tabs()) == 1


def test_screenshot_and_debug_dump(page, tmp_path):
    import cv2
    img = cv2.imread(page.screenshot(tmp_path / "v.png"))
    vp = page.dom.viewport()
    assert abs(img.shape[1] - round(vp["w"] * vp["dpr"])) <= 2
    full = cv2.imread(page.screenshot(tmp_path / "f.png", full_page=True))
    assert full.shape[0] > img.shape[0]
    files = page.debug_dump("pytest", out_dir=tmp_path)
    assert {"html", "image"} <= set(files)


def test_template_match_and_click(page, tmp_path):
    import cv2
    from browser_engine import Template
    page.scroll_into_view(tp.CANVAS)
    frame = page.capture_frame()
    rect, dpr = page.find_element(tp.CANVAS), page.device_pixel_ratio()
    cx, cy = (rect["x"] + 1 + 200) * dpr, (rect["y"] + 1 + 60) * dpr
    half = int(38 * dpr)
    path = tmp_path / "x.png"
    cv2.imwrite(str(path), frame[int(cy - half):int(cy + half), int(cx - half):int(cx + half)])
    tmpl = Template("PYTEST_X_TMPL", str(path), threshold=0.95)
    assert page.click_template(tmpl, timeout=2)
    hit = page.evaluate("window.__canvasClick")
    assert abs(hit["x"] - 200) <= 3 and abs(hit["y"] - 60) <= 3


def test_js_element(page):
    positive = Element("T_POSITIVE_ELE", register=False,
                       js="(function(e){return e && +e.innerText > 0 ? e : null;})"
                          "(document.querySelector('#count'))")
    assert not page.exists(positive)
    page.touch(tp.INC_BTN)
    assert page.wait_for_element(positive, timeout=3) is positive
