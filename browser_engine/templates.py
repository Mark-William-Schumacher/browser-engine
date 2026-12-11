"""Image templates + OpenCV template matching (the "OCR" side of the engine).

A :class:`Template` is a named reference to a PNG cut from a screenshot of the
page. ``Browser.match(TEMPLATE)`` grabs one CDP screenshot of the viewport
(``Browser.capture_frame()``) and runs ``cv2.matchTemplate`` against it; the
hit is a **frame** ``[x, y]`` (device px of the viewport), the same space every
other ``m[X]`` uses, so ``b.touch(m[TEMPLATE])`` clicks it.

Prefer an :class:`~browser_engine.elements.Element` (exact, zoom-proof) whenever
the thing has a usable selector; reach for a template for canvas content,
images/sprites, or cross-origin iframe content.

Template PNGs live in ``<project>/templates/`` (or any directory listed in
``$BROWSER_ENGINE_TEMPLATE_DIRS``, ``os.pathsep``-separated), named
``<fileName>.png``. **Cut them on the machine you run on** -- a template is
pixel-exact, so a Retina Mac (devicePixelRatio 2) needs its own cuts; Windows
captures will not match. ``python -m browser_engine shot --out x.png`` saves a
viewport screenshot to crop from.

OpenCV / numpy are imported lazily, so the rest of the engine works without them.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

from browser_engine.debug import project_root
from browser_engine.matching import Matches, MatchQuery  # noqa: F401 (re-export)


def template_dirs() -> list[Path]:
    """Search path for template PNGs: ``$BROWSER_ENGINE_TEMPLATE_DIRS`` entries,
    then ``<project>/templates``."""
    dirs: list[Path] = []
    env = os.environ.get("BROWSER_ENGINE_TEMPLATE_DIRS", "")
    for part in env.split(os.pathsep):
        if part.strip():
            dirs.append(Path(part.strip()).expanduser())
    dirs.append(project_root() / "templates")
    return dirs


def resolve_template_path(name: str | os.PathLike) -> str:
    """``name`` -> an existing ``.png`` path. Accepts an absolute path, a path
    relative to the CWD, or a bare file name looked up in :func:`template_dirs`.
    Returns the first-directory candidate (non-existent) when nothing matches,
    so the eventual error names a useful path."""
    path = Path(name)
    if path.suffix.lower() != ".png":
        path = path.with_suffix(".png")
    if path.is_absolute():
        return str(path)
    if path.is_file():
        return str(path.resolve())
    dirs = template_dirs()
    for d in dirs:
        candidate = d / path
        if candidate.is_file():
            return str(candidate)
    return str(dirs[-1] / path)


formatTemplateName = resolve_template_path   # Windows-engine name


class Template:
    """A named template reference.

      CART_TMPL.name      -> "CART_TMPL"
      CART_TMPL.fileName  -> "cart_icon"          (-> templates/cart_icon.png)
      CART_TMPL.threshold -> 0.90
      CART_TMPL.point     -> [x, y] or None (set after a scan)

    Hashable (keyed by name) so it can key a ``TemplateMatches``. Subclass per
    site to keep separate registries::

        class ShopTmpl(Template): pass
        CART_TMPL = ShopTmpl("CART_TMPL", "cart_icon")
        ShopTmpl.all()   -> only that site's templates
        Template.all()   -> every template
    """

    _registry: dict[str, "Template"] = {}

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._registry = {}

    def __init__(self, name: str, fileName: str | os.PathLike, threshold: float = 0.90):
        self.name = name
        self.fileName = str(fileName)
        self.threshold = threshold
        self.point: list | None = None
        klass = type(self)
        while klass is not None and issubclass(klass, Template):
            klass._registry[name] = self
            klass = klass.__base__ if klass is not Template else None

    def path(self) -> str:
        return resolve_template_path(self.fileName)

    def __hash__(self):
        return hash(self.name)

    def __eq__(self, other):
        return isinstance(other, Template) and other.name == self.name

    def __repr__(self):
        return f"<{type(self).__name__} {self.name} file={self.fileName!r} point={self.point}>"

    @classmethod
    def all(cls) -> list["Template"]:
        return list(cls._registry.values())

    @classmethod
    def get(cls, name: str) -> "Template | None":
        return cls._registry.get(name)


class TemplateMatches(Matches):
    """Template match results keyed by template name (a :class:`Matches`), plus
    the captured source ``frame`` and a lazy :meth:`get_screenshot`."""

    def __init__(self):
        super().__init__()
        self.frame = None

    def setFrame(self, frame) -> "TemplateMatches":
        self.frame = frame
        return self

    set_frame = setFrame

    def get_screenshot(self, file_path: str | os.PathLike) -> str | None:
        """Write the frame these matches were computed on to ``file_path``."""
        if self.frame is None:
            return None
        import cv2
        Path(file_path).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(file_path), self.frame)
        return str(file_path)

    getScreenShot = get_screenshot

    def set(self, template, point, *, raw=None):
        """As :meth:`Matches.set`, and also write the point back onto a
        ``Template``'s ``.point`` (for callers that read ``TMPL.point``)."""
        super().set(template, point, raw=raw)
        if isinstance(template, Template):
            template.point = point
        return self


# ── OpenCV matching ───────────────────────────────────────────────────────────

_tmpl_cache: dict[str, object] = {}
_cache_lock = threading.Lock()


def load_template_image(path: str):
    """Read (and cache) a template PNG as a BGR array."""
    import cv2
    with _cache_lock:
        img = _tmpl_cache.get(path)
        if img is None:
            img = cv2.imread(path, cv2.IMREAD_COLOR)
            if img is None:
                raise FileNotFoundError(f"could not read template image: {path}")
            _tmpl_cache[path] = img
        return img


def clear_template_cache() -> None:
    with _cache_lock:
        _tmpl_cache.clear()


def to_bgr(source):
    """Accept a BGR numpy array, PNG/JPEG bytes, or an image file path."""
    import cv2
    import numpy as np
    if source is None:
        raise ValueError("no frame to match against")
    if isinstance(source, np.ndarray):
        if source.ndim == 3 and source.shape[2] == 4:
            return cv2.cvtColor(source, cv2.COLOR_BGRA2BGR)
        return source
    if isinstance(source, (bytes, bytearray)):
        img = cv2.imdecode(np.frombuffer(source, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("could not decode image bytes")
        return img
    if isinstance(source, (str, os.PathLike)):
        img = cv2.imread(str(source), cv2.IMREAD_COLOR)
        if img is None:
            raise FileNotFoundError(f"could not read image: {source}")
        return img
    raise TypeError(f"unsupported frame type: {type(source)}")


getFrame = to_bgr


def find_template_in_frame(frame, template_file: str | os.PathLike, threshold: float = 0.9,
                           *, with_score: bool = False):
    """Centre ``[x, y]`` (frame px) of ``template_file`` in ``frame``, or ``None``.

    Like the Windows engine, the **top-most** instance wins when the template
    appears several times (first row of the score map at/above ``threshold``),
    but the point is refined to that instance's peak score. ``with_score=True``
    returns ``(point, score)`` instead (score = best normalised correlation in
    the whole frame when nothing passes).
    """
    import cv2
    import numpy as np

    img = to_bgr(frame)
    tmpl = load_template_image(resolve_template_path(template_file))
    th, tw = tmpl.shape[:2]
    if img.shape[0] < th or img.shape[1] < tw:
        return (None, 0.0) if with_score else None
    res = cv2.matchTemplate(img, tmpl, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(res >= threshold)
    if len(ys) == 0:
        if with_score:
            return None, float(res.max()) if res.size else 0.0
        return None
    y0, x0 = int(ys[0]), int(xs[0])          # top-most (then left-most) hit
    # refine to the local peak of that instance
    ya, yb = y0, min(res.shape[0], y0 + max(1, th // 2) + 1)
    xa, xb = max(0, x0 - tw // 2), min(res.shape[1], x0 + tw // 2 + 1)
    window = res[ya:yb, xa:xb]
    dy, dx = np.unravel_index(int(np.argmax(window)), window.shape)
    py, px = ya + int(dy), xa + int(dx)
    point = [px + tw // 2, py + th // 2]
    if with_score:
        return point, float(res[py, px])
    return point


findTemplateInFrame = find_template_in_frame


def find_all_in_frame(frame, template_file: str | os.PathLike, threshold: float = 0.9,
                      *, max_hits: int = 50) -> list[list[int]]:
    """Every instance of the template (non-max suppressed), top-to-bottom then
    left-to-right, as frame ``[x, y]`` centres."""
    import cv2
    import numpy as np

    img = to_bgr(frame)
    tmpl = load_template_image(resolve_template_path(template_file))
    th, tw = tmpl.shape[:2]
    if img.shape[0] < th or img.shape[1] < tw:
        return []
    res = cv2.matchTemplate(img, tmpl, cv2.TM_CCOEFF_NORMED).copy()
    hits: list[list[int]] = []
    while len(hits) < max_hits:
        _, score, _, (x, y) = cv2.minMaxLoc(res)
        if score < threshold:
            break
        hits.append([x + tw // 2, y + th // 2])
        res[max(0, y - th // 2):y + th // 2 + 1, max(0, x - tw // 2):x + tw // 2 + 1] = -1.0
    hits.sort(key=lambda p: (p[1], p[0]))
    return hits


def match_templates(templates, src, threshold: float | None = None) -> TemplateMatches:
    """Match every template against ONE frame (each on its own thread --
    ``cv2.matchTemplate`` releases the GIL) and return a ``TemplateMatches``.

    ``templates`` items may be a ``Template``, a bare file name, or a
    ``("KEY", "file", threshold)`` tuple. ``threshold`` overrides every
    template's own when given.
    """
    results = TemplateMatches()
    frame = to_bgr(src)
    results.setFrame(frame)
    lock = threading.Lock()

    def normalise(item):
        if isinstance(item, Template):
            return item, item.fileName, item.threshold
        if isinstance(item, (str, os.PathLike)):
            return str(item), str(item), 0.9
        key = item[0]
        tmpl = item[1] if len(item) > 1 else item[0]
        thr = item[2] if len(item) > 2 else 0.9
        return key, tmpl, thr

    errors: list[BaseException] = []

    def guarded(key, tmpl, thr):
        try:
            point = find_template_in_frame(frame, tmpl, thr)
            with lock:
                results.set(key, point)
        except BaseException as exc:  # noqa: BLE001 - re-raised after join
            errors.append(exc)

    threads = []
    for item in templates:
        key, tmpl, thr = normalise(item)
        if threshold is not None:
            thr = threshold
        t = threading.Thread(target=guarded, args=(key, tmpl, thr), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join()
    if errors:
        raise errors[0]
    return results


tmplSingleAll = match_templates   # Windows-engine names
