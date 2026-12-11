"""Sample flow: the httpbin.org practice form (https://httpbin.org/forms/post).

httpbin is a public request-echo service: "submitting" it orders nothing -- the
server just echoes the posted fields back as JSON. Uses obviously fake data.

Shows: filling text / tel / email fields with real keystrokes, radio buttons
and checkboxes, a ``<input type=time>`` via ``set_value``, verifying what the
page holds before committing, and the **dry-run convention**: anything that
commits (submit / purchase / post) sits behind ``submit=False`` by default.

    python -m browser_engine run httpbin.pizza_form --temp                 # fill + verify only
    python -m browser_engine run httpbin.pizza_form --temp -p submit=true  # also submit + read the echo
"""
from __future__ import annotations

import json

from browser_engine import Element, task

FORM_URL = "https://httpbin.org/forms/post"


class HttpbinEl(Element):
    """Elements on httpbin.org."""


CUSTNAME_ELE = HttpbinEl("CUSTNAME_ELE", "input[name='custname']")
CUSTTEL_ELE = HttpbinEl("CUSTTEL_ELE", "input[name='custtel']")
CUSTEMAIL_ELE = HttpbinEl("CUSTEMAIL_ELE", "input[name='custemail']")
DELIVERY_ELE = HttpbinEl("DELIVERY_ELE", "input[name='delivery']")
COMMENTS_ELE = HttpbinEl("COMMENTS_ELE", "textarea[name='comments']")
SUBMIT_ELE = HttpbinEl("SUBMIT_ELE", "form button")
# Chrome shows a JSON response inside <pre> (plus its own "pretty-print" toggle)
ECHO_ELE = HttpbinEl("ECHO_ELE", js="document.querySelector('pre') || document.body",
                     require_visible=False)

SIZES = ("small", "medium", "large")
TOPPINGS = ("bacon", "cheese", "onion", "mushroom")


def _size_ele(size: str) -> Element:
    return HttpbinEl(f"SIZE_{size.upper()}_ELE", f"input[name='size'][value='{size}']",
                     register=False)


def _topping_ele(topping: str) -> Element:
    return HttpbinEl(f"TOPPING_{topping.upper()}_ELE",
                     f"input[name='topping'][value='{topping}']", register=False)


@task("httpbin.pizza_form",
      description="Fill httpbin's practice order form (submit=true to post it to the echo server)")
def pizza_form(b, name: str = "Test Customer", phone: str = "555-0100",
               email: str = "test.customer@example.com", size: str = "medium",
               toppings: str = "cheese,mushroom", delivery: str = "18:30",
               comments: str = "Leave it at the door.", submit: bool = False) -> dict:
    size = size.lower().strip()
    wanted = [t.strip().lower() for t in toppings.split(",") if t.strip()]
    if size not in SIZES:
        return {"ok": False, "reason": "bad_size", "choices": SIZES}
    unknown = [t for t in wanted if t not in TOPPINGS]
    if unknown:
        return {"ok": False, "reason": "bad_topping", "unknown": unknown, "choices": TOPPINGS}

    if not b.goto(FORM_URL, ready=CUSTNAME_ELE):
        return {"ok": False, "reason": "form_not_loaded"}

    # Text fields: real clicks + keystrokes; fill() verifies the field's value.
    for target, value in ((CUSTNAME_ELE, name), (CUSTTEL_ELE, phone),
                          (CUSTEMAIL_ELE, email), (COMMENTS_ELE, comments)):
        if not b.fill(target, value):
            return {"ok": False, "reason": "fill_failed", "field": target.name,
                    "has": b.value(target)}
    if not b.set_checked(_size_ele(size), True):
        return {"ok": False, "reason": "size_not_selected", "size": size}
    for topping in TOPPINGS:
        if not b.set_checked(_topping_ele(topping), topping in wanted):
            return {"ok": False, "reason": "topping_not_set", "topping": topping}
    # Typed time entry depends on the OS locale (12h/24h) -- set it directly.
    if b.set_value(DELIVERY_ELE, delivery) != delivery:
        return {"ok": False, "reason": "delivery_not_set", "has": b.value(DELIVERY_ELE)}

    filled = {"custname": b.value(CUSTNAME_ELE), "custtel": b.value(CUSTTEL_ELE),
              "custemail": b.value(CUSTEMAIL_ELE), "size": size,
              "topping": [t for t in TOPPINGS if b.attr(_topping_ele(t), "checked")],
              "delivery": b.value(DELIVERY_ELE), "comments": b.value(COMMENTS_ELE)}
    if not submit:
        return {"ok": True, "submitted": False, "filled": filled,
                "note": "dry run -- pass submit=true to post the form"}

    with b.expect_navigation(timeout=30) as nav:
        b.touch(SUBMIT_ELE)
    if not nav:
        return {"ok": False, "reason": "submit_failed", "filled": filled}
    try:
        echo = json.loads(b.text(ECHO_ELE) or "")
    except ValueError:
        return {"ok": False, "reason": "echo_not_json", "page": (b.text() or "")[:300]}
    form = echo.get("form", {})
    mismatched = [k for k in ("custname", "custtel", "custemail", "size", "delivery", "comments")
                  if form.get(k) != filled[k]]
    if mismatched:
        return {"ok": False, "reason": "echo_mismatch", "fields": mismatched, "echo": form}
    return {"ok": True, "submitted": True, "echo": form}
