// Метки «было/станет» поверх страницы: рамка или кружок вокруг элемента + подпись.
// Ищем элемент по CSS-селектору и/или тексту (берём самый маленький подходящий), можно объединить несколько.
// Рисуется только на снимке, код страниц не меняется.
window.__baMark = function (specs, color) {
  var miss = [];
  var vw = innerWidth, vh = innerHeight;
  function area(e) { var b = e.getBoundingClientRect(); return b.width * b.height; }
  function find(s) {
    if (s.rect) return { left: s.rect[0], top: s.rect[1], right: s.rect[0] + s.rect[2], bottom: s.rect[1] + s.rect[3] };
    var c = Array.prototype.filter.call(document.querySelectorAll(s.sel || "body *"), function (e) {
      var b = e.getBoundingClientRect();
      if (!(b.width > 0 && b.height > 0) || b.bottom < 0 || b.top > vh) return false;
      return !s.text || (e.textContent || "").indexOf(s.text) >= 0;
    });
    if (s.text) c.sort(function (a, b) { return area(a) - area(b); });
    var el = c[s.nth || 0];
    if (!el) { miss.push(JSON.stringify(s)); return null; }
    for (var i = 0; i < (s.up || 0) && el.parentElement; i++) el = el.parentElement;
    return el.getBoundingClientRect();
  }
  specs.forEach(function (s) {
    var parts = (s.union || [s]).map(find).filter(Boolean);
    if (!parts.length) return;
    var r = {
      left: Math.min.apply(null, parts.map(function (p) { return p.left; })),
      top: Math.min.apply(null, parts.map(function (p) { return p.top; })),
      right: Math.max.apply(null, parts.map(function (p) { return p.right; })),
      bottom: Math.max.apply(null, parts.map(function (p) { return p.bottom; }))
    };
    var pad = s.pad == null ? 6 : s.pad;
    var L = Math.max(3, r.left - pad), T = Math.max(3, r.top - pad);
    var R = Math.min(vw - 3, r.right + pad), B = Math.min(vh - 3, r.bottom + pad);
    var d = document.createElement("div");
    d.style.cssText = "position:fixed;z-index:2147483647;pointer-events:none;box-sizing:border-box;left:" + L + "px;top:" + T +
      "px;width:" + (R - L) + "px;height:" + (B - T) + "px;border:3px " + (s.dash ? "dashed" : "solid") + " " + color +
      ";border-radius:" + (s.circle ? "50%" : "12px") + ";box-shadow:0 0 0 2px rgba(255,255,255,.9),inset 0 0 0 2px rgba(255,255,255,.55)";
    document.documentElement.appendChild(d);
    if (s.label) {
      var t = document.createElement("div");
      t.textContent = s.label;
      var below = s.below != null ? s.below : T < 30;
      var inside = below && B + 34 > vh;  // снизу места нет — подпись внутрь рамки, сверху
      t.style.cssText = "position:fixed;z-index:2147483647;pointer-events:none;font:700 12px/1.25 system-ui,-apple-system,Segoe UI,sans-serif;" +
        "color:#fff;background:" + color + ";padding:4px 8px;border-radius:8px;max-width:" + Math.min(260, vw - 12) + "px;" +
        "box-shadow:0 2px 6px rgba(0,0,0,.35);" + (inside ? "top:" + (T + 8) + "px;" : below ? "top:" + (B + 4) + "px;" : "bottom:" + (vh - T + 4) + "px;");
      document.documentElement.appendChild(t);
      var w = t.getBoundingClientRect().width;
      var x = s.right ? R - w - (inside ? 8 : 0) : L + (inside ? 8 : 0);
      t.style.left = Math.max(4, Math.min(vw - w - 4, x)) + "px";
    }
  });
  return miss;
};
