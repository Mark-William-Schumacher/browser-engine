"""Sample flow: search Wikipedia and read the article's lead.

Shows: typing into a search box and pressing Enter (like a person), handling
two possible outcomes (straight to the article, or a results page) with one
``wait_for_element`` over a list of targets, and reading structured content.

    python -m browser_engine run wikipedia.summary --temp -p "query=Ada Lovelace"
"""
from __future__ import annotations

from browser_engine import Element, task

MAIN_URL = "https://en.wikipedia.org/wiki/Main_Page"


class WikiEl(Element):
    """Elements on en.wikipedia.org."""


# The box is re-rendered (without its id) when it gains focus -- select it by
# form + name so the target matches both versions.
SEARCH_INPUT_ELE = WikiEl("SEARCH_INPUT_ELE", "#searchform input[name='search']")
ARTICLE_TITLE_ELE = WikiEl("ARTICLE_TITLE_ELE", "#firstHeading")
RESULTS_ELE = WikiEl("RESULTS_ELE", "ul.mw-search-results")
FIRST_RESULT_ELE = WikiEl("FIRST_RESULT_ELE", "ul.mw-search-results li .mw-search-result-heading a")
NO_RESULTS_ELE = WikiEl("NO_RESULTS_ELE", "p.mw-search-nonefound")

_LEAD_JS = r"""
// Lead = paragraphs before the first section heading. Newer (Parsoid) pages wrap
// it in <section data-mw-section-id="0">; older ones are flat -- handle both.
var content = document.querySelector('#mw-content-text');
if (!content) return [];
var root = content.querySelector(':scope > .mw-parser-output') || content;
var lead = root.querySelector('section[data-mw-section-id="0"]');
var firstH2 = lead ? null : root.querySelector('h2');
var ps = (lead || root).querySelectorAll('p');
var out = [];
for (var i = 0; i < ps.length && out.length < __N__; i++) {
  var p = ps[i];
  if (firstH2 && (firstH2.compareDocumentPosition(p) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
  if (p.classList.contains('mw-empty-elt') ||
      p.closest('table, figure, .hatnote, .infobox, .sidebar, .navbox, .shortdescription')) continue;
  var t = p.innerText.replace(/\[\d+\]/g, '').replace(/\s+/g, ' ').trim();
  if (t) out.push(t);
}
return out;
"""


@task("wikipedia.summary", description="Search Wikipedia and return the article's lead paragraphs")
def summary(b, query: str = "Python (programming language)", paragraphs: int = 2) -> dict:
    if not b.goto(MAIN_URL, ready=SEARCH_INPUT_ELE):
        return {"ok": False, "reason": "main_page_not_loaded"}
    if not b.fill(SEARCH_INPUT_ELE, query):
        return {"ok": False, "reason": "search_box_not_filled"}
    with b.expect_navigation() as nav:
        b.press("Enter")
    if not nav:
        return {"ok": False, "reason": "search_did_not_navigate"}

    # Enter either lands on the article or on a results page -- wait for either.
    landed = b.wait_for_element([RESULTS_ELE, NO_RESULTS_ELE, ARTICLE_TITLE_ELE], timeout=15)
    if landed is NO_RESULTS_ELE:
        return {"ok": False, "reason": "no_results", "query": query}
    if landed is RESULTS_ELE:
        with b.expect_navigation(ready=ARTICLE_TITLE_ELE) as nav:
            b.touch(FIRST_RESULT_ELE)
        if not nav:
            return {"ok": False, "reason": "first_result_failed"}
    elif landed is None:
        return {"ok": False, "reason": "unexpected_page", "url": b.current_url()}

    lead = b.run_js(_LEAD_JS.replace("__N__", str(int(paragraphs)))) or []
    return {"ok": bool(lead), **({} if lead else {"reason": "no_lead_text"}),
            "title": b.text(ARTICLE_TITLE_ELE), "url": b.current_url(), "lead": lead}
