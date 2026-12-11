# templates/

Image templates (PNG) for things with no usable DOM: canvas content, images or
sprites, and content inside cross-origin iframes. Prefer an `Element` or
`TextElement` whenever one works, because they are exact and not affected by zoom.

```python
CART_ICON_TMPL = Template("CART_ICON_TMPL", "shop/cart_icon", threshold=0.9)
# -> templates/shop/cart_icon.png  (".png" is optional)
m = b.match(CART_ICON_TMPL)
if m.has(CART_ICON_TMPL):
    b.touch(m[CART_ICON_TMPL])
```

## Cutting a template

Templates are **pixel-exact**, so cut them on the machine that will run them. A
Retina Mac captures at devicePixelRatio 2, which means Windows or non-Retina cuts
will not match. Also keep the browser zoom at 100%.

1. Get the page into the state you want, then save a viewport screenshot:
   `python -m browser_engine shot -P default --out logs/shot.png`.
   It saves frame pixels, the same space matching uses.
2. Crop a tight, distinctive region, for example in Preview: select, then
   Tools → Crop (Cmd+K), then File → Export as PNG. Save it as
   `templates/<site>/<name>.png`. Avoid backgrounds and text that change
   (prices, counters, timestamps).
3. Or crop in code from `b.capture_frame()`. `examples/05_templates.py` does exactly this.
4. Check it: `b.match(TMPL)`, or `with b.log_matches(): b.match(TMPL)` for an
   outlined screenshot. Tune `threshold` (0.85–0.95). Lower it if the template
   misses, raise it if it matches the wrong thing.

Extra template folders can be listed in `$BROWSER_ENGINE_TEMPLATE_DIRS`.
