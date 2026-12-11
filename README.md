# browser-engine

Drive Google Chrome from Python the way a person would, then read the page back.
You write named **flows** (tasks) against websites and run them from the command
line or from code.

* **Acts like a person.** Clicks, typing, key chords, hovering and scrolling are
  real input events that the page sees as trusted (`isTrusted === true`).
* **Reads like a person.** You get the page as an outline of interactive elements
  with suggested stable selectors, or as text, tables, links or structured
  records (`extract`).
* **Quiet.** It watches the page with one-shot `Runtime.evaluate` calls and never
  enables a DevTools domain.
* **Built for flows.** Flows are plain `@task` functions that return
  `{"ok": ..., "reason": ...}`. They are discovered automatically and run by
  name. Each run is timed and recorded in history, and a failed run saves a
  screenshot and DOM dump. Long-running sessions can react to the page and run
  tasks on a schedule.
* **Runs on macOS** (main target), Windows and Linux, with Python 3.10+ and Google Chrome.

## Quick start

macOS:

```bash
git clone <this repo> browser-engine && cd browser-engine
bash scripts/setup_mac.sh            # venv + dependencies + Chrome check + self-test
source .venv/bin/activate
```

Windows (PowerShell):

```powershell
py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
python -m browser_engine doctor
```

`doctor` runs offline. It launches a throw-away Chrome against a bundled test
page, checks every part of the engine, and ends with `all N checks passed`.
Add `--headed` to watch it.

## Use it

```bash
python -m browser_engine read --temp --url https://quotes.toscrape.com/   # outline + selectors
python -m browser_engine tasks                                            # discovered flows
python -m browser_engine run quotes.scrape --temp -p pages=2              # run one
python -m browser_engine run demo.form --temp --headed -p name=Ada        # offline sample
python -m browser_engine shell -P default                                  # REPL with `b` ready
```

`--temp` gives you a throw-away headless Chrome (add `--headed` to see it).
`-P <profile>` uses a persistent Chrome profile from `profiles.json`. Its cookies
and logins are kept between runs, and its Chrome stays open between commands.

From Python:

```python
from browser_engine import open_browser, Element, TextElement

b = open_browser("default", url="https://quotes.toscrape.com/")
NEXT_ELE = Element("NEXT_ELE", "li.next > a")
LOGIN_TXT = TextElement("LOGIN_TXT", "Login", exact=True)

print(b.outline())                                   # what's here + selectors
quotes = b.extract("div.quote", {"text": "span.text", "author": "small.author",
                                 "tags": "a.tag*"})
m = b.match(NEXT_ELE, LOGIN_TXT)                     # one round trip, many targets
if m.has(NEXT_ELE):
    with b.expect_navigation():
        b.touch(NEXT_ELE)                            # real click (scrolls into view)
b.fill("#search", "hello")                           # click, clear, type, verify
```

A flow:

```python
# flows/my_site.py
from browser_engine import Element, task

SEARCH_ELE = Element("SEARCH_ELE", "input[name='q']")
RESULT_ELE = Element("RESULT_ELE", ".result")

@task("my_site.search", description="Search and return result titles")
def search(b, query: str = "laptop", limit: int = 10) -> dict:
    if not b.goto("https://my-site.example/", ready=SEARCH_ELE):
        return {"ok": False, "reason": "page_not_loaded"}
    b.fill(SEARCH_ELE, query)
    with b.expect_navigation(ready=RESULT_ELE):
        b.press("Enter")
    return {"ok": True, "results": b.texts(".result h3")[:limit]}
```

```bash
python -m browser_engine run my_site.search -P default -p query=desk -p limit=5
```

## What's here

| | |
|---|---|
| `browser_engine/` | the engine (see [docs/ENGINE.md](docs/ENGINE.md)) |
| `flows/` | flows: offline `demo.*` plus samples for public practice sites, and a template to copy |
| `examples/` | five runnable walkthroughs: open and read, interact, targets and matching, sessions, templates |
| `tests/` | pytest: unit tests, plus live tests that use a temporary headless Chrome on the bundled page |
| `profiles.json` | named Chrome profiles (put your own in the git-ignored `profiles.local.json`) |
| `templates/` | image templates for things with no usable DOM (cut them on the machine that runs them) |
| `docs/` | [SETUP_MAC.md](docs/SETUP_MAC.md), [WRITING_FLOWS.md](docs/WRITING_FLOWS.md), [ENGINE.md](docs/ENGINE.md) |
| `CLAUDE.md` | orientation for AI agents working in this repo |

## Tests

```bash
python -m pytest                 # unit + live (temporary headless Chrome, offline)
BE_ONLINE=1 python -m pytest     # + the sample flows against public sites
BE_HEADED=1 python -m pytest     # watch the live tests
```

## Responsible use

Automate only sites and accounts you are allowed to automate, and respect each
site's terms and rate limits. Keep credentials out of the code: sign in by hand
once in a persistent profile. Flows that commit anything (submit, buy, post,
delete) default to a dry run.
