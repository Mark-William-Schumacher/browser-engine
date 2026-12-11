"""02 -- act on a page like a person: click, type, choose, press keys, hover,
scroll, follow a link, go back. Runs on the bundled offline test page.

    python examples/02_interact_local_page.py --headed       # watch it
    python examples/02_interact_local_page.py --headed --input os   # macOS: real OS events

Every action is a trusted input event (the page sees isTrusted=true).
"""
import _common  # noqa: F401  (puts the project root on sys.path)
from _common import get_browser, parse_args, release, step

from browser_engine.selftest import (
    AGREE, BOTTOM_BTN, BOTTOM_STATUS, COUNT, HOVER_BOX, HOVER_STATUS, INC_BTN, KEYS_INPUT,
    LAST_CLICK, NAME_INPUT, NOTES, P2_TITLE, RESULT, SIZE, SUBMIT_BTN, TO_PAGE2, AssetServer,
)


def main() -> None:
    args = parse_args(__doc__)
    with AssetServer() as srv:
        b = get_browser(args)
        try:
            b.goto(srv.url("test_page.html"), ready=INC_BTN)

            step("click a button (by data-testid) three times")
            for _ in range(3):
                b.touch(INC_BTN)
            print("  count =", b.text(COUNT), "|", b.text(LAST_CLICK))

            step("fill text fields (clears first, verifies after)")
            print("  name :", b.fill(NAME_INPUT, "Ada Lovelace"), "->", b.value(NAME_INPUT))
            print("  notes:", b.fill(NOTES, "typed with real key events"), "->", b.value(NOTES))

            step("choose from a <select>, tick a checkbox")
            print("  size :", b.select_option(SIZE, label="Large"))
            print("  agree:", b.set_checked(AGREE, True))

            step("submit and read the result")
            b.touch(SUBMIT_BTN)
            b.wait_for_text("Submitted:", timeout=5)
            print(" ", b.text(RESULT))

            step("keyboard: type, arrows, Backspace, select-all chord")
            b.touch(KEYS_INPUT)
            b.type_text("hello world")
            b.press("ArrowLeft", times=5)
            b.press("Backspace")                    # removes the space
            print("  after edit :", repr(b.value(KEYS_INPUT)))
            b.select_all()                          # Cmd+A on macOS, Ctrl+A elsewhere
            b.press("Backspace")
            print("  after clear:", repr(b.value(KEYS_INPUT)))

            step("hover")
            b.hover(HOVER_BOX)
            print("  hover status:", b.text(HOVER_STATUS))

            step("scroll: touch() scrolls an off-screen target into view first")
            b.touch(BOTTOM_BTN)
            print(" ", b.text(BOTTOM_STATUS))
            b.scroll_to_top()

            step("follow a link (wait for the new page), then go back")
            with b.expect_navigation(ready=P2_TITLE) as nav:
                b.touch(TO_PAGE2)
            print("  navigated:", bool(nav), "->", b.current_url())
            print("  back:", b.back(), "->", b.current_url())
        finally:
            release(b, args)


if __name__ == "__main__":
    main()
