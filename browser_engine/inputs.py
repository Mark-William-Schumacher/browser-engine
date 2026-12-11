"""Input backends -- how a click / keystroke / wheel notch reaches the page.

Every backend takes **viewport CSS px** (the space ``getBoundingClientRect``
returns), so ``Browser`` resolves a target once and hands the point over.

``input_method="cdp"`` (default, every OS) -- :class:`CdpInput`
    ``Input.dispatchMouseEvent`` / ``Input.dispatchKeyEvent`` over the tab's
    DevTools socket. Events are ``isTrusted: true``, need no OS permissions,
    work with the window in the background / covered / headless, and never move
    your real mouse. Caveat: they are synthesised inside Chrome, so a few
    low-level properties differ from hardware input (e.g. ``screenX`` mirrors
    ``clientX``). No CDP domain is enabled to send them.

``input_method="os"`` (macOS) -- :class:`MacOSInput`
    Real OS-level events via Quartz ``CGEventPost`` -- the macOS port of the
    Windows engine's ``"cursor"`` mode (``SetCursorPos`` + ``SendInput``).
    Indistinguishable from hardware input, but it moves the real cursor, needs
    the Chrome window frontmost and visible, and needs **Accessibility**
    permission for the app running Python (System Settings -> Privacy &
    Security -> Accessibility). Requires ``pyobjc-framework-Quartz``.

Windows-engine names are accepted: ``"post"`` -> ``"cdp"`` (background input,
no focus steal), ``"cursor"`` -> ``"os"``.
"""
from __future__ import annotations

import ctypes
import json
import logging
import random
import subprocess
import sys
import time
from typing import TYPE_CHECKING

from browser_engine import keys as K

if TYPE_CHECKING:
    from browser_engine.browser import Browser

log = logging.getLogger("browser_engine.inputs")

_ALIASES = {"cdp": "cdp", "post": "cdp", "background": "cdp",
            "os": "os", "cursor": "os", "quartz": "os", "native": "os"}


class InputUnavailable(RuntimeError):
    """The requested input backend can't run here (wrong OS / missing package)."""


class InputPermissionError(InputUnavailable):
    """macOS refused to let this process post input events (Accessibility)."""


def normalise_method(method: str | None) -> str:
    name = _ALIASES.get((method or "cdp").strip().lower())
    if name is None:
        raise ValueError(f"unknown input_method {method!r} -- use 'cdp' or 'os'")
    return name


def make_input(method: str | None, browser: "Browser") -> "InputBackend":
    name = normalise_method(method)
    if name == "os":
        if sys.platform == "darwin":
            return MacOSInput(browser)
        raise InputUnavailable(
            "input_method='os' is implemented for macOS only (Quartz). Use "
            "input_method='cdp' here -- or the original Windows engine for "
            "SendInput/PostMessage input.")
    return CdpInput(browser)


_BUTTON_MASK = {"none": 0, "left": 1, "right": 2, "middle": 4, "back": 8, "forward": 16}


class InputBackend:
    """Common surface. Coordinates are viewport CSS px."""

    name = "base"
    needs_window = False      # True -> must be a visible, frontmost window

    # Typing cadence (seconds between characters, + uniform jitter).
    TYPE_DELAY = 0.035
    TYPE_JITTER = 0.035

    def __init__(self, browser: "Browser"):
        self.browser = browser
        self.pos: tuple[float, float] | None = None   # last pointer position (CSS px)

    def reset(self) -> None:
        """Forget cached state (called after the browser re-attaches a tab)."""
        self.pos = None

    def prepare(self) -> None:
        """Called before every action (the OS backend focuses + maps here)."""

    # mouse
    def move(self, x: float, y: float, *, steps: int | None = None) -> None:
        raise NotImplementedError

    def click(self, x: float, y: float, *, button: str = "left",
              click_count: int = 1, modifiers: int = 0) -> None:
        raise NotImplementedError

    def wheel(self, x: float, y: float, delta_y: float, *, delta_x: float = 0.0,
              steps: int = 1) -> None:
        raise NotImplementedError

    # keyboard
    def key_down(self, kd: K.KeyDef, *, modifiers: int = 0,
                 commands: list[str] | None = None) -> None:
        raise NotImplementedError

    def key_up(self, kd: K.KeyDef, *, modifiers: int = 0) -> None:
        raise NotImplementedError

    def press(self, kd: K.KeyDef, *, modifiers: int = 0,
              commands: list[str] | None = None, hold: float = 0.03) -> None:
        if kd.shift:
            modifiers |= K.SHIFT
        self.key_down(kd, modifiers=modifiers, commands=commands)
        if hold:
            time.sleep(hold)
        self.key_up(kd, modifiers=modifiers)

    def insert_text(self, text: str) -> None:
        raise NotImplementedError

    def type_text(self, text: str, *, delay: float | None = None,
                  jitter: float | None = None) -> None:
        """Type ``text`` one key at a time (US layout); characters with no key
        on that layout (emoji, accents) go through :meth:`insert_text`."""
        delay = self.TYPE_DELAY if delay is None else delay
        jitter = self.TYPE_JITTER if jitter is None else jitter
        for ch in text:
            kd = K.char_key(ch)
            if kd is None:
                self.insert_text(ch)
            else:
                self.press(kd, hold=0.01)
            if delay or jitter:
                time.sleep(max(0.0, delay + random.uniform(0, jitter)))


# ── CDP backend ──────────────────────────────────────────────────────────────

class CdpInput(InputBackend):
    """``Input.dispatch*Event`` on the tab's DevTools socket (trusted events)."""

    name = "cdp"
    MOVE_STEPS = 6            # interpolated mousemoves from the last position
    MOVE_STEP_DELAY = 0.006
    PRESS_DELAY = 0.045       # mousedown -> mouseup
    CLICK_GAP = 0.07          # between the clicks of a double/triple click

    def _mouse(self, type_: str, x: float, y: float, **params) -> None:
        self.browser.dom.send("Input.dispatchMouseEvent",
                              {"type": type_, "x": float(x), "y": float(y), **params})

    def move(self, x: float, y: float, *, steps: int | None = None) -> None:
        start = self.pos
        n = 1 if start is None else max(1, self.MOVE_STEPS if steps is None else steps)
        for i in range(1, n + 1):
            if start is None:
                px, py = x, y
            else:
                t = i / n
                ease = t * t * (3 - 2 * t)             # smoothstep
                px = start[0] + (x - start[0]) * ease
                py = start[1] + (y - start[1]) * ease
            self._mouse("mouseMoved", px, py, button="none", buttons=0)
            if i < n and self.MOVE_STEP_DELAY:
                time.sleep(self.MOVE_STEP_DELAY)
        self.pos = (float(x), float(y))

    def click(self, x: float, y: float, *, button: str = "left",
              click_count: int = 1, modifiers: int = 0) -> None:
        if button not in _BUTTON_MASK or button == "none":
            raise ValueError(f"bad mouse button {button!r}")
        self.move(x, y)
        mask = _BUTTON_MASK[button]
        for n in range(1, max(1, click_count) + 1):
            self._mouse("mousePressed", x, y, button=button, buttons=mask,
                        clickCount=n, modifiers=modifiers)
            time.sleep(self.PRESS_DELAY)
            self._mouse("mouseReleased", x, y, button=button, buttons=0,
                        clickCount=n, modifiers=modifiers)
            if n < click_count:
                time.sleep(self.CLICK_GAP)

    def wheel(self, x: float, y: float, delta_y: float, *, delta_x: float = 0.0,
              steps: int = 1) -> None:
        self.move(x, y, steps=2)
        steps = max(1, int(steps))
        for i in range(steps):
            self._mouse("mouseWheel", x, y, deltaX=float(delta_x) / steps,
                        deltaY=float(delta_y) / steps)
            if i + 1 < steps:
                time.sleep(0.016)

    def key_down(self, kd: K.KeyDef, *, modifiers: int = 0,
                 commands: list[str] | None = None) -> None:
        # A shortcut (Ctrl/Cmd/Alt held) must not also type its character.
        text = "" if modifiers & (K.CTRL | K.META | K.ALT) else kd.text
        params = {
            "type": "keyDown" if text else "rawKeyDown",
            "modifiers": modifiers,
            "windowsVirtualKeyCode": kd.key_code,
            "nativeVirtualKeyCode": kd.key_code,
            "code": kd.code, "key": kd.key,
            "text": text, "unmodifiedText": text,
            "location": kd.location,
        }
        if commands:
            params["commands"] = list(commands)
        self.browser.dom.send("Input.dispatchKeyEvent", params)

    def key_up(self, kd: K.KeyDef, *, modifiers: int = 0) -> None:
        self.browser.dom.send("Input.dispatchKeyEvent", {
            "type": "keyUp", "modifiers": modifiers,
            "windowsVirtualKeyCode": kd.key_code,
            "nativeVirtualKeyCode": kd.key_code,
            "code": kd.code, "key": kd.key, "location": kd.location,
        })

    def insert_text(self, text: str) -> None:
        self.browser.dom.send("Input.insertText", {"text": text})


# ── macOS backend (Quartz CGEvent) ───────────────────────────────────────────
# NOTE: written for macOS and verified only by its own self-test there --
# run `python -m browser_engine doctor --headed --input os` on the Mac.

_AX_LIB = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"


def accessibility_trusted() -> bool | None:
    """macOS: may this process post input events? (``AXIsProcessTrusted``).
    ``None`` off macOS or if it can't be determined."""
    if sys.platform != "darwin":
        return None
    try:
        lib = ctypes.cdll.LoadLibrary(_AX_LIB)
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception:  # noqa: BLE001
        return None


ACCESSIBILITY_HELP = (
    "macOS blocked synthetic input: grant Accessibility to the app that runs "
    "Python (Terminal / iTerm / VS Code / PyCharm / Claude): System Settings -> "
    "Privacy & Security -> Accessibility -> enable it (add it with '+' if it's "
    "not listed), then fully quit and reopen that app. Or use input_method='cdp'."
)

# kCGEventFlagMask* for the Quartz modifier flags
_QZ_SHIFT, _QZ_CTRL, _QZ_ALT, _QZ_CMD = 0x20000, 0x40000, 0x80000, 0x100000


def _quartz_flags(modifiers: int) -> int:
    flags = 0
    if modifiers & K.SHIFT:
        flags |= _QZ_SHIFT
    if modifiers & K.CTRL:
        flags |= _QZ_CTRL
    if modifiers & K.ALT:
        flags |= _QZ_ALT
    if modifiers & K.META:
        flags |= _QZ_CMD
    return flags


# JS: record the last real mousemove (client + screen coords) for calibration.
_MOVE_PROBE_JS = (
    "(function(){if(!window.__beMoveProbe){window.__beMoveProbe=true;"
    "window.addEventListener('mousemove',function(e){window.__beLastMove="
    "{x:e.clientX,y:e.clientY,sx:e.screenX,sy:e.screenY,t:Date.now()};},true);}"
    "window.__beLastMove=null;return true;})()"
)


class MacOSInput(InputBackend):
    """Real OS-level input on macOS through Quartz ``CGEventPost``.

    CSS px -> screen points is a linear map per axis (``screen = a*css + b``).
    It is *estimated* from the window bounds (CDP ``Browser.getWindowForTarget``)
    and then *calibrated*: the cursor is moved to two points and the page's own
    ``mousemove`` ``clientX/clientY`` tell us where it really landed -- so zoom,
    Retina scale, the toolbar height and window position are all absorbed. The
    map is re-measured whenever the window bounds / viewport / zoom change.
    """

    name = "os"
    needs_window = True
    MOVE_STEPS = 8
    MOVE_STEP_DELAY = 0.01
    PRESS_DELAY = 0.05
    CLICK_GAP = 0.08
    SETTLE = 0.05

    def __init__(self, browser: "Browser"):
        super().__init__(browser)
        try:
            import Quartz  # type: ignore[import-not-found]
        except ImportError as exc:
            raise InputUnavailable(
                "input_method='os' needs pyobjc: pip install "
                "pyobjc-framework-Quartz pyobjc-framework-Cocoa") from exc
        self.Q = Quartz
        self._map: tuple[float, float, float, float] | None = None  # ax, bx, ay, by
        self._map_sig: tuple | None = None
        self.calibration: dict | None = None
        self.invert_wheel = False

    # -- readiness -------------------------------------------------------------

    def reset(self) -> None:
        super().reset()
        self._map = None
        self._map_sig = None

    def prepare(self) -> None:
        trusted = accessibility_trusted()
        if trusted is False:
            raise InputPermissionError(ACCESSIBILITY_HELP)
        self.browser.bring_to_front()
        self._ensure_map()

    def _signature(self) -> tuple:
        b = self.browser.window_bounds()
        vp = self.browser.dom.viewport()
        return (b["left"], b["top"], b["width"], b["height"],
                vp["w"], vp["h"], round(float(vp["dpr"]), 4))

    def _estimate(self, sig: tuple) -> tuple[float, float, float, float]:
        left, top, width, height, vw, vh, _dpr = sig
        zoom = (width / vw) if vw else 1.0          # macOS windows have no side frame
        viewport_top = top + height - vh * zoom      # web viewport sits at the bottom
        return zoom, float(left), zoom, float(viewport_top)

    def _ensure_map(self) -> None:
        sig = self._signature()
        if self._map is not None and sig == self._map_sig:
            return
        self._map = self._estimate(sig)
        self._map_sig = sig
        try:
            self.calibrate()
        except Exception as exc:  # noqa: BLE001 - fall back to the estimate
            log.warning("os input: calibration failed (%s) -- using the window-"
                        "bounds estimate %s", exc, self._map)

    def calibrate(self) -> dict:
        """Measure the CSS->screen map with two real cursor moves. Returns the
        calibration record (also kept on ``self.calibration``)."""
        dom = self.browser.dom
        vp = dom.viewport()
        pts = [(vp["w"] * 0.3, vp["h"] * 0.35), (vp["w"] * 0.7, vp["h"] * 0.75)]
        dom.evaluate(_MOVE_PROBE_JS)
        seen = []
        for cx, cy in pts:
            sx, sy = self._to_screen(cx, cy)
            dom.evaluate("window.__beLastMove=null")
            self._post_move(sx, sy)
            got = None
            deadline = time.monotonic() + 0.8
            while time.monotonic() < deadline:
                got = dom.evaluate("window.__beLastMove")
                if got:
                    break
                time.sleep(0.03)
            if not got:
                raise RuntimeError(
                    f"no mousemove reached the page at screen ({sx:.0f},{sy:.0f}) -- "
                    "is the Chrome window frontmost and uncovered?")
            seen.append(((sx, sy), (float(got["x"]), float(got["y"]))))
        (s1, c1), (s2, c2) = seen
        ax = (s2[0] - s1[0]) / (c2[0] - c1[0]) if c2[0] != c1[0] else self._map[0]
        ay = (s2[1] - s1[1]) / (c2[1] - c1[1]) if c2[1] != c1[1] else self._map[2]
        bx, by = s1[0] - ax * c1[0], s1[1] - ay * c1[1]
        est = self._map
        self._map = (ax, bx, ay, by)
        self.pos = (c2[0], c2[1])
        self.calibration = {"estimate": est, "measured": self._map, "samples": seen}
        log.info("os input calibrated: screen = %.4f*x%+.1f, %.4f*y%+.1f "
                 "(estimate was %.4f*x%+.1f, %.4f*y%+.1f)",
                 ax, bx, ay, by, *est)
        return self.calibration

    def _to_screen(self, x: float, y: float) -> tuple[float, float]:
        ax, bx, ay, by = self._map or self._estimate(self._signature())
        return ax * x + bx, ay * y + by

    to_screen = _to_screen

    # -- posting -----------------------------------------------------------------

    def _post(self, event) -> None:
        self.Q.CGEventPost(self.Q.kCGHIDEventTap, event)

    def _post_move(self, sx: float, sy: float) -> None:
        Q = self.Q
        ev = Q.CGEventCreateMouseEvent(None, Q.kCGEventMouseMoved, (sx, sy),
                                       Q.kCGMouseButtonLeft)
        self._post(ev)

    def move(self, x: float, y: float, *, steps: int | None = None) -> None:
        tx, ty = self._to_screen(x, y)
        start = self.pos
        n = 1 if start is None else max(1, self.MOVE_STEPS if steps is None else steps)
        sx0, sy0 = self._to_screen(*start) if start else (tx, ty)
        for i in range(1, n + 1):
            t = i / n
            ease = t * t * (3 - 2 * t)
            self._post_move(sx0 + (tx - sx0) * ease, sy0 + (ty - sy0) * ease)
            if i < n:
                time.sleep(self.MOVE_STEP_DELAY)
        self.pos = (float(x), float(y))
        time.sleep(self.SETTLE)

    def click(self, x: float, y: float, *, button: str = "left",
              click_count: int = 1, modifiers: int = 0) -> None:
        Q = self.Q
        kinds = {
            "left": (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGMouseButtonLeft),
            "right": (Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp, Q.kCGMouseButtonRight),
            "middle": (Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp, Q.kCGMouseButtonCenter),
        }
        if button not in kinds:
            raise ValueError(f"bad mouse button {button!r}")
        down_t, up_t, btn = kinds[button]
        self.move(x, y)
        sx, sy = self._to_screen(x, y)
        flags = _quartz_flags(modifiers)
        for n in range(1, max(1, click_count) + 1):
            for etype in (down_t, up_t):
                ev = Q.CGEventCreateMouseEvent(None, etype, (sx, sy), btn)
                Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, n)
                if flags:
                    Q.CGEventSetFlags(ev, flags)
                self._post(ev)
                if etype == down_t:
                    time.sleep(self.PRESS_DELAY)
            if n < click_count:
                time.sleep(self.CLICK_GAP)

    def wheel(self, x: float, y: float, delta_y: float, *, delta_x: float = 0.0,
              steps: int = 1) -> None:
        Q = self.Q
        self.move(x, y, steps=2)
        steps = max(1, int(steps))
        sign = -1 if not self.invert_wheel else 1      # Quartz: positive = scroll up
        for i in range(steps):
            dy = int(round(sign * float(delta_y) / steps))
            dx = int(round(sign * float(delta_x) / steps))
            if dx:
                ev = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitPixel, 2, dy, dx)
            else:
                ev = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitPixel, 1, dy)
            self._post(ev)
            time.sleep(0.016)

    def _key_event(self, kd: K.KeyDef, down: bool, modifiers: int) -> None:
        Q = self.Q
        code = kd.mac_key_code if kd.mac_key_code is not None else 0
        ev = Q.CGEventCreateKeyboardEvent(None, code, down)
        flags = _quartz_flags(modifiers)
        if flags:
            Q.CGEventSetFlags(ev, flags)
        # Printable keys also carry their character, so a non-US keyboard layout
        # still types what was asked (the keycode alone is layout-dependent).
        # Skipped for shortcuts (Cmd/Ctrl/Alt held) and Enter/Tab.
        if (kd.text and kd.key not in ("Enter", "Tab")
                and not modifiers & (K.CTRL | K.META | K.ALT)):
            Q.CGEventKeyboardSetUnicodeString(ev, len(kd.text.encode("utf-16-le")) // 2,
                                              kd.text)
        self._post(ev)

    def key_down(self, kd: K.KeyDef, *, modifiers: int = 0,
                 commands: list[str] | None = None) -> None:
        self._key_event(kd, True, modifiers)

    def key_up(self, kd: K.KeyDef, *, modifiers: int = 0) -> None:
        self._key_event(kd, False, modifiers)

    def insert_text(self, text: str) -> None:
        """Characters with no US key: posted as unicode keystrokes."""
        Q = self.Q
        for ch in text:
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(None, 0, down)
                Q.CGEventKeyboardSetUnicodeString(
                    ev, len(ch.encode("utf-16-le")) // 2, ch)
                self._post(ev)
            time.sleep(0.01)


# ── macOS app activation (used by Browser.bring_to_front) ────────────────────

def activate_pid_macos(pid: int) -> bool:
    """Bring the app with ``pid`` to the front. NSRunningApplication first, then
    a System Events AppleScript fallback (needs Accessibility/Automation).
    Returns whether a method reported success."""
    if sys.platform != "darwin" or not pid:
        return False
    try:
        import AppKit  # type: ignore[import-not-found]
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            opts = getattr(AppKit, "NSApplicationActivateIgnoringOtherApps", 1 << 1)
            if app.activateWithOptions_(opts):
                return True
    except Exception as exc:  # noqa: BLE001
        log.debug("NSRunningApplication activate failed: %s", exc)
    script = ('tell application "System Events" to set frontmost of '
              f'(first process whose unix id is {int(pid)}) to true')
    try:
        done = subprocess.run(["osascript", "-e", script], capture_output=True,
                              text=True, timeout=5)
        if done.returncode == 0:
            return True
        log.debug("osascript activate failed: %s", done.stderr.strip())
    except Exception as exc:  # noqa: BLE001
        log.debug("osascript activate failed: %s", exc)
    return False


def describe_backend(backend: InputBackend) -> str:
    extra = ""
    if isinstance(backend, MacOSInput) and backend.calibration:
        extra = " calibration=" + json.dumps(
            {k: v for k, v in backend.calibration.items() if k != "samples"})
    return f"{backend.name}{extra}"
