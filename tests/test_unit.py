"""Unit tests -- no browser needed."""
from __future__ import annotations

import json
import time

import numpy as np
import pytest

from browser_engine import keys
from browser_engine.browser import norm_url, normalise_nav_url
from browser_engine.cli import _parse_params, build_parser
from browser_engine.debug import dump_stem, safe_label
from browser_engine.elements import Element, TextElement, coerce_all, element_js
from browser_engine.matching import Matches
from browser_engine.page_reader import format_outline
from browser_engine.tasks import (
    TaskHistory, TaskSpec, _normalise_result, _params_of, align_daily, align_every,
    align_hourly, coerce_params, discover_tasks, import_errors, redact, run_task, task,
)
from browser_engine.templates import find_all_in_frame, find_template_in_frame

# ── keys ─────────────────────────────────────────────────────────────────────


def test_key_defs():
    enter = keys.key_def("Enter")
    assert (enter.key, enter.code, enter.key_code) == ("Enter", "Enter", 13)
    upper = keys.char_key("A")
    assert upper.key == "A" and upper.code == "KeyA" and upper.shift
    assert keys.char_key("!").shift and keys.char_key("1").code == "Digit1"
    assert keys.char_key("\n").key == "Enter"
    assert keys.char_key("é") is None              # use insert_text for these


def test_modifier_bits():
    assert keys.modifiers_from(["ctrl", "shift"]) == keys.CTRL | keys.SHIFT
    assert keys.modifiers_from("alt") == keys.ALT
    assert keys.modifiers_from("primary") == (keys.META if keys.IS_MAC else keys.CTRL)
    assert keys.modifiers_from(5) == 5
    assert keys.modifier_bit("Shift") == keys.SHIFT and keys.modifier_bit("a") == 0


# ── urls ─────────────────────────────────────────────────────────────────────


def test_urls():
    assert normalise_nav_url("example.com/x") == "https://example.com/x"
    assert normalise_nav_url("http://a.b/") == "http://a.b/"
    assert normalise_nav_url("about:blank") == "about:blank"
    assert norm_url("https://Example.com/a/?q=1#top") == norm_url("https://example.com/a")


# ── targets + matches ────────────────────────────────────────────────────────


class UnitEl(Element):
    pass


class OtherEl(Element):
    pass


def test_element_registries_are_scoped():
    a = UnitEl("UNIT_A_ELE", "#a")
    b = OtherEl("OTHER_B_ELE", "#b")
    temp = UnitEl("UNIT_TEMP_ELE", "#t", register=False)
    assert a in UnitEl.all() and b not in UnitEl.all()
    assert Element.get("UNIT_A_ELE") is a and Element.get("OTHER_B_ELE") is b
    assert temp not in UnitEl.all() and Element.get("UNIT_TEMP_ELE") is None
    with pytest.raises(ValueError):
        UnitEl("UNIT_EMPTY_ELE")                    # needs a selector or js=


def test_coerce_and_js():
    assert "document.querySelector" in element_js("#x")
    t = TextElement("UNIT_TXT", "Sign in", within=".card", exact=True, register=False)
    js = t.js_expr()
    assert "querySelectorAll(\".card\")" in js and "Sign in" in js
    with pytest.raises(ValueError):
        coerce_all([UnitEl("UNIT_DUP_ELE", "#d", register=False), "#d", "#d"])


def test_matches_queries():
    a, b, c = (UnitEl(f"UNIT_M{i}_ELE", f"#m{i}", register=False) for i in range(3))
    m = Matches().set(a, [10, 20]).set(b, None).set(c, [1, 2], raw={"cx": 1})
    assert m[a] == [10, 20] and m[b] is None
    assert bool(m.has(a).without(b)) and not bool(m.has(b))
    assert bool(m.hasAll(a, c)) and not bool(m.hasAll(a, b))
    assert bool(m.hasAny(b, c)) and m.foundNames() == ["UNIT_M0_ELE", "UNIT_M2_ELE"]
    assert m.raw(c) == {"cx": 1} and a in m and b not in m


# ── templates (synthetic frames) ─────────────────────────────────────────────


def _frame_with_marks(tmp_path):
    rng = np.random.default_rng(7)
    frame = rng.integers(0, 60, size=(300, 400, 3), dtype=np.uint8)
    mark = np.zeros((24, 30, 3), dtype=np.uint8)
    mark[:, :, 2] = 230
    mark[6:18, 8:22] = (255, 255, 255)
    frame[100:124, 200:230] = mark
    frame[40:64, 50:80] = mark
    import cv2
    path = tmp_path / "mark.png"
    cv2.imwrite(str(path), mark)
    return frame, path


def test_template_matching(tmp_path):
    frame, path = _frame_with_marks(tmp_path)
    hit = find_template_in_frame(frame, path, threshold=0.95)
    assert hit is not None
    assert (int(hit[0]), int(hit[1])) in ((215, 112), (65, 52))   # centre of either copy
    hits = find_all_in_frame(frame, path, threshold=0.95)
    assert len(hits) == 2
    blank = np.zeros_like(frame)
    assert find_template_in_frame(blank, path, threshold=0.95) is None


# ── tasks ────────────────────────────────────────────────────────────────────


@task("unit.echo", description="echo params")
def _echo(b, word: str = "hi", times: int = 1, loud: bool = False, ratio: float = 0.5,
          items: list | None = None) -> dict:
    return {"ok": True, "out": [word.upper() if loud else word] * times, "ratio": ratio,
            "items": items}


def test_task_registration_and_coercion():
    spec = TaskSpec("unit.echo", _echo, "", None, __name__, _params_of(_echo))
    got = coerce_params(spec, {"word": "yo", "times": "3", "loud": "yes", "ratio": "0.25",
                               "items": "[1, 2]"})
    assert got == {"word": "yo", "times": 3, "loud": True, "ratio": 0.25, "items": [1, 2]}
    with pytest.raises(ValueError):
        coerce_params(spec, {"nope": "1"})
    with pytest.raises(ValueError):
        coerce_params(spec, {"loud": "maybe"})
    assert "times=1" in spec.signature()

    def other(b):
        return None
    other.__qualname__ = "somewhere.else"
    with pytest.raises(ValueError):
        task("unit.echo")(other)                     # name already taken by _echo


def test_run_task_never_raises():
    ok = run_task(_echo, None, params={"times": 2}, history=False, dump_on_failure=False)
    assert ok["ok"] and ok["out"] == ["hi", "hi"] and ok["task"] == "unit.echo"

    def boom(b):
        raise RuntimeError("kaboom")
    bad = run_task(boom, None, history=False, dump_on_failure=False)
    assert not bad["ok"] and bad["reason"] == "exception" and "kaboom" in bad["error"]


def test_result_normalisation_and_redaction():
    assert _normalise_result(None) == {"ok": True}
    assert _normalise_result({"reason": "x"})["ok"] is False
    assert _normalise_result({"rows": 3})["ok"] is True
    assert _normalise_result(0) == {"ok": False, "value": 0}
    red = redact({"password": "hunter2", "user": "ada", "api_token": "t"})
    assert red["user"] == "ada" and red["password"] != "hunter2" and red["api_token"] != "t"


def test_task_history(tmp_path):
    hist = TaskHistory(tmp_path / "h.jsonl")
    hist.record("unit.a", {"ok": True, "elapsed": 1.0}, params={"pin": "1234"})
    hist.record("unit.b", {"ok": False, "reason": "nope"})
    hist.record("unit.a", {"ok": True, "elapsed": 2.0})
    assert [r["task"] for r in hist.tail(10)] == ["unit.a", "unit.b", "unit.a"]
    assert len(hist.tail(10, task_name="unit.a")) == 2
    assert hist.last("unit.a")["elapsed"] == 2.0
    first = json.loads((tmp_path / "h.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert first["params"]["pin"] != "1234"


def test_align_helpers():
    now = time.monotonic()
    for fn in (align_every(60), align_hourly(minute=7), align_daily(3)):
        deadline = fn()
        assert now < deadline <= now + 86400 + 1


def test_sample_flows_discovered():
    tasks = discover_tasks()
    assert not import_errors(), import_errors()
    for name in ("demo.form", "demo.counter", "demo.table", "quotes.scrape", "quotes.author",
                 "wikipedia.summary", "httpbin.pizza_form"):
        assert name in tasks, name
    assert "example.read_heading" not in tasks      # _template_flow.py is skipped


# ── profiles ─────────────────────────────────────────────────────────────────


def test_profiles(tmp_path, monkeypatch):
    from browser_engine import profiles
    extra = tmp_path / "extra.json"
    extra.write_text(json.dumps({
        "unit_ok": {"port": 9777, "user_data_dir": str(tmp_path / "p"), "bounds": [0, 0, 800, 600]},
        "unit_bad_bounds": {"port": 9778, "bounds": [10, 10, 5, 5]},
        "unit_no_port": {"user_data_dir": str(tmp_path / "q")},
    }), encoding="utf-8")
    monkeypatch.setenv("BROWSER_ENGINE_PROFILES", str(extra))
    spec = profiles.resolve_profile("UNIT_OK")               # case-insensitive
    assert spec["name"] == "unit_ok" and spec["port"] == 9777 and spec["bounds"] == (0, 0, 800, 600)
    assert profiles.resolve_profile("default")["port"] == 9250  # from profiles.json
    with pytest.raises(ValueError):
        profiles.resolve_profile("unit_bad_bounds")
    with pytest.raises(ValueError):
        profiles.resolve_profile("unit_no_port")
    with pytest.raises(KeyError):
        profiles.resolve_profile("no_such_profile")
    everyday = profiles.default_chrome_data_dirs()[0]
    extra.write_text(json.dumps({"unit_everyday": {"port": 9779, "user_data_dir": str(everyday)}}),
                     encoding="utf-8")
    with pytest.raises(ValueError):
        profiles.resolve_profile("unit_everyday")


# ── misc ─────────────────────────────────────────────────────────────────────


def test_dump_naming(tmp_path):
    assert safe_label("a b/c:d") == "a-b-c-d"
    first = dump_stem(tmp_path, label="x")
    assert first.startswith("capture-") and first.endswith("-x")
    (tmp_path / f"{first}.jpg").write_bytes(b"")
    second = dump_stem(tmp_path, label="x")
    assert first != second and second.startswith(first)


def test_outline_format():
    page = {"url": "https://x.test/", "title": "T", "ready": "complete",
            "viewport": {"w": 800, "h": 600, "dpr": 2}, "scroll": {"y": 0, "max": 100},
            "headings": [{"level": 1, "text": "Hello"}],
            "interactive": [{"tag": "button", "text": "Go", "selector": "#go", "in_view": True},
                            {"tag": "a", "text": "Far", "selector": None, "in_view": False,
                             "disabled": True}],
            "interactive_total": 2, "forms": [], "iframes": 0, "text": "Hello Go Far",
            "text_length": 12}
    out = format_outline(page)
    assert "#go" in out and "Hello" in out and "no unique selector" in out


def test_cli_parsing():
    args = build_parser().parse_args(["run", "demo.form", "-p", "name=Ada Lovelace", "-p", "size=l",
                                      "--temp", "--json"])
    assert args.task == "demo.form" and args.temp and args.json
    assert _parse_params(args.param) == {"name": "Ada Lovelace", "size": "l"}
    with pytest.raises(SystemExit):
        _parse_params(["novalue"])
