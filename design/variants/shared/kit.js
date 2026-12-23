/* Общий набор для макетов: демо-данные (те же, что в скриншотах текущего приложения),
   вибро через Telegram.WebApp.HapticFeedback, меню-шторка со свайпом, скелетоны, появление карточек.
   Это макет: ничего не сохраняет и никуда не отправляет. */
(function () {
  "use strict";
  var DAY = 864e5, now = Date.now();
  var LOC = new URLSearchParams(location.search).get("lang") === "uk" ? "uk-UA" : "ru-RU";
  var EMO = { anx: "Тревога", fear: "Страх", sad: "Грусть", calm: "Спокойствие", irr: "Раздражение", joy: "Радость" };
  var raw = [
    [0.1, 6, "anx", ["На работе"], "Совещание перенесли, начальник позвал «поговорить»", ["Сжатие в груди", "Ком в горле"], ["Меня уволят"], ["Дыхание 4-7-8"], true],
    [1.2, 4, "anx", ["Дома"], "Не мог уснуть, прокручивал разговор", ["Напряжение в плечах"], ["Я всё испортил"], ["Прогулка"], false],
    [2.4, 7, "fear", ["В транспорте"], "Метро застряло между станциями", ["Сердцебиение"], ["Сейчас станет плохо"], ["5-4-3-2-1", "Написал другу"], false],
    [3.3, 3, "sad", [], "Отменилась встреча с подругой", [], ["Никому я не нужна"], ["Посмотрела фильм"], false],
    [4.5, 5, "anx", ["На работе"], "Дедлайн по отчёту", ["Потеют ладони"], ["Не успею"], ["Разбил задачу на шаги"], false],
    [6.2, 2, "calm", [], "Спокойный вечер, читал книгу", [], [], ["Тёплый чай"], false],
    [8.0, 8, "anx", ["Врач"], "Ждал результаты анализов", ["Тошнота", "Дрожь"], ["Что-то серьёзное"], ["Позвонил маме"], false],
    [10.1, 4, "irr", [], "Шумные соседи", ["Напряжение в челюсти"], [], ["Наушники"], false]
  ];
  var entries = raw.map(function (r, i) {
    var ts = now - r[0] * DAY;
    return { id: "e" + i, ts: ts, level: r[1], emo: r[2], place: r[3], sit: r[4], body: r[5], th: r[6], help: r[7], open: r[8],
      endTs: r[8] ? null : ts + 40 * 6e4, levelEnd: r[8] ? null : Math.max(0, r[1] - 3) };
  });
  var D = {
    entries: entries,
    moods: [4, 3, 4, 2, 3, 4, 5, 3, 4, 4, 2, 3].map(function (v, i) { return { v: v, ts: now - i * 0.6 * DAY }; }),
    grat: ["Утренний кофе на балконе", "Коллега помог с отчётом", "Солнце после недели дождей"].map(function (t, i) { return { t: t, ts: now - i * DAY }; }),
    wins: ["Сходил к врачу, хотя было страшно", "Сказала «нет» на лишнюю задачу"].map(function (t, i) { return { t: t, ts: now - (i * 2 + 1) * DAY }; }),
    wheel: { v: [6, 4, 7, 5, 3, 6, 8, 5], names: ["Эмоции", "Здоровье", "Работа", "Отношения", "Развитие", "Отдых", "Финансы", "Общение"] }
  };
  var MOOD = ["", "Очень тяжело", "Тяжело", "Так себе", "Хорошо", "Отлично"];

  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function dayName(ts) {
    var d = new Date(ts), t = new Date(); t.setHours(0, 0, 0, 0);
    var diff = Math.round((t - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / DAY);
    if (diff === 0) return "Сегодня"; if (diff === 1) return "Вчера";
    return d.toLocaleDateString(LOC, { weekday: "short", day: "numeric", month: "long" });
  }
  function hm(ts) { return new Date(ts).toLocaleTimeString(LOC, { hour: "2-digit", minute: "2-digit" }); }
  function lvlClass(l) { return l >= 7 ? "hi" : l >= 4 ? "mid" : "lo"; }
  function today() { return new Date().toLocaleDateString(LOC, { weekday: "short", day: "numeric", month: "long" }); }

  /* Карточка записи. Место — отдельной меткой, а не склейкой «Дома, Не мог уснуть» (баг текущей версии). */
  function entryCard(e, i, opt) {
    opt = opt || {};
    var lv = e.open ? '<span class="lv ' + lvlClass(e.level) + '">' + e.level + '</span>'
      : '<span class="lv ' + lvlClass(e.levelEnd) + '">' + e.level + '<i>→</i>' + e.levelEnd + '</span>';
    var tags = e.place.map(function (p) { return '<span class="tag">' + esc(p) + '</span>'; }).join("");
    var th = e.th.length ? '<p class="th">«' + esc(e.th[0]) + '»</p>' : "";
    var help = e.help.length ? '<p class="hp"><b>Помогло:</b> ' + esc(e.help.join(", ")) + '</p>' : "";
    return '<article class="ent rv press' + (e.open ? " open" : "") + '" style="--i:' + i + '" tabindex="0">' +
      '<header><span class="when">' + (opt.noDay ? "" : dayName(e.ts) + " · ") + hm(e.ts) + '</span>' +
      (e.open ? '<span class="live">в процессе</span>' : "") + lv + '</header>' +
      '<h3><span class="emo emo-' + e.emo + '"></span>' + EMO[e.emo] + tags + '</h3>' +
      '<p class="sit">' + esc(e.sit) + '</p>' + (opt.short ? "" : th + help) + '</article>';
  }

  /* Мини-график тревоги за 14 дней (SVG, без библиотек). */
  function sparkline(w, h) {
    var pts = D.entries.slice().sort(function (a, b) { return a.ts - b.ts; });
    var t0 = now - 11 * DAY, xs = function (ts) { return ((ts - t0) / (11 * DAY)) * (w - 16) + 8; }, ys = function (l) { return h - 8 - (l / 10) * (h - 16); };
    var d = pts.map(function (e, i) { return (i ? "L" : "M") + xs(e.ts).toFixed(1) + " " + ys(e.level).toFixed(1); }).join(" ");
    var dots = pts.map(function (e) { return '<circle cx="' + xs(e.ts).toFixed(1) + '" cy="' + ys(e.level).toFixed(1) + '" r="3.2"/>'; }).join("");
    return '<svg class="spark" viewBox="0 0 ' + w + " " + h + '" width="100%" height="' + h + '" aria-label="Тревога за 11 дней">' +
      '<path class="area" d="' + d + " L" + xs(pts[pts.length - 1].ts).toFixed(1) + " " + h + " L" + xs(pts[0].ts).toFixed(1) + " " + h + ' Z"/>' +
      '<path class="line" d="' + d + '"/>' + dots + "</svg>";
  }

  /* ---------- Вибро ---------- */
  var tg = window.Telegram && window.Telegram.WebApp;
  if (tg && tg.initData) document.documentElement.classList.add("in-tg");
  var toastEl;
  function haptic(kind) {
    try {
      var h = tg && tg.HapticFeedback;
      if (h) {
        if (kind === "select") h.selectionChanged();
        else if (kind === "success" || kind === "error" || kind === "warning") h.notificationOccurred(kind);
        else h.impactOccurred(kind || "light");
      }
    } catch (e) { /* старый клиент Telegram — молча без вибро */ }
    if (!toastEl) { toastEl = document.createElement("div"); toastEl.className = "htoast"; document.body.appendChild(toastEl); }
    toastEl.textContent = "вибро: " + (kind || "light");
    toastEl.classList.add("on"); clearTimeout(toastEl._t);
    toastEl._t = setTimeout(function () { toastEl.classList.remove("on"); }, 700);
  }
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("[data-haptic]"); if (b) haptic(b.getAttribute("data-haptic"));
  });

  /* ---------- Меню-шторка: кнопка, свайп от левого края, свайп влево — закрыть ---------- */
  var reduce = matchMedia("(prefers-reduced-motion: reduce)");
  function setupDrawer() {
    var dr = document.querySelector(".drawer"); if (!dr) return;
    var panel = dr.querySelector(".panel"), scrim = dr.querySelector(".scrim");
    [].forEach.call(panel.children, function (c, i) { c.style.setProperty("--i", i); });
    var edge = document.createElement("div"); edge.className = "edge"; document.body.appendChild(edge);
    var W = function () { return panel.getBoundingClientRect().width || 300; };
    function open(v) {
      dr.classList.add("anim"); panel.style.transform = ""; scrim.style.opacity = "";
      dr.classList.toggle("open", v); haptic(v ? "light" : "soft");
      if (v) { var f = panel.querySelector("a,button"); f && f.focus({ preventScroll: true, focusVisible: false }); }
    }
    document.querySelectorAll("[data-open-drawer]").forEach(function (b) { b.addEventListener("click", function () { open(true); }); });
    scrim.addEventListener("click", function () { open(false); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && dr.classList.contains("open")) open(false); });
    panel.addEventListener("click", function (e) { if (e.target.closest("[data-go]")) open(false); });
    var sx = 0, x = 0, drag = false, from = 0, raf = 0, t0 = 0;
    function paint() {
      raf = 0; var w = W(), p = Math.min(1, Math.max(0, from === 0 ? x / w : 1 + x / w));
      panel.style.transform = "translate3d(" + ((p - 1) * 100).toFixed(2) + "%,0,0)"; scrim.style.opacity = p.toFixed(3);
    }
    function start(e, f) { drag = true; from = f; sx = e.clientX; x = 0; t0 = performance.now(); dr.classList.remove("anim"); dr.classList.add("open"); }
    edge.addEventListener("pointerdown", function (e) { start(e, 0); edge.setPointerCapture(e.pointerId); });
    panel.addEventListener("pointerdown", function (e) { if (e.pointerType !== "mouse") start(e, 1); });
    function move(e) { if (!drag) return; x = e.clientX - sx; if (!raf) raf = requestAnimationFrame(paint); }
    function end() {
      if (!drag) return; drag = false;
      var v = x / Math.max(1, performance.now() - t0), w = W();
      var p = from === 0 ? x / w : 1 + x / w;
      if (Math.abs(x) < 4) { if (from === 0) open(false); else { dr.classList.add("anim"); panel.style.transform = ""; scrim.style.opacity = ""; } return; }
      open(v > 0.45 ? true : v < -0.45 ? false : p > 0.5);
    }
    edge.addEventListener("pointermove", move); panel.addEventListener("pointermove", move);
    edge.addEventListener("pointerup", end); panel.addEventListener("pointerup", end);
    edge.addEventListener("pointercancel", end); panel.addEventListener("pointercancel", end);
    window.kitDrawer = open;
  }

  /* ---------- Нижний шит ---------- */
  function setupSheets() {
    document.querySelectorAll("[data-sheet]").forEach(function (b) {
      b.addEventListener("click", function () { var s = document.getElementById(b.getAttribute("data-sheet")); s && s.classList.add("open"); });
    });
    document.querySelectorAll(".sheet .scrim,[data-close-sheet]").forEach(function (b) {
      b.addEventListener("click", function () { var s = b.closest(".sheet"); s && s.classList.remove("open"); haptic("soft"); });
    });
  }

  /* ---------- Экраны ---------- */
  function go(id) {
    document.querySelectorAll(".scr").forEach(function (s) { s.classList.toggle("on", s.id === "scr-" + id); });
    document.querySelectorAll("[data-go]").forEach(function (b) { b.classList.toggle("act", b.getAttribute("data-go") === id); b.setAttribute("aria-current", b.getAttribute("data-go") === id ? "page" : "false"); });
    reveal(); window.scrollTo({ top: 0, behavior: "instant" });
  }
  document.addEventListener("click", function (e) { var b = e.target.closest("[data-go]"); if (b) { e.preventDefault(); haptic("select"); go(b.getAttribute("data-go")); } });

  /* ---------- Появление карточек ---------- */
  var io = "IntersectionObserver" in window ? new IntersectionObserver(function (es) {
    es.forEach(function (x) { if (x.isIntersecting) { x.target.classList.add("in"); io.unobserve(x.target); } });
  }, { rootMargin: "0px 0px -6% 0px" }) : null;
  function reveal() {
    document.querySelectorAll(".rv:not(.in)").forEach(function (el, i) {
      if (!el.style.getPropertyValue("--i")) el.style.setProperty("--i", Math.min(i, 8));
      io ? io.observe(el) : el.classList.add("in");
    });
  }

  /* ---------- Загрузка: сначала скелетон, потом контент ---------- */
  function boot() {
    setupDrawer(); setupSheets();
    var q = new URLSearchParams(location.search);
    if (q.get("go")) go(q.get("go"));
    if (q.get("state") === "skeleton") return;           // для скриншота скелетона
    var delay = q.get("state") === "ready" ? 0 : 650;      // имитация расшифровки/загрузки
    setTimeout(function () {
      document.body.classList.add("loaded"); reveal();
      if (q.get("drawer") === "1") window.kitDrawer && window.kitDrawer(true);
      if (q.get("sheet")) { var s = document.getElementById(q.get("sheet")); s && s.classList.add("open"); }
    }, delay);
  }
  window.KIT = { D: D, EMO: EMO, MOOD: MOOD, esc: esc, dayName: dayName, hm: hm, today: today, lvlClass: lvlClass,
    entryCard: entryCard, sparkline: sparkline, haptic: haptic, go: go, reveal: reveal, reduce: reduce, now: now, DAY: DAY, LOC: LOC };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();
