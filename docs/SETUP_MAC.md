# Setting up on macOS

Tested design target: macOS 13+ on Apple silicon or Intel, Python 3.10+
(3.12 recommended), current Google Chrome.

## The short way

```bash
cd browser-engine
bash scripts/setup_mac.sh            # add --headed to also run the visible self-test
source .venv/bin/activate
```

The script finds Python 3.10+ and creates `.venv`. It then installs
`requirements-dev.txt`, checks that Chrome can be found, and runs
`python -m browser_engine doctor`. If Python or Chrome is missing, it prints the
command to install it and stops. It never installs apps by itself.

## The manual way (what the script does)

1. **Python 3.10+.** `python3 --version`. If it is older, or the Apple stub, run
   `brew install python@3.12` (install Homebrew first from https://brew.sh if needed).
2. **Google Chrome** in `/Applications`: `brew install --cask google-chrome`, or
   download it from https://www.google.com/chrome/. If Chrome lives somewhere
   else, use `export BROWSER_ENGINE_CHROME="/path/to/Google Chrome.app/Contents/MacOS/Google Chrome"`.
   Chromium, Chrome for Testing, Beta and Canary are found automatically.
3. **venv and dependencies:**
   ```bash
   python3.12 -m venv .venv && source .venv/bin/activate
   pip install -r requirements-dev.txt
   ```
   On a Mac this also installs `pyobjc-framework-Quartz` and `-Cocoa`, used for
   bringing Chrome to the front and for the optional OS-level input.
4. **Self-test:** run `python -m browser_engine doctor`. Expect `RESULT: all 24 checks passed`.
   With `--headed`, a window opens for about 20 s and there are 25 checks.

## Checks to run after setup

```bash
python -m browser_engine doctor --headed
python -m browser_engine run demo.form --temp --headed -p "name=Ada Lovelace" -p size=l
python -m browser_engine run quotes.scrape --temp -p pages=2          # needs internet
python -m browser_engine run wikipedia.summary --temp -p "query=Alan Turing"
python examples/02_interact_local_page.py --headed
python -m pytest                                                     # unit + live, offline
BE_ONLINE=1 python -m pytest -m online                               # sample flows on public sites
```

## Persistent profiles (logins)

`profiles.json` defines `default` (DevTools port 9250, folder
`~/ChromeProfiles/BrowserEngineDefault`) and `secondary` (9251). The first
`open_browser("default")` or `-P default` launches that Chrome, and later calls
attach to it.

* **Sign in by hand once:** `python -m browser_engine open default --url https://site.example/login`,
  then log in in the window. The profile keeps the session.
* Chrome 136+ refuses remote debugging on your everyday Chrome folder, and the
  engine refuses to use it. Always use a dedicated folder like the ones above.
* Machine-specific profiles go in `profiles.local.json` (git-ignored, same shape;
  keys are merged over `profiles.json`):
  ```json
  { "work": { "port": 9260, "user_data_dir": "~/ChromeProfiles/Work", "bounds": [0, 25, 1440, 900] } }
  ```
* The first launch of a new persistent profile may show a Keychain prompt about
  "Chrome Safe Storage". Click **Always Allow**. Throw-away profiles use a mock
  keychain and never prompt.

## Optional: OS-level input (`input_method="os"`)

The default `cdp` input already produces trusted events and needs no
permissions. The `os` backend posts real macOS mouse and keyboard events
(Quartz `CGEventPost`) into the frontmost Chrome window. Use it only if a site
behaves differently with real hardware-level events.

1. System Settings → Privacy & Security → **Accessibility**: add and enable the
   app that runs Python (Terminal, iTerm, VS Code, PyCharm…). Fully quit and
   reopen it.
2. Test it: `python -m browser_engine doctor --headed --input os`.
   The window takes focus. Don't touch the mouse while it runs.

How it works: the engine brings Chrome to the front and maps page coordinates to
screen points from the window bounds. It then calibrates that map with two real
mouse moves, which corrects for toolbar height and the Retina scale.

## Troubleshooting

| symptom | fix |
|---|---|
| `Google Chrome was not found` | install Chrome or set `BROWSER_ENGINE_CHROME` |
| `port 9250 is served by another Chrome (profile folder …)` | a different Chrome owns that port. Close it, or give the profile another `port` in `profiles.local.json` |
| `Chrome exited (code 0) without opening port 9250` | that profile folder is already open in a Chrome started without the debug port, so Chrome handed the launch to it. Quit that Chrome window and retry |
| `macOS blocked synthetic input` | grant Accessibility (see above) or use the default `cdp` input |
| image templates never match | templates are pixel-exact, and a Retina Mac captures at devicePixelRatio 2. Re-cut them on this Mac (templates/README.md) |
| `ModuleNotFoundError: browser_engine` | run from the project root with the venv active (`source .venv/bin/activate`) |
| a check fails in `doctor` | look in `logs/doctor/` (screenshot + DOM) and rerun with `-v` |
