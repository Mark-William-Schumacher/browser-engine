# Engine internals and API map

## Layers

```
cli.py ── python -m browser_engine …
  │
tasks.py (registry, run_task, history)      session.py (BrowserSession: listeners, periodic tasks)
  │                                           │
  └──────────────► browser.py: Browser ◄──────┘
                     │        │         │
         dom_reader.py    inputs.py    elements.py / templates.py / matching.py
         (eyes: CDP       (hands:      (targets: Element, TextElement, Template;
          websocket)       cdp | os)    Matches with has/without/m[X])
                     │
         launcher.py + profiles.py (find / launch / attach Chrome; profiles.json)
```

## Principles

* **One-shot reads.** `DomReader` opens a raw DevTools websocket to the tab and
  uses `Runtime.evaluate` / `callFunctionOn`. It never enables a CDP domain
  (`Page`, `DOM`, `Network`, `Runtime`), because domain events are what
  anti-automation scripts look for. Multi-target checks (`match`,
  `wait_for_element`, the session's listeners) cost **one** evaluate per poll.
  `override(persist=True)` is the one place that uses the `Page` domain, and it
  is for debugging only.
* **Trusted input.** The `cdp` backend sends `Input.dispatchMouseEvent` /
  `dispatchKeyEvent` / `insertText`, which the page sees as trusted events. Mouse
  moves follow eased paths before clicks, and typing has a human cadence with
  jitter. The `os` backend (macOS) posts real Quartz events to the frontmost
  window. It needs Accessibility permission, and the engine calibrates a map
  from page coordinates to screen points.
* **Never raise for expected states.** Navigation returns `bool`, waits return
  `None` / empty `Matches` (unless `required=True`), and flows return `{ok, reason}`.
* **Leave other browsers alone.** Before attaching, the port owner's
  `--user-data-dir` must match the profile. Only processes the engine launched
  are ever killed, and the everyday Chrome profile folders are refused.

## Coordinate spaces

| space | units | used by |
|---|---|---|
| viewport | CSS px, (0,0) = top-left of the page's visible area | `find_element` rects, `click_viewport` |
| frame | device px = CSS × devicePixelRatio (2 on Retina) | `capture_frame`, templates, **`m[X]`**, `touch([x, y])`, `click_frame` |
| screen | macOS points | only the `os` input backend (`b.input.to_screen`) |

`b.frame_of_viewport(x, y)` and `b.viewport_of_frame(fx, fy)` convert between viewport and frame coordinates.

## Navigation semantics

`goto`, `reload`, `back`, `forward` and `expect_navigation` record
`performance.timeOrigin` and `location.href` first. They then wait until a
**new** document has committed, it is `readyState == complete`, and any `ready`
targets are present. This avoids reading the old page during the switch. A
socket error or timeout mid-wait rebuilds the socket and re-issues the
navigation (`NAV_RETRIES = 2`). A navigation that never commits a document
(HTTP 204, a download) counts as a failure.

## Files written

All runtime output goes under `logs/` (git-ignored; override with `$BROWSER_ENGINE_LOG_DIR`):

| path | what |
|---|---|
| `logs/<profile>/capture-YYYYMMDD-HHMMSS-<label>.jpg/.html` | debug dumps, and failed-task dumps for that profile |
| `logs/temp/` | the same for throw-away browsers |
| `logs/debug_dumps/` | dumps from a bare `Browser` with no profile |
| `logs/sessions/<name>/` | `BrowserSession` dumps |
| `logs/doctor/` | dumps from failed self-test checks |
| `logs/task_history.jsonl`, `logs/task_last_runs.json` | every `run_task` (`history` command) |

## Environment variables

| variable | effect |
|---|---|
| `BROWSER_ENGINE_CHROME` (or `CHROME_PATH`) | Chrome binary to launch |
| `BROWSER_ENGINE_PROFILE` | default profile name (default `default`) |
| `BROWSER_ENGINE_PROFILES` | an extra profiles JSON file, merged last |
| `BROWSER_ENGINE_LOG_DIR` | where `logs/` goes |
| `BROWSER_ENGINE_TEMPLATE_DIRS` | extra template folders (`os.pathsep`-separated), searched before `templates/` |
| `BE_HEADED=1` / `BE_ONLINE=1` / `BE_OS_INPUT=1` | tests: show the browser / run internet tests / run macOS Quartz-input tests |

## API map

**Getting a browser.** `open_browser(profile, url=, headless=, attach_only=, input_method=, bounds=)`
(aliases `get_browser`, `getBrowser`), `launch_temp_browser(url=, headless=True)`,
`Browser.attach(port)`, `close_profile(name)`, `list_profiles()`, `find_chrome()`.
`b.close()` drops the connection and leaves Chrome running. `b.quit()` closes Chrome.

**Navigation.** `goto`, `reload`, `back`, `forward`, `expect_navigation`, `wait_ready`, `current_url`,
`title`, `current_url_is`, `wait_for_url`, `wait_for_url_contains`, `page_state`.

**Targets and matching.** `match(*targets)` → `Matches` (`has/without/hasAll/hasAny`, `m[X]`,
`m.foundNames()`, `m.raw(X)`), `find(X, timeout=)`, `sees(X)`, `wait_for(targets)`,
`wait_until_gone(targets)`, `find_element(X)` → rect, `match_elements`, `wait_for_element(list)`
→ first present, `exists`, `has_text`, `wait_for_text`, `in_viewport`.

**Input.** `touch` (alias `click`), `click_viewport`, `click_frame`, `click_element`,
`click_dom(js_expr)`, `hover`, `move_mouse`, `fill`, `set_value`, `select_option`,
`set_checked`, `type_text`, `insert_text`, `press`, `hotkey`, `select_all`,
`set_input_method("cdp"|"os")`, `describe_input()`.

**Scrolling.** `scroll_by(dy)`, `scroll_page(n)`, `scroll_to(y)`, `scroll_to_top`, `scroll_to_bottom`,
`scroll_into_view(X)`. All use wheel events with settle detection.

**Reading.** `text`, `texts`, `attr`, `value`, `count`, `html`, `links`, `table`, `extract`,
`read_page` / `outline`, `dialog_text`, `evaluate(expr)`, `run_js(body)`.

**Images.** `capture_frame` (BGR numpy), `screenshot(path, full_page=)`, `find_template`,
`click_template`, `Template(name, file, threshold)`.

**Windows and tabs.** `window_bounds`, `set_window_bounds((l, t, r, b))`, `maximize`, `minimize`,
`restore`, `bring_to_front`, `tabs`, `new_tab`, `switch_tab`, `close_tab`, `close_extra_tabs`.

**Debugging.** `debug_dump(label)`, `snapshot(dir)`, `locate(X, outline=True)`,
`log_matches()` / `log_touches()` / `log_scrolls()` context managers, `set_logging(...)`,
`override(rules)` / `clear_overrides()` / `override_hits()`.

**Tasks.** `@task(name, description=, profile=)`, `discover_tasks()`, `list_tasks()`, `run_task(name, b, params=)`,
`run_with_recovery(fn, b, recover_url=)`, `TaskHistory`, `align_every` / `align_hourly` / `align_daily`.

**Sessions.** `BrowserSession(name, profile= | browser=, poll_interval=)`, `.add_dom_listener`,
`.add_url_listener`, `.add_periodic_task`, `.add_refresh_action`, `.start` / `.stop` / `.run_forever`,
`.run_exclusive`, `.run_task`.
