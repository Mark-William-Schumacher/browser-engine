"""macOS OS-level input (Quartz CGEventPost). Skipped unless on macOS with
BE_OS_INPUT=1. Needs Accessibility for the terminal running pytest, and a
visible window -- the test launches its own headed Chrome and takes focus.

    BE_OS_INPUT=1 python -m pytest tests/test_macos_os_input.py
"""
from __future__ import annotations

import pytest

from browser_engine import launch_temp_browser
from browser_engine import selftest as tp
from browser_engine.inputs import ACCESSIBILITY_HELP, accessibility_trusted
from browser_engine.selftest import until

pytestmark = [pytest.mark.live, pytest.mark.macos_os_input]


@pytest.fixture(scope="module")
def os_browser(server):
    if accessibility_trusted() is not True:
        pytest.fail(ACCESSIBILITY_HELP)
    b = launch_temp_browser(headless=False, input_method="os", bounds=(80, 80, 1300, 900),
                            name="pytest-os")
    yield b
    b.quit()


def test_os_click_and_type(os_browser, server):
    b = os_browser
    assert b.goto(server.url("test_page.html"), ready=tp.INC_BTN)
    b.touch(tp.INC_BTN)
    until(lambda: b.text(tp.COUNT) == "1", message="Quartz click did not reach the page")
    assert b.text(tp.LAST_CLICK) == "trusted=true"
    assert b.fill(tp.NAME_INPUT, "Typed by Quartz")
    b.touch(tp.BOTTOM_BTN)                         # wheel scroll + click
    until(lambda: (b.text(tp.BOTTOM_STATUS) or "").startswith("clicked"))
