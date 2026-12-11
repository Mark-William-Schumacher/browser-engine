"""Shared fixtures.

Live tests share ONE throw-away Chrome per test session (temporary profile, free
port, headless) and the bundled test pages served from 127.0.0.1 -- no
internet, and never one of your profiles.

    BE_HEADED=1    show the browser
    BE_ONLINE=1    also run @pytest.mark.online tests (public websites)
    BE_OS_INPUT=1  also run @pytest.mark.macos_os_input tests (macOS + Accessibility)
"""
from __future__ import annotations

import os
import sys

import pytest

from browser_engine.launcher import find_chrome, launch_temp_browser
from browser_engine.selftest import AssetServer

HEADED = os.environ.get("BE_HEADED") == "1"


def pytest_collection_modifyitems(config, items):
    has_chrome = bool(find_chrome())
    online = os.environ.get("BE_ONLINE") == "1"
    os_input = sys.platform == "darwin" and os.environ.get("BE_OS_INPUT") == "1"
    for item in items:
        if "live" in item.keywords and not has_chrome:
            item.add_marker(pytest.mark.skip(reason="Google Chrome not found "
                                                    "(install it or set BROWSER_ENGINE_CHROME)"))
        if "online" in item.keywords and not online:
            item.add_marker(pytest.mark.skip(reason="needs internet -- set BE_ONLINE=1"))
        if "macos_os_input" in item.keywords and not os_input:
            item.add_marker(pytest.mark.skip(reason="macOS Quartz input -- run on a Mac "
                                                    "with BE_OS_INPUT=1"))


@pytest.fixture(scope="session")
def server():
    with AssetServer() as srv:
        yield srv


@pytest.fixture(scope="session")
def browser():
    b = launch_temp_browser(headless=not HEADED, name="pytest",
                            bounds=(60, 60, 1340, 920) if HEADED else None)
    yield b
    b.quit()


@pytest.fixture
def page(browser, server):
    """The shared browser, on a freshly loaded test_page.html."""
    browser.set_input_method("cdp")
    browser.close_extra_tabs()
    assert browser.goto(server.url("test_page.html")), "the test page did not load"
    return browser
