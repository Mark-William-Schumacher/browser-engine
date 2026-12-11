"""Sample flow: quotes.toscrape.com -- a public sandbox site built for scraping
practice (no login, no side effects).

Shows: navigation + ready-waits, pagination by clicking "Next" with
``expect_navigation``, bulk read-out with ``extract``, a per-call
(unregistered) target built from a parameter, and the ``{ok, reason}``
result convention.

    python -m browser_engine run quotes.scrape --temp -p pages=2
    python -m browser_engine run quotes.scrape --temp -p tag=humor
    python -m browser_engine run quotes.author --temp -p "name=Jane Austen"
"""
from __future__ import annotations

import json

from browser_engine import Element, TextElement, task

HOME_URL = "https://quotes.toscrape.com/"


class QuotesEl(Element):
    """Elements on quotes.toscrape.com."""


class QuotesTxt(TextElement):
    """Text on quotes.toscrape.com."""


QUOTE_ELE = QuotesEl("QUOTE_ELE", "div.quote")
NEXT_ELE = QuotesEl("NEXT_ELE", "li.next > a")
AUTHOR_TITLE_ELE = QuotesEl("AUTHOR_TITLE_ELE", "h3.author-title")
NO_QUOTES_TXT = QuotesTxt("NO_QUOTES_TXT", "No quotes found!")

QUOTE_FIELDS = {
    "text": "span.text",
    "author": "small.author",
    "tags": "a.tag*",            # '*' = every match, as a list
    "about": "a[href^='/author/']@href",
}


def _clean(quote: dict) -> dict:
    quote["text"] = (quote.get("text") or "").strip("“”\"")
    return quote


@task("quotes.scrape", description="Collect quotes (text, author, tags) across pages")
def scrape(b, pages: int = 1, tag: str = "") -> dict:
    url = f"{HOME_URL}tag/{tag}/" if tag else HOME_URL
    if not b.goto(url, ready=[QUOTE_ELE, NO_QUOTES_TXT]):
        return {"ok": False, "reason": "page_not_loaded", "url": url}
    if not b.exists(QUOTE_ELE):
        return {"ok": False, "reason": "no_quotes", "url": b.current_url()}

    quotes: list[dict] = []
    visited = 0
    while True:
        visited += 1
        quotes += [_clean(q) for q in b.extract("div.quote", QUOTE_FIELDS)]
        if visited >= pages or not b.exists(NEXT_ELE):
            break
        with b.expect_navigation(ready=QUOTE_ELE) as nav:
            b.touch(NEXT_ELE)                    # a real click on "Next ->"
        if not nav:
            return {"ok": False, "reason": "next_page_failed", "pages": visited,
                    "count": len(quotes), "quotes": quotes}
    return {"ok": True, "pages": visited, "count": len(quotes), "quotes": quotes,
            "url": b.current_url()}


@task("quotes.author", description="Find an author's quote and read their bio page")
def author(b, name: str = "Albert Einstein", max_pages: int = 10) -> dict:
    if not b.goto(HOME_URL, ready=QUOTE_ELE):
        return {"ok": False, "reason": "page_not_loaded"}
    # A target built per call from the parameter -- register=False keeps it
    # out of the class registries. js= lets one Element express "the (about)
    # link of the quote whose author is <name>".
    about_link = QuotesEl(
        "AUTHOR_ABOUT_ELE",
        js=("Array.from(document.querySelectorAll('div.quote')).filter(function(q){"
            f"var a=q.querySelector('small.author');return a&&a.innerText.trim()==={json.dumps(name)};"
            "}).map(function(q){return q.querySelector(\"a[href^='/author/']\");})[0] || null"),
        register=False)

    for page in range(1, max_pages + 1):
        if b.exists(about_link):
            break
        if not b.exists(NEXT_ELE):
            return {"ok": False, "reason": "author_not_found", "pages_searched": page}
        with b.expect_navigation(ready=QUOTE_ELE) as nav:
            b.touch(NEXT_ELE)
        if not nav:
            return {"ok": False, "reason": "next_page_failed", "page": page}
    else:
        return {"ok": False, "reason": "author_not_found", "pages_searched": max_pages}

    with b.expect_navigation(ready=AUTHOR_TITLE_ELE) as nav:
        b.touch(about_link)
    if not nav:
        return {"ok": False, "reason": "author_page_failed"}
    bio = b.text("div.author-description") or ""
    return {
        "ok": True,
        "name": b.text(AUTHOR_TITLE_ELE),
        "born": f"{b.text('span.author-born-date')} {b.text('span.author-born-location')}".strip(),
        "bio": bio[:400] + ("..." if len(bio) > 400 else ""),
        "url": b.current_url(),
    }
