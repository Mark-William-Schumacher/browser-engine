# browser-engine: notes for the agent working on this repo

A Python engine that opens Chrome, acts on pages like a person (real, trusted
clicks and keystrokes), reads pages back, and runs named **flows** (tasks).
It was ported from a Windows engine. **The main target is macOS.** It also runs on
Windows and Linux. It has no proxy or VPN code, and none should be added.

## 1. Set up on macOS (do these in order)

```bash
# Python 3.10+ (3.12 recommended). Use Homebrew's Python, not the system one.
brew install python@3.12            # skip if python3 --version is already 3.10+
# Google Chrome must be installed in /Applications. If it is somewhere else,
# export BROWSER_ENGINE_CHROME=/path/to/Google\ Chrome
cd browser-engine
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
python -m browser_engine doctor               # headless self-test, about 20 s; must print "all N checks passed"
python -m browser_engine doctor --headed      # same test in a visible window (adds the window-bounds check)
```

`doctor` is fully offline. It serves `browser_engine/assets/test_page.html` on
127.0.0.1 and launches a **throw-away Chrome** (temporary profile, free port).
It then tests navigation, page reading, matching, trusted clicks, fill, select,
checkbox, keyboard, hover, waits, the occlusion warning, scrolling, template
matching, link navigation and back, screenshots, the task runner and the session
watcher. A failed check saves a screenshot and DOM dump under `logs/doctor/`.
Run only some checks with `-k name`.

Optional OS-level input (`input_method="os"`, Quartz CGEventPost). This is
**not** needed, because the default `cdp` input is already trusted. To test it:
System Settings -> Privacy & Security -> Accessibility, then add and enable the
terminal app you are running from. After that, run
`python -m browser_engine doctor --headed --input os`. Never toggle permission
settings yourself; ask the user to do it.

## 2. Simple checks after setup

```bash
python -m browser_engine tasks                                    # lists the flows in flows/
python -m browser_engine run demo.form --temp -p name=Ada -p size=l   # offline
python -m browser_engine run demo.counter --temp -p clicks=4          # offline
python -m browser_engine run demo.table --temp                        # offline
python -m browser_engine run quotes.scrape --temp -p pages=2          # online (scraping sandbox)
python -m browser_engine run wikipedia.summary --temp -p "query=Ada Lovelace"
python -m browser_engine run httpbin.pizza_form --temp                # dry run: fills the form, never submits
python -m browser_engine read --temp --url https://quotes.toscrape.com/   # page outline + suggested selectors
python -m browser_engine shell --temp --headed                        # Python REPL with `b` = Browser
```

`--temp` = throw-away headless Chrome (add `--headed` to watch). Without it the
commands use a persistent **profile** from `profiles.json` (`-P default`, port
9250, `~/ChromeProfiles/BrowserEngineDefault`). Logins made there persist.
Machine-specific profiles go in `profiles.local.json` (git-ignored).
Chrome 136+ refuses remote debugging on your everyday Chrome folder, and the
engine refuses to use it anyway.

**Verified on Windows (Chrome 159):** `doctor` passes (24/24 headless, 25/25 headed).
`pytest` gives 46 passed, headed and with `BE_ONLINE=1`. All 7 sample flows and
all 5 examples run cleanly. **Not yet run on a Mac**, including the `os` input
backend (`tests/test_macos_os_input.py`). On the Mac, run in order:
`bash scripts/setup_mac.sh --headed`, then `python -m pytest`, then
`BE_ONLINE=1 python -m pytest -m online`. If Accessibility is granted, also run
`BE_OS_INPUT=1 python -m pytest tests/test_macos_os_input.py`. Fix anything Mac-specific.

## 3. Layout

| path | what |
|---|---|
| `browser_engine/browser.py` | `Browser`: goto/back/reload/`expect_navigation`, `touch` (click), `fill`, `select_option`, `set_checked`, `set_value`, `press`/`hotkey`/`select_all`, `hover`, scrolling, `match`/`wait_for`/`wait_until_gone`/`wait_for_element`, reading (`text`, `texts`, `attr`, `value`, `table`, `links`, `extract`, `read_page`, `outline`), screenshots, `debug_dump`, tabs, window bounds, `override` (fetch/XHR shim) |
| `browser_engine/dom_reader.py` | CDP websocket "eyes": one-shot `Runtime.evaluate`, and it **never enables a CDP domain** (stealth). Do not add `Page.enable` / `Network.enable` and so on. |
| `browser_engine/inputs.py` | input backends: `cdp` (default: `Input.dispatch*`, trusted, no permissions) and `os` (macOS Quartz) |
| `browser_engine/elements.py`, `templates.py`, `matching.py` | targets: `Element` (CSS or `js=`), `TextElement` (visible text), `Template` (image); `Matches` (`m.has(X).without(Y)`, `m[X]` = frame point) |
| `browser_engine/launcher.py`, `profiles.py` | find, launch and attach Chrome; profiles; `open_browser`, `launch_temp_browser`, `close_profile` |
| `browser_engine/tasks.py` | `@task` registry, `discover_tasks`, `run_task` (timing, failure dumps, `logs/task_history.jsonl`), `run_with_recovery`, `align_*` schedules |
| `browser_engine/session.py` | `BrowserSession`: a long-running watcher with DOM listeners, URL listeners (edge-triggered), periodic tasks and idle refresh |
| `browser_engine/page_reader.py` | the `read` outline: interactive elements plus suggested stable selectors |
| `browser_engine/selftest.py` | `doctor`, `AssetServer`, and the test-page targets (reused by `flows/demo.py`) |
| `browser_engine/cli.py` | `python -m browser_engine {doctor,open,read,tasks,run,shot,eval,close,profiles,history,shell}` |
| `flows/` | the flows. `_template_flow.py` is the skeleton to copy, and `flows/README.md` has the conventions. |
| `examples/`, `tests/`, `docs/`, `scripts/` | walkthroughs; pytest (unit + live + opt-in online / macOS); guides; `setup_mac.sh` + `run_tests.sh` |

## 4. Writing a new flow (the loop)

1. `python -m browser_engine read -P default --url <url>` lists each interactive element with a suggested selector.
2. Copy `flows/_template_flow.py` to `flows/<site>.py`. Declare targets at the top: `NAME_ELE` (Element/CSS), `NAME_TXT` (TextElement), `NAME_TMPL` (Template). Use one `Element` subclass per site.
3. Write the steps as `@task("<site>.<action>")` returning `{"ok": True, ...}` or `{"ok": False, "reason": "snake_case"}`. Never raise for expected failures.
4. `python -m browser_engine run <site>.<action> -P default -p key=value`. If it fails, look in `logs/debug_dumps/`.
5. Selector ladder: data-testid / automation-id > stable id / name / aria-label / href > visible text (TextElement) > semantic classes > structural. Never use generated ids or classes (`css-…`, `mui-…`, `sc-…`, `:r1:`).
6. Wait for state (`goto(url, ready=X)`, `wait_for_element`, `expect_navigation`, `wait_for_text`) and never use fixed sleeps.
7. **Anything that commits (submit, buy, post, send, delete) takes a flag that defaults to a dry run** (see `httpbin.pizza_form(submit=False)`). Never store passwords or card numbers in flows. The user types logins once, by hand, into a persistent profile.

## 5. Gotchas

* Frame pixels = viewport CSS px × devicePixelRatio (2.0 on Retina). Image templates from Windows will **not** match on a Mac, so re-cut them there into `templates/`.
* macOS editing shortcuts sent through CDP need `commands`. `select_all()` / `press(..., modifiers="primary")` handle Cmd vs Ctrl.
* `goto` waits for a new document (`performance.timeOrigin` changes). A navigation that never commits (204, download) counts as a failure.
* Tests and `doctor` only ever use temporary profiles on free ports. Never attach to or kill a Chrome you did not start.

## 6. More docs

* `README.md`: overview and quick start
* `docs/SETUP_MAC.md`: setup, profiles and logins, Accessibility, troubleshooting
* `docs/WRITING_FLOWS.md`: the full flow-writing guide (targets, actions, waits, reading, safety, porting notes)
* `docs/ENGINE.md`: internals, coordinate spaces, files written, env vars, API map
* `examples/01..05`: runnable walkthroughs (`python examples/02_interact_local_page.py --headed`)
* `templates/README.md`: cutting image templates on this machine
