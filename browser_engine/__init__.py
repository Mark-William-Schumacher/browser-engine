"""browser_engine -- open Chrome, act on pages like a person, read them back, and
run named tasks ("flows") against them.

Quick start::

    from browser_engine import open_browser, Element, TextElement

    b = open_browser("default", url="https://quotes.toscrape.com/")
    print(b.outline())                      # what's on the page + selectors
    NEXT_ELE = Element("NEXT_ELE", "li.next > a")
    b.touch(NEXT_ELE)                       # real (trusted) click
    print(b.texts("div.quote span.text"))

See README.md, CLAUDE.md and docs/ for the full guide.
"""
from browser_engine.browser import Browser, NavigationWait, WaitTimeout, norm_url
from browser_engine.debug import log_root, log_stack, logStack, project_root, setup_logging
from browser_engine.dom_reader import DomReader, DomReaderError
from browser_engine.elements import Element, ElementMatches, TextElement
from browser_engine.inputs import InputPermissionError, InputUnavailable, accessibility_trusted
from browser_engine.launcher import (
    BrowserUnavailable, ChromeProcess, StatusUpdate, attach, close_profile, find_chrome,
    free_port, getBrowser, get_browser, launch_chrome, launch_temp_browser, open_browser,
)
from browser_engine.matching import Matches, MatchQuery
from browser_engine.profiles import list_profiles, load_profiles, resolve_profile
from browser_engine.session import BrowserSession, PeriodicTask
from browser_engine.tasks import (
    TaskHistory, align_daily, align_every, align_hourly, discover_tasks, list_tasks,
    run_task, run_with_recovery, task,
)
from browser_engine.templates import Template, TemplateMatches

__version__ = "0.1.0"

__all__ = [
    "Browser", "BrowserSession", "BrowserUnavailable", "ChromeProcess", "DomReader",
    "DomReaderError", "Element", "ElementMatches", "InputPermissionError", "InputUnavailable",
    "MatchQuery", "Matches", "NavigationWait", "PeriodicTask", "StatusUpdate", "TaskHistory",
    "Template", "TemplateMatches", "TextElement", "WaitTimeout", "accessibility_trusted",
    "align_daily", "align_every", "align_hourly", "attach", "close_profile",
    "discover_tasks", "find_chrome", "free_port", "getBrowser", "get_browser",
    "launch_chrome", "launch_temp_browser", "list_profiles", "list_tasks", "load_profiles",
    "log_root", "log_stack", "logStack", "norm_url", "open_browser", "project_root",
    "resolve_profile", "run_task", "run_with_recovery", "setup_logging", "task",
]
