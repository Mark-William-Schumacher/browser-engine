"""04 -- a long-running BrowserSession: react to the page and run things on a clock.

    python examples/04_session_periodic_tasks.py --seconds 12

A session polls the page every ``poll_interval`` s in a background thread:

* DOM listeners  -- run an action when an element appears (a dialog, a "back in
  stock" badge, a sign-in prompt...).
* URL listeners  -- run an action when the URL starts matching (edge-triggered).
* periodic tasks -- run an action or a registered task every N s (or aligned
  to the clock with align_every / align_hourly / align_daily).
* idle refresh   -- reload after a long stretch with no actions.

Actions run one at a time; ``run_exclusive`` lets outside code take a turn.
"""
import time

import _common  # noqa: F401
from _common import get_browser, parse_args, release, step

from browser_engine import BrowserSession
from browser_engine.selftest import DELAY_BTN, INC_BTN, LATE_BANNER, AssetServer


def main() -> None:
    args = parse_args(__doc__, lambda p: p.add_argument("--seconds", type=float, default=12))
    with AssetServer() as srv:
        b = get_browser(args)
        try:
            b.goto(srv.url("test_page.html"), ready=INC_BTN)
            seen = {"banners": 0, "clicks": 0}

            def on_banner(session, matched):
                seen["banners"] += 1
                print(f"  [dom] {matched.name} appeared -> dismissing it", flush=True)
                session.browser.run_js("var x=document.getElementById('late-banner');"
                                       "if(x) x.remove();")

            def click_delay_button(session, _matched):
                seen["clicks"] += 1
                session.browser.touch(DELAY_BTN)     # banner shows ~1.2 s later

            def on_page2(session, url):
                print(f"  [url] now on {url}", flush=True)

            session = BrowserSession("example04", browser=b, poll_interval=0.5,
                                     log_page_changes=False)
            session.add_dom_listener(LATE_BANNER, on_banner, name="banner")
            session.add_periodic_task("press-delay", 4, click_delay_button, initial_delay=0)
            session.add_url_listener(lambda url: "page2" in url, on_page2, name="page2")

            step(f"watching for {args.seconds:.0f}s (banner every ~4 s)")
            session.start()
            time.sleep(args.seconds / 2)
            # outside code takes a turn between the session's actions:
            session.run_exclusive(lambda s, _m: s.browser.goto(srv.url("page2.html")))
            session.run_exclusive(lambda s, _m: s.browser.back())
            time.sleep(args.seconds / 2)
            session.stop()
            print(f"\n  delay clicks: {seen['clicks']}, banners handled: {seen['banners']}, "
                  f"session actions: {session.actions_taken}")
        finally:
            release(b, args)


if __name__ == "__main__":
    main()
