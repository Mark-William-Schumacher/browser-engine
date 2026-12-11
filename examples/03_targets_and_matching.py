"""03 -- targets and matching: the vocabulary flows are written in.

    python examples/03_targets_and_matching.py

* ``Element``     -- a CSS selector (or ``js=`` expression); name ends in _ELE
* ``TextElement`` -- "the element showing this text"; name ends in _TXT
* ``Template``    -- an image cut from a screenshot (see example 05); _TMPL
* ``b.match(A, B, C)`` probes everything in ONE round trip and returns Matches:
  ``m.has(A).without(B)``, ``m.hasAny(...)``, ``m[A]`` (frame point to touch).
* ``wait_for`` / ``wait_for_element`` / ``wait_until_gone`` replace sleeps.
* ``with b.log_matches():`` saves an outlined screenshot of every match.
"""
import _common  # noqa: F401
from _common import get_browser, parse_args, release, step

from browser_engine import Element, TextElement
from browser_engine.selftest import AssetServer


class DemoEl(Element):
    """Targets for this example (scoped registry: DemoEl.all())."""


class DemoTxt(TextElement):
    """Text targets for this example."""


INC_ELE = DemoEl("INC_ELE", "[data-testid='inc']")
SPINNER_ELE = DemoEl("SPINNER_ELE", "#spinner")
LATE_BANNER_ELE = DemoEl("LATE_BANNER_ELE", "[data-testid='late-banner']")
DELAY_TXT = DemoTxt("DELAY_TXT", "Show banner later")
FORM_HEADING_TXT = DemoTxt("FORM_HEADING_TXT", "form", ignore_case=True, within="h2")
MISSING_TXT = DemoTxt("MISSING_TXT", "Out of stock")
# js= : anything a selector can't express -- here "the counter, but only once it's > 0"
COUNT_POSITIVE_ELE = DemoEl(
    "COUNT_POSITIVE_ELE",
    js="(function(e){return e && +e.innerText > 0 ? e : null;})(document.querySelector('#count'))")


def main() -> None:
    args = parse_args(__doc__)
    with AssetServer() as srv:
        b = get_browser(args)
        try:
            b.goto(srv.url("test_page.html"), ready=INC_ELE)

            step("registry")
            print("  DemoEl.all():", [e.name for e in DemoEl.all()])

            step("one match() call, many targets")
            m = b.match(INC_ELE, DELAY_TXT, FORM_HEADING_TXT, MISSING_TXT, COUNT_POSITIVE_ELE)
            print("  found:", m.foundNames())
            print("  has INC and DELAY but not MISSING:",
                  bool(m.has(INC_ELE).has(DELAY_TXT).without(MISSING_TXT)))
            print("  hasAny(MISSING, FORM_HEADING):", bool(m.hasAny(MISSING_TXT, FORM_HEADING_TXT)))
            print("  INC_ELE frame point:", m[INC_ELE], "(device px; dpr =", b.device_pixel_ratio(), ")")

            step("act on a match result, then re-check")
            b.touch(m[INC_ELE])                   # click the point we just matched
            print("  counter positive now:", b.sees(COUNT_POSITIVE_ELE))

            step("wait for something that appears later, then for the spinner to go")
            b.touch(DELAY_TXT)
            first = b.wait_for_element([LATE_BANNER_ELE, SPINNER_ELE], timeout=5)
            print("  first to appear:", first.name if first else None)
            m = b.wait_for(LATE_BANNER_ELE, timeout=5)
            print("  banner:", bool(m.has(LATE_BANNER_ELE)), "| spinner gone:",
                  b.wait_until_gone(SPINNER_ELE, timeout=3))

            step("log matches: outlined screenshot + DOM dump per match")
            with b.log_matches():
                b.match(INC_ELE, LATE_BANNER_ELE, MISSING_TXT)
            print("  (see the 'screenshot:' path in the log line above)")
        finally:
            release(b, args)


if __name__ == "__main__":
    main()
