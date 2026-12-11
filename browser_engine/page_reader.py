"""``read_page`` -- a structured "what is on this page" outline in ONE evaluate.

Returns the URL / title / viewport, the headings, every visible interactive
element (links, buttons, inputs, selects, ARIA widgets...) with a **suggested
selector** chosen by the same ladder as ``docs/WRITING_FLOWS.md`` (test hooks
> stable id > name > aria-label > href > placeholder > structural path), forms,
and a text excerpt. It is how a person -- or an AI agent writing a new flow --
looks at a page before deciding which ``Element`` / ``TextElement`` to register::

    python -m browser_engine read --url https://quotes.toscrape.com/

Password field values are never returned (``"***"`` when non-empty).
"""
from __future__ import annotations

import json

_READ_PAGE_JS = r"""
(function(OPTS){
  var MAX_ITEMS = OPTS.max_items, MAX_TEXT = OPTS.max_text, HIDDEN = OPTS.include_hidden;
  var BAD_ID = /^(?:mui-|css-|sc-|jss|emotion-|radix-|headlessui-|ember\d|react-|:r)|[:]|\d{4,}|^[0-9a-f-]{12,}$/i;
  var HOOKS = ['data-testid','data-test-id','data-test','data-qa','data-cy','automation-id','data-automation-id'];
  function vis(el){
    var r = el.getBoundingClientRect(); var cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'
      && parseFloat(cs.opacity || '1') > 0;
  }
  // Hashed / generated class names (CSS-in-JS, CSS modules) and state classes
  // change between builds or interactions -- never build selectors on them.
  var HASHED_CLS = /^(?:css|sc|jss|emotion|mui|chakra|svelte|tw|styled)-|\d{3,}|^[a-z]{1,3}\d|__[A-Za-z0-9_-]{5,}$|^_/i;
  var STATE_CLS = /^(?:active|selected|current|hover|focus(?:ed)?|open(?:ed)?|shown?|hidden|disabled|visible|in|collapsed|expanded|checked)$|^(?:is|has)-/i;
  function goodClasses(el){
    return Array.prototype.filter.call(el.classList || [], function(c){
      return c.length < 40 && !HASHED_CLS.test(c) && !STATE_CLS.test(c);
    }).slice(0, 2);
  }
  function esc(s){ return (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/[^a-zA-Z0-9_-]/g, '\\$&'); }
  function q(v){ return JSON.stringify(String(v)); }
  function unique(sel){ try { return document.querySelectorAll(sel).length === 1; } catch(e) { return false; } }
  function clean(t, n){ t = String(t || '').replace(/\s+/g, ' ').trim(); return n && t.length > n ? t.slice(0, n - 1) + '…' : t; }
  function labelOf(el){
    var t = '';
    try { if (el.labels && el.labels.length) t = el.labels[0].innerText; } catch(e) {}
    if (!t && el.getAttribute('aria-labelledby')) {
      var ids = el.getAttribute('aria-labelledby').split(/\s+/);
      t = ids.map(function(i){ var n = document.getElementById(i); return n ? n.innerText : ''; }).join(' ');
    }
    return clean(t || el.getAttribute('aria-label') || '', 60);
  }
  function suggest(el){
    var tag = el.tagName.toLowerCase();
    for (var i = 0; i < HOOKS.length; i++){
      var v = el.getAttribute(HOOKS[i]);
      if (v && v !== 'ID MISSING'){ var s = tag + '[' + HOOKS[i] + '=' + q(v) + ']'; if (unique(s)) return s; }
    }
    if (el.id && !BAD_ID.test(el.id)) { var s1 = '#' + esc(el.id); if (unique(s1)) return s1; }
    var attrs = ['name', 'aria-label', 'placeholder', 'title', 'alt', 'value'];
    for (var j = 0; j < attrs.length; j++){
      var a = el.getAttribute(attrs[j]);
      if (a && a.length < 80 && !(attrs[j] === 'value' && tag !== 'input')){
        var s2 = tag + '[' + attrs[j] + '=' + q(a) + ']'; if (unique(s2)) return s2;
      }
    }
    if (tag === 'a'){
      var href = el.getAttribute('href');
      if (href && href.length < 120 && href.indexOf('javascript:') !== 0){
        var s3 = 'a[href=' + q(href) + ']'; if (unique(s3)) return s3;
      }
    }
    var type = el.getAttribute('type');
    if (type && (tag === 'input' || tag === 'button')){ var s4 = tag + '[type=' + q(type) + ']'; if (unique(s4)) return s4; }
    var cls = goodClasses(el);
    for (var c = 0; c < cls.length; c++){ var s6 = tag + '.' + esc(cls[c]); if (unique(s6)) return s6; }
    if (cls.length > 1){ var s7 = tag + '.' + cls.map(esc).join('.'); if (unique(s7)) return s7; }
    // structural fallback: walk up adding tag(.class)(:nth-of-type) parts until the
    // path is unique, anchoring on the nearest stable id / test hook
    var path = [], node = el;
    while (node && node.nodeType === 1 && node !== document.documentElement && path.length < 8){
      var part = null;
      if (node !== el){
        for (var k = 0; k < HOOKS.length && !part; k++){
          var hv = node.getAttribute(HOOKS[k]);
          if (hv){ var hs = node.tagName.toLowerCase() + '[' + HOOKS[k] + '=' + q(hv) + ']'; if (unique(hs)) part = hs; }
        }
        if (!part && node.id && !BAD_ID.test(node.id) && unique('#' + esc(node.id))) part = '#' + esc(node.id);
        if (part){ path.unshift(part); break; }
      }
      part = node.tagName.toLowerCase() + goodClasses(node).map(function(x){ return '.' + esc(x); }).join('');
      var parent = node.parentElement;
      if (parent){
        var same = Array.prototype.filter.call(parent.children, function(ch){ return ch.tagName === node.tagName; });
        if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(node) + 1) + ')';
      }
      path.unshift(part);
      if (unique(path.join(' > '))) return path.join(' > ');
      node = parent;
    }
    var s5 = path.join(' > ');
    return unique(s5) ? s5 : null;
  }
  var SEL = 'a[href], button, input, select, textarea, summary, [role=button], [role=link], '
          + '[role=checkbox], [role=radio], [role=switch], [role=tab], [role=menuitem], '
          + '[role=option], [role=combobox], [contenteditable=""], [contenteditable=true], [onclick]';
  var vw = innerWidth, vh = innerHeight;
  var items = [], seen = new Set(), total = 0;
  document.querySelectorAll(SEL).forEach(function(el){
    if (seen.has(el)) return; seen.add(el);
    var tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && type === 'hidden') return;
    var visible = vis(el);
    if (!visible && !HIDDEN) return;
    total++;
    if (items.length >= MAX_ITEMS) return;
    var r = el.getBoundingClientRect();
    var it = { tag: tag, selector: suggest(el), visible: visible,
               in_view: visible && r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw,
               rect: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) } };
    if (type) it.type = type;
    var role = el.getAttribute('role'); if (role) it.role = role;
    var text = clean(el.innerText || el.textContent || '', 80);
    if (!text && (tag === 'input') && (type === 'submit' || type === 'button')) text = clean(el.value, 80);
    if (!text) text = clean(el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('alt') || '', 80);
    if (text) it.text = text;
    var name = el.getAttribute('name'); if (name) it.name = name;
    var label = labelOf(el); if (label && label !== text) it.label = label;
    var ph = el.getAttribute('placeholder'); if (ph) it.placeholder = clean(ph, 60);
    if (tag === 'a') it.href = el.href;
    if (tag === 'input' || tag === 'textarea' || tag === 'select'){
      if (type === 'password') it.value = el.value ? '***' : '';
      else if (type === 'checkbox' || type === 'radio') it.checked = !!el.checked;
      else it.value = clean(el.value, 80);
    }
    if (tag === 'select'){
      it.options = Array.prototype.slice.call(el.options, 0, 25).map(function(o){
        return { value: o.value, text: clean(o.text, 40), selected: o.selected };
      });
    }
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') it.disabled = true;
    items.push(it);
  });
  var headings = [];
  document.querySelectorAll('h1,h2,h3').forEach(function(h){
    if (headings.length < 40 && vis(h)) headings.push({ level: h.tagName.toLowerCase(), text: clean(h.innerText, 120) });
  });
  var forms = [];
  document.querySelectorAll('form').forEach(function(f){
    if (forms.length < 20) forms.push({ selector: suggest(f), action: f.getAttribute('action') || '',
      method: (f.getAttribute('method') || 'get').toLowerCase(), fields: f.elements.length });
  });
  var se = document.scrollingElement || document.documentElement;
  var body = document.body ? document.body.innerText : '';
  return {
    url: location.href, title: document.title, ready: document.readyState,
    viewport: { w: vw, h: vh, dpr: devicePixelRatio },
    scroll: { y: Math.round(se.scrollTop || scrollY || 0), height: se.scrollHeight },
    headings: headings, interactive: items, interactive_total: total, forms: forms,
    frames: document.querySelectorAll('iframe').length,
    text: MAX_TEXT ? clean(body, MAX_TEXT) : '', text_length: body.length
  };
})
"""


def read_page_js(*, max_items: int = 150, max_text: int = 4000,
                 include_hidden: bool = False) -> str:
    """The expression :meth:`Browser.read_page` evaluates."""
    opts = json.dumps({"max_items": int(max_items), "max_text": int(max_text),
                       "include_hidden": bool(include_hidden)})
    return f"{_READ_PAGE_JS.strip()}({opts})"


def format_outline(page: dict, *, max_text: int = 1500) -> str:
    """Human-readable rendering of a :func:`read_page_js` result."""
    lines: list[str] = []
    vp, sc = page.get("viewport", {}), page.get("scroll", {})
    lines.append(f"URL:    {page.get('url', '')}")
    lines.append(f"Title:  {page.get('title', '')}")
    lines.append(f"State:  {page.get('ready', '?')}   viewport {vp.get('w')}x{vp.get('h')} "
                 f"@ dpr {vp.get('dpr')}   scroll {sc.get('y')}/{sc.get('height')}"
                 + (f"   iframes {page['frames']}" if page.get("frames") else ""))
    heads = page.get("headings") or []
    if heads:
        lines.append("")
        lines.append("Headings:")
        for h in heads:
            lines.append(f"  {h['level']}  {h['text']}")
    items = page.get("interactive") or []
    lines.append("")
    total = page.get("interactive_total", len(items))
    lines.append(f"Interactive elements ({len(items)} shown of {total}; "
                 "* = outside the viewport, ! = disabled):")
    for i, it in enumerate(items, 1):
        kind = it["tag"] + (f"[{it['type']}]" if it.get("type") else "")
        bits = []
        if it.get("text"):
            bits.append(json.dumps(it["text"], ensure_ascii=False))
        if it.get("label"):
            bits.append(f"label={json.dumps(it['label'], ensure_ascii=False)}")
        if it.get("placeholder"):
            bits.append(f"placeholder={json.dumps(it['placeholder'], ensure_ascii=False)}")
        if "value" in it and it["value"] not in ("", None):
            bits.append(f"value={json.dumps(it['value'], ensure_ascii=False)}")
        if "checked" in it:
            bits.append(f"checked={it['checked']}")
        if it.get("options"):
            bits.append("options=" + ",".join(o["text"] or o["value"] for o in it["options"][:8]))
        flag = ("" if it.get("in_view") else "*") + ("!" if it.get("disabled") else "")
        sel = it.get("selector") or "(no unique selector -- use a TextElement on its text)"
        lines.append(f"  [{i:>3}]{flag:<2} {kind:<16} {' '.join(bits)[:90]}")
        lines.append(f"          -> {sel}")
    forms = page.get("forms") or []
    if forms:
        lines.append("")
        lines.append("Forms:")
        for f in forms:
            lines.append(f"  {f.get('selector')}  {f.get('method', '').upper()} "
                         f"{f.get('action')!r}  ({f.get('fields')} fields)")
    text = page.get("text") or ""
    if text and max_text:
        lines.append("")
        lines.append(f"Text ({page.get('text_length', len(text))} chars, first {min(len(text), max_text)}):")
        lines.append("  " + text[:max_text])
    return "\n".join(lines)
