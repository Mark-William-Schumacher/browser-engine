"""Key definitions shared by the input backends.

Every key the engine can press is a :class:`KeyDef` -- the DOM ``key`` / ``code``,
the legacy ``keyCode`` (Windows virtual-key code, which is what CDP's
``windowsVirtualKeyCode`` wants on every OS), the text it types, whether it
needs Shift, and the macOS virtual keycode (``kVK_*``, US layout) for the
Quartz backend.

``key_def()`` accepts a key name (``"Enter"``, ``"Tab"``, ``"ArrowDown"``,
``"Esc"``...), a single character (``"a"``, ``"A"``, ``"@"``) or a Windows VK int
-- so flows ported from the Windows engine can keep ``press(VK_TAB)``::

    from browser_engine.keys import VK_TAB, VK_RETURN
    b.press(VK_TAB)          # == b.press("Tab")
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, replace

# CDP Input.dispatch*Event ``modifiers`` bit field.
ALT, CTRL, META, SHIFT = 1, 2, 4, 8

IS_MAC = sys.platform == "darwin"
# The platform's "command" modifier: Cmd on macOS, Ctrl elsewhere.
PRIMARY = META if IS_MAC else CTRL


@dataclass(frozen=True)
class KeyDef:
    key: str                     # KeyboardEvent.key   ("a", "A", "Enter")
    code: str                    # KeyboardEvent.code  ("KeyA", "Enter")
    key_code: int                # keyCode / windowsVirtualKeyCode
    text: str = ""               # character typed ("" for non-printing keys)
    shift: bool = False          # needs Shift held to produce ``key``
    mac_key_code: int | None = None   # kVK_* (US layout) for the macOS backend
    location: int = 0            # 1 = left modifier, 2 = right, 3 = numpad


# ── Windows virtual-key constants (for code ported from the Windows engine) ──
VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12          # Alt
VK_PAUSE = 0x13
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21         # PageUp
VK_NEXT = 0x22          # PageDown
VK_END = 0x23
VK_HOME = 0x24
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_INSERT = 0x2D
VK_DELETE = 0x2E
VK_LWIN = 0x5B          # Meta / Cmd
VK_F1, VK_F2, VK_F3, VK_F4, VK_F5, VK_F6 = range(0x70, 0x76)
VK_F7, VK_F8, VK_F9, VK_F10, VK_F11, VK_F12 = range(0x76, 0x7C)

# ── named (non-printing / special) keys ──────────────────────────────────────
_NAMED: dict[str, KeyDef] = {
    "Enter": KeyDef("Enter", "Enter", VK_RETURN, "\r", mac_key_code=36),
    "Tab": KeyDef("Tab", "Tab", VK_TAB, mac_key_code=48),
    "Backspace": KeyDef("Backspace", "Backspace", VK_BACK, mac_key_code=51),
    "Delete": KeyDef("Delete", "Delete", VK_DELETE, mac_key_code=117),
    "Escape": KeyDef("Escape", "Escape", VK_ESCAPE, mac_key_code=53),
    "Space": KeyDef(" ", "Space", VK_SPACE, " ", mac_key_code=49),
    "ArrowLeft": KeyDef("ArrowLeft", "ArrowLeft", VK_LEFT, mac_key_code=123),
    "ArrowRight": KeyDef("ArrowRight", "ArrowRight", VK_RIGHT, mac_key_code=124),
    "ArrowDown": KeyDef("ArrowDown", "ArrowDown", VK_DOWN, mac_key_code=125),
    "ArrowUp": KeyDef("ArrowUp", "ArrowUp", VK_UP, mac_key_code=126),
    "Home": KeyDef("Home", "Home", VK_HOME, mac_key_code=115),
    "End": KeyDef("End", "End", VK_END, mac_key_code=119),
    "PageUp": KeyDef("PageUp", "PageUp", VK_PRIOR, mac_key_code=116),
    "PageDown": KeyDef("PageDown", "PageDown", VK_NEXT, mac_key_code=121),
    "Insert": KeyDef("Insert", "Insert", VK_INSERT, mac_key_code=114),
    "Shift": KeyDef("Shift", "ShiftLeft", VK_SHIFT, mac_key_code=56, location=1),
    "Control": KeyDef("Control", "ControlLeft", VK_CONTROL, mac_key_code=59, location=1),
    "Alt": KeyDef("Alt", "AltLeft", VK_MENU, mac_key_code=58, location=1),
    "Meta": KeyDef("Meta", "MetaLeft", VK_LWIN, mac_key_code=55, location=1),
}
_MAC_F = {1: 122, 2: 120, 3: 99, 4: 118, 5: 96, 6: 97, 7: 98, 8: 100,
          9: 101, 10: 109, 11: 103, 12: 111}
for _n in range(1, 13):
    _NAMED[f"F{_n}"] = KeyDef(f"F{_n}", f"F{_n}", VK_F1 + _n - 1, mac_key_code=_MAC_F[_n])

_ALIASES = {
    "return": "Enter", "enter": "Enter", "esc": "Escape", "escape": "Escape",
    "del": "Delete", "delete": "Delete", "backspace": "Backspace", "bksp": "Backspace",
    "tab": "Tab", "space": "Space", "spacebar": "Space",
    "left": "ArrowLeft", "right": "ArrowRight", "up": "ArrowUp", "down": "ArrowDown",
    "arrowleft": "ArrowLeft", "arrowright": "ArrowRight",
    "arrowup": "ArrowUp", "arrowdown": "ArrowDown",
    "home": "Home", "end": "End", "pageup": "PageUp", "pagedown": "PageDown",
    "pgup": "PageUp", "pgdn": "PageDown", "insert": "Insert",
    "shift": "Shift", "ctrl": "Control", "control": "Control",
    "alt": "Alt", "option": "Alt", "opt": "Alt",
    "meta": "Meta", "cmd": "Meta", "command": "Meta", "win": "Meta", "super": "Meta",
}

# ── printable characters (US layout) ─────────────────────────────────────────
_MAC_LETTER = {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
               "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
               "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37,
               "j": 38, "k": 40, "n": 45, "m": 46}
_MAC_DIGIT = {"1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25,
              "7": 26, "8": 28, "0": 29}
# char -> (code, keyCode, mac kVK, shifted char)
_PUNCT = {
    "-": ("Minus", 189, 27, "_"), "=": ("Equal", 187, 24, "+"),
    "[": ("BracketLeft", 219, 33, "{"), "]": ("BracketRight", 221, 30, "}"),
    "\\": ("Backslash", 220, 42, "|"), ";": ("Semicolon", 186, 41, ":"),
    "'": ("Quote", 222, 39, '"'), ",": ("Comma", 188, 43, "<"),
    ".": ("Period", 190, 47, ">"), "/": ("Slash", 191, 44, "?"),
    "`": ("Backquote", 192, 50, "~"),
}
_DIGIT_SHIFTED = dict(zip("1234567890", "!@#$%^&*()"))

_CHARS: dict[str, KeyDef] = {}
for _c in "abcdefghijklmnopqrstuvwxyz":
    _vk = ord(_c.upper())
    _CHARS[_c] = KeyDef(_c, f"Key{_c.upper()}", _vk, _c, mac_key_code=_MAC_LETTER[_c])
    _CHARS[_c.upper()] = KeyDef(_c.upper(), f"Key{_c.upper()}", _vk, _c.upper(),
                                shift=True, mac_key_code=_MAC_LETTER[_c])
for _d in "0123456789":
    _CHARS[_d] = KeyDef(_d, f"Digit{_d}", ord(_d), _d, mac_key_code=_MAC_DIGIT[_d])
    _s = _DIGIT_SHIFTED[_d]
    _CHARS[_s] = KeyDef(_s, f"Digit{_d}", ord(_d), _s, shift=True, mac_key_code=_MAC_DIGIT[_d])
for _p, (_code, _vk, _mac, _shifted) in _PUNCT.items():
    _CHARS[_p] = KeyDef(_p, _code, _vk, _p, mac_key_code=_mac)
    _CHARS[_shifted] = KeyDef(_shifted, _code, _vk, _shifted, shift=True, mac_key_code=_mac)
_CHARS[" "] = _NAMED["Space"]
_CHARS["\n"] = _NAMED["Enter"]
_CHARS["\r"] = _NAMED["Enter"]
_CHARS["\t"] = _NAMED["Tab"]

_BY_VK: dict[int, KeyDef] = {}
for _kd in list(_NAMED.values()):
    _BY_VK.setdefault(_kd.key_code, _kd)
for _c in "abcdefghijklmnopqrstuvwxyz0123456789":
    _BY_VK.setdefault(_CHARS[_c].key_code, _CHARS[_c])


def char_key(ch: str) -> KeyDef | None:
    """The US-layout ``KeyDef`` that types ``ch``, or ``None`` (emoji, accents,
    other scripts -- type those with ``insert_text``)."""
    return _CHARS.get(ch)


def key_def(key: "str | int | KeyDef") -> KeyDef:
    """Resolve a key name / single character / Windows VK int to a ``KeyDef``."""
    if isinstance(key, KeyDef):
        return key
    if isinstance(key, int):
        kd = _BY_VK.get(key)
        if kd is None:
            raise ValueError(f"unknown virtual-key code {key:#x}")
        return kd
    if not isinstance(key, str) or not key:
        raise ValueError(f"bad key {key!r}")
    if key in _NAMED:
        return _NAMED[key]
    if len(key) == 1 and key in _CHARS:
        return _CHARS[key]
    alias = _ALIASES.get(key.lower())
    if alias:
        return _NAMED[alias]
    raise ValueError(f"unknown key {key!r} -- use a name like 'Enter' / 'Tab' / "
                     "'ArrowDown' / 'F5', a single character, or a VK int")


_MOD_BITS = {"Shift": SHIFT, "Control": CTRL, "Alt": ALT, "Meta": META}


def modifier_bit(key: "str | int | KeyDef") -> int:
    """CDP modifier bit for a modifier key name (0 for a non-modifier)."""
    try:
        kd = key_def(key)
    except ValueError:
        return 0
    return _MOD_BITS.get(kd.key, 0)


def modifiers_from(names) -> int:
    """``["Shift", "Cmd"]`` / ``"ctrl"`` / an int bitmask -> CDP modifier bits.
    ``"primary"`` means Cmd on macOS, Ctrl elsewhere."""
    if names is None:
        return 0
    if isinstance(names, int):
        return names
    if isinstance(names, str):
        names = [names]
    bits = 0
    for n in names:
        if isinstance(n, str) and n.lower() in ("primary", "mod", "cmdorctrl"):
            bits |= PRIMARY
        else:
            bit = modifier_bit(n)
            if not bit:
                raise ValueError(f"{n!r} is not a modifier (Shift / Ctrl / Alt / Meta)")
            bits |= bit
    return bits


def with_shift(kd: KeyDef) -> KeyDef:
    return replace(kd, shift=True)
