# flows/

One module per site or job. Each module declares its **targets** at the top and
exposes **tasks** -- functions decorated with `@task("site.action")` that take a
`Browser` first and return a result dict:

```python
@task("quotes.scrape", description="Collect quotes across pages")
def scrape(b, pages: int = 1, tag: str = "") -> dict:
    ...
    return {"ok": True, "count": len(quotes), "quotes": quotes}
    # or, on an expected failure (never raise for these):
    return {"ok": False, "reason": "next_page_failed"}
```

`python -m browser_engine tasks` imports every module here (except names starting
with `_`) and lists what they register. Run one with:

```
python -m browser_engine run quotes.scrape --temp -p pages=2       # throw-away headless Chrome
python -m browser_engine run quotes.scrape -P default -p pages=2   # your persistent profile
```

`-p key=value` values are converted using the function's type hints (`int`,
`float`, `bool` accepts true/false/1/0/yes/no, `list`/`dict` take JSON).

| module | tasks | needs internet |
|---|---|---|
| `demo.py` | `demo.form`, `demo.counter`, `demo.table` | no (bundled test page) |
| `quotes.py` | `quotes.scrape`, `quotes.author` | yes (quotes.toscrape.com, a scraping sandbox) |
| `wikipedia.py` | `wikipedia.summary` | yes |
| `httpbin_form.py` | `httpbin.pizza_form` (dry run unless `-p submit=true`) | yes (httpbin.org echo service) |
| `_template_flow.py` | skeleton to copy -- not discovered | -- |

Conventions (details in `docs/WRITING_FLOWS.md`):

* Target names end in `_ELE` (Element / CSS), `_TXT` (TextElement), `_TMPL` (image Template).
* One `Element` subclass per site (`class QuotesEl(Element)`) so its registry is scoped.
* Wait for the page state you need (`goto(url, ready=X)`, `wait_for_element`, `expect_navigation`) -- never fixed sleeps.
* Return `{"ok": False, "reason": "<snake_case>"}` for expected failures; let only real bugs raise.
* Anything that commits (submit, buy, post, delete, send) sits behind a parameter that defaults to a dry run.
