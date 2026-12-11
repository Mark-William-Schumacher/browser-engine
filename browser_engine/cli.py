"""Command line: ``python -m browser_engine <command> [options]``.

    doctor     prove the setup works (offline test page, throw-away Chrome)
    open       open (or attach to) a profile's Chrome and leave it running
    read       print a page outline: headings, interactive elements + selectors, text
    tasks      list the tasks discovered in flows/
    run        run a task:  run quotes.scrape -p pages=2 [--temp] [--json]
    shot       save a screenshot
    eval       evaluate a JS expression in the page
    close      close a profile's Chrome
    profiles   list profiles and whether they are running
    history    show recent task runs
    shell      interactive Python with `b` (a Browser) ready

Every browser command takes ``-P/--profile NAME`` (default: ``default``) or
``--temp`` (a throw-away headless Chrome; add ``--headed`` to see it).
"""
from __future__ import annotations

import argparse
import code
import json
import logging
import sys
from datetime import datetime

from browser_engine.debug import log_root, setup_logging


def _add_browser_args(p: argparse.ArgumentParser, *, url: bool = True) -> None:
    g = p.add_argument_group("browser")
    g.add_argument("-P", "--profile", help="profile from profiles.json / profiles.local.json "
                                           "(default: 'default')")
    g.add_argument("--temp", action="store_true",
                   help="use a throw-away Chrome (temporary profile, headless unless --headed)")
    g.add_argument("--headed", action="store_true", help="with --temp: show the window")
    g.add_argument("--headless", action="store_true", help="launch the profile's Chrome headless")
    g.add_argument("--attach-only", action="store_true",
                   help="never launch -- fail unless the profile's Chrome is already running")
    g.add_argument("--input", choices=["cdp", "os"], help="input backend (default cdp)")
    if url:
        g.add_argument("--url", help="navigate here first")


def _browser_from_args(args, *, default_profile: str | None = None):
    from browser_engine.launcher import launch_temp_browser, open_browser
    if getattr(args, "temp", False):
        return launch_temp_browser(url=getattr(args, "url", None), headless=not args.headed,
                                   input_method=args.input or "cdp",
                                   bounds=(60, 60, 1340, 920) if args.headed else None)
    return open_browser(args.profile or default_profile, url=getattr(args, "url", None),
                        headless=True if args.headless else None,
                        attach_only=args.attach_only, input_method=args.input)


def _release(browser, args, *, keep_open: bool = False) -> None:
    """Temp browsers are closed (unless --keep-open); profile browsers stay open."""
    if browser is None:
        return
    if getattr(args, "temp", False) and not keep_open:
        browser.quit()
    else:
        browser.close()


def _print_json(value) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


# ── commands ─────────────────────────────────────────────────────────────────

def cmd_doctor(args) -> int:
    from browser_engine.selftest import run_doctor
    return run_doctor(headed=args.headed, input_method=args.input or "cdp",
                      keep_open=args.keep_open, verbose=args.verbose, only=args.only)


def cmd_open(args) -> int:
    from browser_engine.launcher import open_browser
    b = open_browser(args.profile_name or args.profile, url=args.url,
                     headless=True if args.headless else None)
    print(f"{b.name}: Chrome on port {b.port} -> {b.current_url()}")
    print("left running; drive it with:  python -m browser_engine shell -P", b.name)
    b.close()
    return 0


def cmd_read(args) -> int:
    from browser_engine.page_reader import format_outline
    b = _browser_from_args(args)
    try:
        if args.full_text:
            print(b.text())
        elif args.links:
            _print_json(b.links()) if args.json else [
                print(f"{link['text'][:60]:<60}  {link['href']}") for link in b.links()]
        else:
            page = b.read_page(max_items=args.max_items, max_text=args.text,
                               include_hidden=args.include_hidden)
            if args.json:
                _print_json(page)
            else:
                print(format_outline(page, max_text=args.text))
    finally:
        _release(b, args)
    return 0


def cmd_tasks(args) -> int:
    from browser_engine.tasks import discover_tasks, import_errors, list_tasks
    discover_tasks()
    specs = list_tasks()
    if args.json:
        _print_json([{"name": s.name, "description": s.description, "profile": s.profile,
                      "module": s.module, "signature": s.signature()} for s in specs])
        return 0
    if not specs:
        print("no tasks found -- add @task-decorated flows under flows/")
    for s in specs:
        print(f"{s.signature()}")
        if s.description:
            print(f"    {s.description}")
        print(f"    [{s.module}{', profile ' + s.profile if s.profile else ''}]")
    errors = import_errors()
    if errors:
        print("\nimport errors:")
        for mod, err in errors.items():
            print(f"  {mod}: {err}")
        return 1
    return 0


def _parse_params(pairs: list[str] | None) -> dict[str, str]:
    out = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise SystemExit(f"bad -p {pair!r}: use key=value")
        key, value = pair.split("=", 1)
        out[key.strip()] = value
    return out


def cmd_run(args) -> int:
    from browser_engine.tasks import coerce_params, get_task, run_task
    spec = get_task(args.task)
    try:
        params = coerce_params(spec, _parse_params(args.param))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    b = _browser_from_args(args, default_profile=spec.profile)
    try:
        result = run_task(spec, b, params=params, history=not args.no_history)
    finally:
        _release(b, args, keep_open=args.keep_open)
    result.pop("traceback", None) if not args.verbose else None
    if args.json:
        _print_json(result)
    else:
        status = "OK" if result.get("ok") else f"FAILED ({result.get('reason')})"
        print(f"\n{spec.name}: {status} in {result.get('elapsed')}s")
        for key, value in result.items():
            if key in ("ok", "task", "elapsed"):
                continue
            text = json.dumps(value, ensure_ascii=False, default=str)
            print(f"  {key}: {text if len(text) < 2000 else text[:2000] + ' ...'}")
    return 0 if result.get("ok") else 1


def cmd_shot(args) -> int:
    b = _browser_from_args(args)
    try:
        out = args.out or str(log_root() / "shots" / f"shot-{datetime.now():%Y%m%d-%H%M%S}.png")
        path = b.screenshot(out, full_page=args.full)
        print(path)
    finally:
        _release(b, args)
    return 0


def cmd_eval(args) -> int:
    b = _browser_from_args(args)
    try:
        _print_json(b.evaluate(args.expression, await_promise=args.await_promise))
    finally:
        _release(b, args)
    return 0


def cmd_close(args) -> int:
    from browser_engine.launcher import close_profile
    name = args.profile_name or args.profile or "default"
    ok = close_profile(name)
    print(f"{name}: {'closed' if ok else 'still running'}")
    return 0 if ok else 1


def cmd_profiles(args) -> int:
    from browser_engine.dom_reader import endpoint_up
    from browser_engine.profiles import list_profiles, profile_files
    rows = list_profiles()
    if args.json:
        for row in rows:
            if "port" in row:
                row["running"] = endpoint_up(row["port"])
        _print_json(rows)
        return 0
    print("profile files:", ", ".join(str(p) for p in profile_files() if p.is_file()))
    for row in rows:
        if "error" in row:
            print(f"  {row['name']:<14} ERROR {row['error']}")
            continue
        running = "running" if endpoint_up(row["port"]) else "stopped"
        print(f"  {row['name']:<14} port {row['port']:<6} {running:<8} {row['user_data_dir']}"
              + (f"  -- {row['description']}" if row.get("description") else ""))
    return 0


def cmd_history(args) -> int:
    from browser_engine.tasks import TaskHistory
    rows = TaskHistory().tail(args.n, task_name=args.task)
    if args.json:
        _print_json(rows)
        return 0
    for row in rows:
        status = "ok " if row.get("ok") else "ERR"
        reason = "" if row.get("ok") else f" ({row.get('reason')})"
        print(f"{row['ts']}  {status} {row['task']:<28} {row.get('elapsed', '?')}s "
              f"[{row.get('profile')}]{reason}")
    if not rows:
        print("no task runs recorded yet")
    return 0


def cmd_shell(args) -> int:
    import browser_engine as be
    b = _browser_from_args(args)
    banner = (f"browser_engine shell -- `b` is {b!r}\n"
              "try: b.outline() | b.goto('example.com') | b.touch('a') | b.text()\n"
              "everything from browser_engine is imported; Ctrl+D (Ctrl+Z on Windows) to exit")
    scope = {name: getattr(be, name) for name in be.__all__}
    scope.update({"b": b, "be": be})
    try:
        code.interact(banner=banner, local=scope, exitmsg="")
    finally:
        _release(b, args)
    return 0


# ── parser ───────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m browser_engine",
        description="Drive Chrome: open, read, act, run tasks.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("\n\n", 1)[1] if __doc__ else None)
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument("--log-file", help="also write logs to this file")
    sub = parser.add_subparsers(dest="command", metavar="command")

    p = sub.add_parser("doctor", help="check this machine can drive Chrome")
    p.add_argument("--headed", action="store_true", help="show the browser window")
    p.add_argument("--input", choices=["cdp", "os"], help="also test macOS OS-level input (os)")
    p.add_argument("--keep-open", action="store_true", help="leave the test browser open")
    p.add_argument("-k", "--only", action="append", help="run only checks whose name contains this")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("open", help="open/attach a profile's Chrome and leave it running")
    p.add_argument("profile_name", nargs="?", help="profile (default: 'default')")
    p.add_argument("-P", "--profile", help=argparse.SUPPRESS)
    p.add_argument("--url", help="navigate here")
    p.add_argument("--headless", action="store_true")
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("read", help="print a page outline (elements + suggested selectors)")
    _add_browser_args(p)
    p.add_argument("--json", action="store_true", help="raw JSON")
    p.add_argument("--max-items", type=int, default=150)
    p.add_argument("--text", type=int, default=1500, help="chars of page text to include")
    p.add_argument("--include-hidden", action="store_true", help="also list hidden elements")
    p.add_argument("--full-text", action="store_true", help="print the whole page text instead")
    p.add_argument("--links", action="store_true", help="print the visible links instead")
    p.set_defaults(func=cmd_read)

    p = sub.add_parser("tasks", help="list tasks discovered in flows/")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_tasks)

    p = sub.add_parser("run", help="run a task")
    p.add_argument("task", help="task name (see `tasks`)")
    p.add_argument("-p", "--param", action="append", metavar="KEY=VALUE",
                   help="task parameter (repeatable)")
    _add_browser_args(p)
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    p.add_argument("--keep-open", action="store_true", help="with --temp: leave it open")
    p.add_argument("--no-history", action="store_true", help="don't record in task history")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("shot", help="save a screenshot")
    _add_browser_args(p)
    p.add_argument("--out", help="output file (.png or .jpg)")
    p.add_argument("--full", action="store_true", help="whole page, not just the viewport")
    p.set_defaults(func=cmd_shot)

    p = sub.add_parser("eval", help="evaluate a JS expression")
    p.add_argument("expression")
    _add_browser_args(p)
    p.add_argument("--await-promise", action="store_true")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("close", help="close a profile's Chrome")
    p.add_argument("profile_name", nargs="?")
    p.add_argument("-P", "--profile", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_close)

    p = sub.add_parser("profiles", help="list profiles")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_profiles)

    p = sub.add_parser("history", help="recent task runs")
    p.add_argument("--task", help="only this task")
    p.add_argument("-n", type=int, default=20)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("shell", help="interactive Python with `b` ready")
    _add_browser_args(p)
    p.set_defaults(func=cmd_shell)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):      # page text is Unicode; never crash on it
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    setup_logging(logging.DEBUG if args.verbose else logging.INFO, log_file=args.log_file)
    from browser_engine.launcher import BrowserUnavailable
    try:
        return int(args.func(args) or 0)
    except BrowserUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"error: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
