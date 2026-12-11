"""TEMPLATE -- copy to flows/<site>.py and fill in. (Files starting with "_" are
not auto-discovered, so this one never shows up in `tasks`.)

Workflow for a new flow (see docs/WRITING_FLOWS.md):
  1. Look at the page:   python -m browser_engine read -P default --url <url>
     (it lists every interactive element with a suggested selector)
  2. Declare targets below (ELEMENT_ELE / SOME_TEXT_TXT / ICON_TMPL naming).
  3. Write the steps as a @task function; return {"ok": ..., "reason": ...}.
  4. Run it:             python -m browser_engine run <site>.<action> -P default -p key=value
  5. On failure, look at logs/debug_dumps/ (screenshot + DOM saved automatically).
"""
from __future__ import annotations

from browser_engine import Element, Template, TextElement, task

START_URL = "https://example.com/"


# One Element / TextElement subclass per site keeps its registry scoped
# (ExampleEl.all() lists only this site's targets; Element.all() lists all).
class ExampleEl(Element):
    """Elements on example.com."""


class ExampleTxt(TextElement):
    """Text on example.com."""


# Selector ladder -- prefer the top-most that exists:
#   data-testid / data-qa / automation-id  >  #stable-id / [name] / [aria-label] / a[href]
#   >  visible text (a *_TXT TextElement)  >  semantic classes  >  structural paths.
# Never use generated ids/classes (css-1x2y3z, mui-123, sc-abc, :r1:) -- they change.
HEADING_ELE = ExampleEl("HEADING_ELE", "h1")
MORE_INFO_TXT = ExampleTxt("MORE_INFO_TXT", "More information", exact=False)
COOKIE_ACCEPT_TXT = ExampleTxt("COOKIE_ACCEPT_TXT", "Accept all", exact=True)
# Image templates are for things with no usable DOM (canvas, games, images).
# Cut them on THIS machine (see templates/README.md), e.g.:
# LOGO_TMPL = Template("LOGO_TMPL", "example/logo.png", threshold=0.9)


@task("example.read_heading", description="Open example.com and read its heading")
def read_heading(b, follow_link: bool = False) -> dict:
    if not b.goto(START_URL, ready=HEADING_ELE):
        return {"ok": False, "reason": "page_not_loaded"}

    # Optional obstacles first (banners, modals): check, act, move on.
    if b.exists(COOKIE_ACCEPT_TXT):
        b.touch(COOKIE_ACCEPT_TXT)

    heading = b.text(HEADING_ELE)
    result = {"ok": True, "heading": heading, "url": b.current_url()}

    if follow_link:
        with b.expect_navigation() as nav:
            if not b.touch(MORE_INFO_TXT):
                return {"ok": False, "reason": "link_not_found"}
        if not nav:
            return {"ok": False, "reason": "link_did_not_navigate"}
        result["followed_to"] = b.current_url()

    # Anything that COMMITS (submit, buy, post, delete, send) goes behind a
    # flag that defaults to a dry run:
    #     def checkout(b, ..., confirm: bool = False):
    #         ... fill everything, verify it ...
    #         if not confirm:
    #             return {"ok": True, "dry_run": True, "would_submit": summary}
    return result
