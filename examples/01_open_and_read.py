"""01 -- open a page and read it back.

    python examples/01_open_and_read.py                                  # bundled offline page
    python examples/01_open_and_read.py --url https://quotes.toscrape.com/
    python examples/01_open_and_read.py --url example.com --headed

Shows: launching Chrome, goto(), the page outline an agent uses to pick
selectors, plain text / links / tables / single elements, and a screenshot.
"""
import _common  # noqa: F401  (puts the project root on sys.path)
from _common import OUT_DIR, get_browser, parse_args, release, step

from browser_engine.page_reader import format_outline
from browser_engine.selftest import AssetServer


def main() -> None:
    args = parse_args(__doc__, lambda p: p.add_argument("--url", help="page to read"))
    with AssetServer() as srv:
        url = args.url or srv.url("test_page.html")
        b = get_browser(args)
        try:
            step(f"goto {url}")
            ok = b.goto(url)
            print("loaded:", ok, "|", b.title(), "|", b.current_url())

            step("outline (what an agent reads to write a flow)")
            print(format_outline(b.read_page(max_items=25), max_text=400))

            step("links")
            for link in b.links(limit=8):
                print(f"  {link['text'][:40]:<40}  {link['href']}")

            step("text of single elements")
            print("  first <h1>:", b.text("h1"))
            print("  <title>   :", b.title())
            if b.exists("table"):
                step("first table")
                for row in b.table()[:6]:
                    print("  ", row)

            step("screenshot")
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            print("  saved", b.screenshot(OUT_DIR / "01_viewport.png"))
        finally:
            release(b, args)


if __name__ == "__main__":
    main()
