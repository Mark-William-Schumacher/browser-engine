"""Named DOM-element references -- the selector-side counterpart of
:class:`browser_engine.templates.Template`.

Instead of threading raw CSS selector strings through flow code, register an
``Element`` once and pass the object around::

    from browser_engine import Element, TextElement

    class ShopEl(Element): pass
    class ShopTxt(TextElement): pass

    SIGN_IN_ELE  = ShopEl("SIGN_IN_ELE",  "a[href*='login']")
    CART_ELE     = ShopEl("CART_ELE",     "[data-testid='header-cart']")
    GREETING_TXT = ShopTxt("GREETING_TXT", "Hello,", within="header")

    # blocking, efficient: ONE Runtime.evaluate per poll for the whole list
    hit = browser.wait_for_element([SIGN_IN_ELE, CART_ELE])
    if hit is SIGN_IN_ELE:
        ...

``Element`` mirrors ``Template``: hashable by ``name``, its own ``_registry`` per
subclass, ``SubClass.all()`` scoped / ``Element.all()`` global.
"""
from __future__ import annotations

import json
from typing import Iterable

from browser_engine.matching import Matches

# Default for ``require_visible`` when a bare selector string (not an Element) is
# passed to the matching helpers.
DEFAULT_REQUIRE_VISIBLE = True

# A resolved probe spec: (key, selector_or_expression, is_js, require_visible).
Spec = tuple[str, str, bool, bool]


class Element:
    """A named CSS-selector (or JS element-expression) reference.

      SIGN_IN.name            -> "SIGN_IN_ELE"
      SIGN_IN.selector        -> "a[href*='login']"   (None when js= is used)
      SIGN_IN.js              -> None | "document.querySelector('x').closest('a')"
      SIGN_IN.require_visible -> True

    ``selector`` may be a comma-separated list of fallbacks -- CSS returns the
    first element (in document order) matching any of them.

    Subclass per site to keep separate registries::

        class ShopEl(Element): pass
        ShopEl.all()     -> only that site's elements
        Element.all()    -> every element across all subclasses
    """

    _registry: dict[str, "Element"] = {}

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._registry = {}

    def __init__(self, name: str, selector: str | None = None, *,
                 js: str | None = None, require_visible: bool = True,
                 register: bool = True):
        if not selector and not js:
            raise ValueError(f"Element {name!r} needs a selector or js= expression.")
        self.name = name
        self.selector = selector
        self.js = js
        self.require_visible = require_visible
        # Register into this class and every ancestor up to (and including)
        # Element, so subclass.all() is scoped while Element.all() is global.
        # register=False: a throw-away target built per call (e.g. "the link
        # for THIS author") that shouldn't land in the registries.
        klass = type(self) if register else None
        while klass is not None and issubclass(klass, Element):
            klass._registry[name] = self
            klass = klass.__base__ if klass is not Element else None

    def spec(self) -> Spec:
        """``(key, selector_or_expr, is_js, require_visible)`` for the probe."""
        return (self.name, self.js or self.selector, self.js is not None,
                self.require_visible)

    def js_expr(self) -> str:
        """A JS expression that evaluates to this element (or ``null``)."""
        if self.js:
            return f"({self.js})"
        return f"document.querySelector({json.dumps(self.selector)})"

    def __hash__(self):
        return hash(self.name)

    def __eq__(self, other):
        return isinstance(other, Element) and other.name == self.name

    def __repr__(self):
        what = f"js={self.js!r}" if self.js else f"selector={self.selector!r}"
        return f"<{type(self).__name__} {self.name} {what}>"

    @classmethod
    def all(cls) -> list["Element"]:
        return list(cls._registry.values())

    @classmethod
    def get(cls, name: str) -> "Element | None":
        return cls._registry.get(name)


def _text_finder_js(text: str, within: str | None, ignore_case: bool,
                    visible_only: bool, exact: bool = False) -> str:
    """A JS **expression** that resolves to the tightest element whose rendered
    text contains ``text`` (or equals it, with ``exact``), or ``null``.

    ``within`` scopes the search to the subtrees of EVERY element matching that
    selector (first hit in document order wins); ``visible_only``
    reads ``innerText`` (hidden text ignored) else ``textContent``;
    ``ignore_case`` folds case on both sides.
    """
    roots = (f"document.querySelectorAll({json.dumps(within)})" if within
             else "[document.body]")
    # Both sides are whitespace-collapsed, so "Sign\n in" on the page still
    # matches "Sign in" (innerText puts newlines between block children).
    collapsed = " ".join(str(text).split())
    needle = json.dumps(collapsed.lower() if ignore_case else collapsed)
    prop = "innerText" if visible_only else "textContent"
    lc = "true" if ignore_case else "false"
    ex = "true" if exact else "false"
    return (
        "(function(){"
        f"var roots={roots};"
        f"var needle={needle};var lc={lc};var ex={ex};"
        f"function txt(el){{var t=(el&&el.{prop})||'';t=t.replace(/\\s+/g,' ').trim();"
        "return lc?t.toLowerCase():t;}"
        "function hit(el){var t=txt(el);return ex?t===needle:t.indexOf(needle)!==-1;}"
        "function has(el){return txt(el).indexOf(needle)!==-1;}"
        "function find(root){if(!root||!has(root))return null;"
        "var all=root.querySelectorAll('*');"
        "for(var i=0;i<all.length;i++){var el=all[i];"
        "if(!has(el))continue;"
        "var childHas=false;var kids=el.children;"
        "for(var j=0;j<kids.length;j++){if(has(kids[j])){childHas=true;break;}}"
        "if(!childHas&&hit(el))return el;}"
        "return hit(root)?root:null;}"
        "for(var r=0;r<roots.length;r++){var f=find(roots[r]);if(f)return f;}"
        "return null;})()"
    )


class TextElement(Element):
    """A named on-page **text** reference -- the third target type beside
    :class:`~browser_engine.templates.Template` and :class:`Element`.

    It is an ``Element`` whose ``js=`` locates the tightest node whose rendered
    text contains ``text``, so every matcher takes it unchanged -- ``match()`` /
    ``wait_for`` / ``add_dom_listener`` accept it, ``m[TX]`` is a real frame
    ``[x, y]`` you can ``touch``, and ``TextElement.all()`` / ``Element.all()``
    include it::

        class ShopTxt(TextElement): pass
        GREETING_TXT = ShopTxt("GREETING_TXT", "Hello,", within="header")

        if b.match(GREETING_TXT).has(GREETING_TXT):   # signed in
            ...

    ``within`` scopes the search, ``ignore_case`` / ``visible_only`` match
    :meth:`DomReader.has_text` (``visible_only`` reads ``innerText``).
    ``exact=True`` requires the node's whitespace-collapsed text to equal
    ``text`` (useful for buttons: "Next" vs "Next page"). ``require_visible``
    still gates the geometry result like any ``Element``.
    """

    def __init__(self, name: str, text: str, *, within: str | None = None,
                 ignore_case: bool = False, visible_only: bool = True,
                 exact: bool = False, require_visible: bool = True,
                 register: bool = True):
        self.text = text
        self.within = within
        self.ignore_case = ignore_case
        self.visible_only = visible_only
        self.exact = exact
        super().__init__(
            name,
            js=_text_finder_js(text, within, ignore_case, visible_only, exact),
            require_visible=require_visible,
            register=register,
        )

    def __repr__(self):
        scope = f" within={self.within!r}" if self.within else ""
        return f"<{type(self).__name__} {self.name} text={self.text!r}{scope}>"


class ElementMatches(Matches):
    """Result of :meth:`browser_engine.browser.Browser.match_elements` -- a
    :class:`browser_engine.matching.Matches`, so it shares the exact query
    surface (``has`` / ``without`` / ``hasAll`` / ``hasAny`` / ``found`` /
    ``foundNames`` / ``m[E]``) with ``TemplateMatches``.

    ``m[E]`` / ``m.get(E)`` -> a **frame ``[x, y]``** point (or ``None``), the
    same shape ``TemplateMatches`` gives, so ``touch`` handles both alike. The
    underlying CSS-px rect (``x,y,w,h,cx,cy,visible``) is available via
    :meth:`rect` / :meth:`Matches.raw`.
    """

    def rect(self, target: "Element | str") -> dict | None:
        """The CSS-px geometry rect (``x,y,w,h,cx,cy,visible``) for ``target``,
        or ``None`` -- the untranslated probe result behind ``m[target]``."""
        return self.raw(target)

    def visible(self, target: "Element | str") -> bool:
        rect = self.raw(target)
        return bool(rect and rect.get("visible"))


def coerce(target: "Element | str", *,
           require_visible: bool | None = None) -> Spec:
    """Normalise one target to a probe spec.

    ``Element``  -> its :meth:`Element.spec` (with ``require_visible`` overridden
                    when the caller passes one explicitly).
    ``str``      -> treated as a plain CSS selector, keyed by itself.
    """
    if isinstance(target, Element):
        key, sel, is_js, rv = target.spec()
        return (key, sel, is_js, rv if require_visible is None else require_visible)
    if isinstance(target, str):
        rv = DEFAULT_REQUIRE_VISIBLE if require_visible is None else require_visible
        return (target, target, False, rv)
    raise TypeError(f"expected an Element or a selector str, got {target!r}")


def coerce_all(targets: "Element | str | Iterable[Element | str]", *,
               require_visible: bool | None = None) -> list[Spec]:
    """Normalise one target or an iterable of targets to a list of probe specs.

    Raises ``ValueError`` on duplicate keys so an ambiguous
    ``wait_for_element`` result can't happen silently.
    """
    if isinstance(targets, (Element, str)):
        targets = [targets]
    specs = [coerce(t, require_visible=require_visible) for t in targets]
    seen: set[str] = set()
    for key, *_ in specs:
        if key in seen:
            raise ValueError(f"duplicate element key {key!r} in target list")
        seen.add(key)
    return specs


def element_js(target: "Element | str") -> str:
    """JS expression yielding the element for an ``Element`` or a CSS selector."""
    if isinstance(target, Element):
        return target.js_expr()
    if isinstance(target, str):
        return f"document.querySelector({json.dumps(target)})"
    raise TypeError(f"expected an Element or a selector str, got {target!r}")
