# Writing flows

A flow is one job on one site, such as "search X and return the results",
"read my order status" or "fill this form". It is a plain function decorated
with `@task`. It takes a `Browser` first, then keyword parameters, and returns a
dict.

## The loop

1. **Look**: `python -m browser_engine read -P default --url <url>` prints the
   headings, every interactive element with a *suggested unique selector*, the
   forms, and a text excerpt. Add `--json` for everything, `--include-hidden` for
   hidden elements, and `--full-text` for the whole text.
   Logged-in pages: sign in once by hand in the profile (`open default --url …`).
2. **Declare targets** at the top of `flows/<site>.py` (copy `flows/_template_flow.py`).
3. **Write the steps** as a `@task("<site>.<action>")` function.
4. **Run it**: `python -m browser_engine run <site>.<action> -P default -p key=value`.
5. **Debug**: a failed run saves a screenshot and DOM to `logs/<profile>/`
   (path in the result). `-v` gives debug logs, and `shell -P default` lets you
   poke at the live page with `b`.

## Targets

```python
class ShopEl(Element): """Elements on shop.example."""     # one subclass per site =
class ShopTxt(TextElement): """Text on shop.example."""    # a scoped registry

SEARCH_ELE   = ShopEl("SEARCH_ELE", "input[name='q']")                 # CSS selector
ADD_BTN_ELE  = ShopEl("ADD_BTN_ELE", "[data-testid='add-to-cart']")
SIGNED_IN_TXT = ShopTxt("SIGNED_IN_TXT", "Hello,", within="header")     # visible text
NEXT_TXT     = ShopTxt("NEXT_TXT", "Next", exact=True)                  # "Next", not "Next page"
CART_ICON_TMPL = Template("CART_ICON_TMPL", "shop/cart_icon")           # templates/shop/cart_icon.png
LAST_ROW_ELE = ShopEl("LAST_ROW_ELE", js="[...document.querySelectorAll('tr')].pop() || null")
```

* Name targets with `_ELE` (Element), `_TXT` (TextElement) and `_TMPL` (Template).
* `within=` limits a text search to every element matching that selector.
  `ignore_case=True` and `visible_only=False` (which reads `textContent`) are also available.
* `require_visible=False` treats an element as present even when it is hidden
  (useful for status text and `<pre>` echoes).
* `register=False` makes a throw-away target built from a parameter. It stays
  out of the registries. See `quotes.author` and `httpbin_form._size_ele`.
* A bare CSS string works anywhere a target does (`b.touch("#buy")`), but named
  targets make logs and match screenshots readable.

### The selector ladder (most to least stable)

1. Test hooks: `[data-testid=…]`, `[data-test]`, `[data-qa]`, `[data-cy]`, `[automation-id]`.
2. Stable attributes: `#id` (human-written), `[name=…]`, `[aria-label=…]`, `a[href='/path']`, `[placeholder=…]`.
3. Visible text: a `TextElement`. This is how a person finds a button, and it
   survives redesigns that keep the wording.
4. Semantic classes: `.product-title`, `li.next > a`.
5. Structural paths (`div:nth-of-type(3) > a`). Use them only as a last resort, scoped under a stable ancestor.

Never use generated names: `css-1x2y3z`, `sc-AbCdE`, `jss123`, `mui-123`,
`emotion-…`, `:r1:`, `ember123`. They change on every deploy. `read` already
avoids them. Some sites replace a field when it gains focus (typeahead search
boxes). `fill()` handles that, but select such fields by a form and name pair,
not by an `id` that disappears.

## Acting

| | |
|---|---|
| `b.touch(X)` | click: Element / TextElement / CSS / `Template` / a frame point `m[X]`. Scrolls the target into view first, and warns if something covers it (cookie banner, modal). `retry=True` re-resolves a target that moved. Also takes `double=True`, `button="right"`, `modifiers="shift"` |
| `b.fill(X, text)` | click, clear, type with real key events, verify. `verify=False` for fields that reformat input (masks) |
| `b.select_option(X, value=… / label=… / index=…)` | native `<select>` |
| `b.set_checked(X, True/False)` | checkbox / radio (clicks its `<label>` if the input is hidden) |
| `b.set_value(X, "18:30")` | date / time / color / range inputs (typed entry depends on locale) |
| `b.press("Enter")`, `b.press("ArrowDown", times=3)`, `b.hotkey("primary", "a")`, `b.select_all()` | keys. `"primary"` means Cmd on macOS and Ctrl elsewhere |
| `b.type_text("…")` / `b.insert_text("…")` | per-key typing (human cadence) / paste-like insert |
| `b.hover(X)`, `b.scroll_into_view(X)`, `b.scroll_page(1)`, `b.scroll_to_bottom()` | mouse wheel scrolling, as a person does |
| `b.goto(url, ready=X)`, `b.back()`, `b.reload()` | wait for the *new* document, plus `ready` targets |
| `with b.expect_navigation(ready=X) as nav: b.touch(LINK)` → `if not nav: …` | a click that loads a new page |
| `b.new_tab(url)`, `b.switch_tab("part of url")`, `b.close_tab()` | tabs |

## Waiting (never `time.sleep` for page state)

```python
landed = b.wait_for_element([RESULTS_ELE, NO_RESULTS_ELE, CAPTCHA_ELE], timeout=15)
if landed is NO_RESULTS_ELE: return {"ok": False, "reason": "no_results"}

m = b.wait_for([DIALOG_ELE, CONFIRMATION_TXT], timeout=10)   # Matches; also for templates
if m.has(DIALOG_ELE).without(CONFIRMATION_TXT): ...

b.wait_until_gone(SPINNER_ELE, timeout=20)
b.wait_for_text("Order received", timeout=30)
b.wait_for_url_contains("/checkout", timeout=15)
```

`wait_for_element` returns the **first** target in your list that is present,
so you can branch on the result. `wait_for` and `wait_for_element` accept
`required=True`, which raises `WaitTimeout` on timeout instead of returning
an empty result or `None`.

## Reading

```python
b.text(X)            # innerText of one element (None if missing); b.text() = whole page
b.texts("li.item")   # every match
b.attr(X, "href"), b.value(X), b.count("li.item"), b.exists(X), b.has_text("Sold out")
b.table("#prices")   # [[header...], [row...], ...]
b.links(within="nav")
b.extract("div.card", {"title": "h3", "price": ".price", "url": "a@href",
                       "badges": ".badge*", "sku": "@data-sku"})   # one round trip
b.run_js("return [...document.querySelectorAll('h2')].map(e => e.innerText)")
```

## Results, failures and safety

* Return `{"ok": True, …data…}`, or `{"ok": False, "reason": "snake_case_reason", …context…}`.
  Expected failures are values, not exceptions. `run_task` catches real
  exceptions and turns them into `{"ok": False, "reason": "exception", "error": …}`.
* Every run is logged to `logs/task_history.jsonl` (`python -m browser_engine history`).
  Parameter values whose names look secret (`password`, `token`, `card`, …) are redacted.
* **Anything that commits** (submit an order, post, send, delete, pay) takes a flag
  that defaults to a dry run (`submit: bool = False`, `confirm: bool = False`).
  With the flag off, the flow fills and verifies everything, then returns what
  it *would* do.
* No credentials in code or parameters. Sign in by hand in a persistent profile.
  Don't automate CAPTCHAs or 2FA. Return `{"ok": False, "reason": "captcha"}`
  and let a person handle it.

## Parameters

Type hints drive CLI conversion: `int`, `float`, `bool` (true/false/1/0/yes/no),
`str`, and `list`/`dict` from JSON. Give every parameter a default so
`run <task>` works bare. A `-p` value with spaces needs quotes:
`-p "query=Ada Lovelace"`.

## Long-running work

```python
from browser_engine import BrowserSession, align_hourly

s = BrowserSession("watcher", profile="default", poll_interval=5)
s.add_dom_listener(SIGN_IN_PROMPT_ELE, "my_site.sign_in_again")      # task name or callable
s.add_periodic_task("my_site.check_stock", 15 * 60, align_fn=align_hourly(minute=0))
s.add_url_listener(lambda url: "/error" in url, lambda s, url: s.browser.goto(HOME))
s.add_refresh_action()                                               # reload after long idle
s.run_forever()
```

Actions run one at a time on the session thread. `s.run_exclusive(fn)` lets
outside code take a turn. `run_with_recovery(fn, b, recover_url=HOME)` retries
a flow once after rebuilding the DevTools socket.

## Debugging

* `with b.log_matches(): …` (or `b.set_logging(matches=True, touches=True, scrolls=True)`)
  logs each match and touch with a screenshot. Matched targets are outlined and
  there is a legend of hits and misses.
* `b.debug_dump("label")` saves a screenshot and DOM. `b.locate(X, outline=True)`
  shows where a target is.
* `b.override({"/api/cart": 500})` fakes API responses to test error paths
  (debug only, because it is detectable).

## Porting a flow from the Windows engine

The API names are the same (`touch`, `match`, `wait_for`, `has/without/hasAll/hasAny`,
`m[X]`, `Element`/`TextElement`/`Template`, `get_browser`/`getBrowser`,
`BrowserSession`, `debug_dump`). The differences:

* Input methods: `"post"` became `"cdp"` (the default) and `"cursor"` became `"os"`
  (macOS Quartz). Both old names still work. Nothing here needs Win32.
* Frame pixels are now **viewport** device pixels from a CDP screenshot. They
  used to be window client pixels from a GDI capture, so templates cut on
  Windows must be re-cut.
* `match_window` (desktop screen capture) was removed. Match inside the page instead.
* URL listeners fire once when the URL *starts* matching (edge-triggered), not on every poll.
* Profiles come from `profiles.json` and the git-ignored `profiles.local.json`.
  There is no proxy, VPN or account plumbing.
