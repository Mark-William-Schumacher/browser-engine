"""Shared match-result plumbing.

``Matches`` is the common base for :class:`browser_engine.templates.TemplateMatches`
and :class:`browser_engine.elements.ElementMatches`. It owns the *query surface*
-- ``has`` / ``without`` / ``hasAll`` / ``hasAny`` / ``found`` / ``foundNames`` /
``m[X]`` -- so every result object reads the same regardless of what was
matched. Subclasses only add type-specific accessors (a template's captured
``frame``, an element's CSS rect via ``raw`` / ``rect``).

The value stored per key (``m[X]``) is a **frame ``[x, y]`` point** (or
``None``) for every subclass -- frame px = device pixels of the page viewport
(``CSS px * devicePixelRatio``), the pixel grid of ``Browser.capture_frame()``.
That is what :meth:`Browser.touch` consumes. The untranslated backend output (an
element's CSS rect, or the same point for a template) is kept alongside and
reachable with :meth:`Matches.raw`.

Keys are resolved with ``getattr(target, "name", target)``, so a ``Template``, an
``Element``, or a bare string key all work everywhere.
"""
from __future__ import annotations

from typing import Any


class MatchQuery:
    """Chainable predicate over a :class:`Matches` result.

    ``not`` is reserved, so the negation method is ``without``::

        if m.has(SIGN_IN_ELE).without(SPINNER_ELE):
            ...

    ``__bool__`` evaluates the accumulated result, so it drops straight into an
    ``if``.
    """

    def __init__(self, matches: "Matches"):
        self._matches = matches
        self._ok = True

    def has(self, target) -> "MatchQuery":
        self._ok = self._ok and self._matches.found(target)
        return self

    def without(self, target) -> "MatchQuery":
        self._ok = self._ok and not self._matches.found(target)
        return self

    def hasAll(self, *targets) -> "MatchQuery":
        self._ok = self._ok and all(self._matches.found(t) for t in targets)
        return self

    def hasAny(self, *targets) -> "MatchQuery":
        self._ok = self._ok and any(self._matches.found(t) for t in targets)
        return self

    def __bool__(self) -> bool:
        return self._ok


class Matches:
    """Name -> frame ``[x, y]`` (in ``_hits``), plus the untranslated backend
    output per key (in ``_raw``). Shared by ``TemplateMatches`` and
    ``ElementMatches``; also the container returned by ``Browser.match`` for a
    mixed template + element call.

    Fluent querying (see :class:`MatchQuery`)::

        if m.has(ACCOUNT_ELE).without(SIGN_IN_ELE):
            b.touch(m[ACCOUNT_ELE])

        if m.hasAll(A, B).without(C): ...
        if m.hasAny(A, B): ...
        print(m.foundNames())
    """

    def __init__(self, hits: dict[str, Any] | None = None,
                 raw: dict[str, Any] | None = None):
        self._hits: dict[str, list | None] = dict(hits or {})
        self._raw: dict[str, Any] = dict(raw or {})

    @staticmethod
    def _key(target) -> str:
        return getattr(target, "name", target)

    def set(self, target, point, *, raw: Any = None) -> "Matches":
        """Record ``point`` (frame ``[x, y]`` or ``None``) for ``target``.
        ``raw`` keeps the backend's own result (an element rect); it defaults to
        ``point`` when not given."""
        key = self._key(target)
        self._hits[key] = point
        self._raw[key] = point if raw is None else raw
        return self

    def get(self, target) -> list | None:
        return self._hits.get(self._key(target))

    def raw(self, target) -> Any:
        """The untranslated backend result for ``target`` -- an element's CSS-px
        rect (``x,y,w,h,cx,cy,visible``), or a template's frame point."""
        return self._raw.get(self._key(target))

    def found(self, target) -> bool:
        return self._hits.get(self._key(target)) is not None

    # -- fluent query entry points --
    def has(self, target) -> MatchQuery:
        return MatchQuery(self).has(target)

    def without(self, target) -> MatchQuery:
        return MatchQuery(self).without(target)

    def hasAll(self, *targets) -> MatchQuery:
        return MatchQuery(self).hasAll(*targets)

    def hasAny(self, *targets) -> MatchQuery:
        return MatchQuery(self).hasAny(*targets)

    # -- plain boolean helpers --
    def any(self, *targets) -> bool:
        targets = targets or tuple(self._hits.keys())
        return any(self.found(t) for t in targets)

    def all(self, *targets) -> bool:
        targets = targets or tuple(self._hits.keys())
        return all(self.found(t) for t in targets)

    def foundNames(self) -> list[str]:
        return [k for k, v in self._hits.items() if v is not None]

    found_names = foundNames

    def asDict(self) -> dict[str, list | None]:
        return dict(self._hits)

    as_dict = asDict

    def __getitem__(self, target) -> list | None:
        return self._hits.get(self._key(target))

    def __contains__(self, target) -> bool:
        return self.found(target)

    def __repr__(self) -> str:
        return "\n".join(["{", *(f"  {k}: {v}" for k, v in self._hits.items()), "}"])
