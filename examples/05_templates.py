"""05 -- image templates: find and click things that have no usable DOM
(canvas content, images, games), by cutting a template from a screenshot.

    python examples/05_templates.py

Templates are pixel-exact, so cut them ON THE MACHINE THAT RUNS THEM (a Retina
Mac captures at devicePixelRatio 2; Windows cuts won't match). Real templates
go in templates/ (see templates/README.md); this example cuts one into
logs/examples/ so it leaves the repo untouched.
"""
import _common  # noqa: F401
from _common import OUT_DIR, get_browser, parse_args, release, step

from browser_engine import Template
from browser_engine.selftest import CANVAS, AssetServer


def main() -> None:
    import cv2

    args = parse_args(__doc__)
    with AssetServer() as srv:
        b = get_browser(args)
        try:
            b.goto(srv.url("test_page.html"), ready=CANVAS)
            b.scroll_into_view(CANVAS)

            step("capture a frame and cut a template around the canvas's red X")
            frame = b.capture_frame()                    # BGR numpy array, device px
            dpr = b.device_pixel_ratio()
            rect = b.find_element(CANVAS)                # CSS px rect of the <canvas>
            cx, cy = (rect["x"] + 1 + 200) * dpr, (rect["y"] + 1 + 60) * dpr
            half = int(38 * dpr)
            crop = frame[int(cy - half):int(cy + half), int(cx - half):int(cx + half)]
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            path = OUT_DIR / "red_x.png"
            cv2.imwrite(str(path), crop)
            print(f"  frame {frame.shape[1]}x{frame.shape[0]} px (dpr {dpr}); template -> {path}")

            red_x_tmpl = Template("RED_X_TMPL", str(path), threshold=0.9)

            step("match it like any other target, then click the hit")
            m = b.match(red_x_tmpl)
            print("  found:", bool(m.has(red_x_tmpl)), "at frame point", m[red_x_tmpl])
            b.touch(m[red_x_tmpl])
            print("  canvas saw a click at", b.evaluate("window.__canvasClick"))

            step("or in one call, waiting up to 3 s for it to show")
            print("  click_template:", b.click_template(red_x_tmpl, timeout=3))
        finally:
            release(b, args)


if __name__ == "__main__":
    main()
