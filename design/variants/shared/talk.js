/* «Поговорить потом» в новом стиле — один набор для всех макетов (v1, v2, v3, v5, v7).
   Места: TALK.card() — кнопка на главной, TALK.btn(e) — кнопка в карточке записи, TALK.mount() — окно с темами.
   Адрес: ?sheet=talk — окно открыто, &from=e1 — окно из записи, ?talk=empty — тем ещё нет, ?lang=uk — украинский.
   Вместе с ?sheet=talk: &add=1 — открыто поле новой темы, &edit=t2 — правка внутри карточки, &draft=1 — есть несохранённый текст.
   Темы выдуманы. Макет ничего не сохраняет. Тексты — как в app/static/index.html и index.uk.html. */
(function () {
  "use strict";
  var K = window.KIT, q = new URLSearchParams(location.search), uk = q.get("lang") === "uk", DAY = 864e5;
  var S = uk ? {
    title: "Поговорити потім", empty: "Запиши, про що не забути сказати на зустрічі", w: ["тема чекає на зустріч", "теми чекають на зустріч", "тем чекають на зустріч"],
    go: "Поговорити про це потім", got: "Тему для зустрічі записано ✓", ask: "Нова тема", ph: "Про що хочеш поговорити зі спеціалістом?", add: "Записати тему", cont: "Продовжити нову тему", has: "Є незбережений текст", dirty: "Є незбережена правка",
    none: "Поки тем немає. Натисни «Записати тему», щоб не забути про важливе до зустрічі.", rec: "Записано ", edit: "Змінити тему",
    src: "За записом: ", dup: "За цим записом тема вже є. Її можна виправити.", who: "Спеціаліст побачить тему, якщо має доступ до твого зведення.",
    save: "Зберегти", no: "Скасувати", wait: "Чекають на зустріч", was: "Вже обговорили", said: "Обговорили ", done: "Обговорили", back: "Повернути",
    ch: "Змінити", del: "Видалити", close: "Закрити"
  } : {
    title: "Поговорить потом", empty: "Запиши, о чём не забыть сказать на встрече", w: ["тема ждёт встречи", "темы ждут встречи", "тем ждут встречи"],
    go: "Поговорить об этом потом", got: "Тема для встречи записана ✓", ask: "Новая тема", ph: "О чём хочешь поговорить со специалистом?", add: "Записать тему", cont: "Продолжить новую тему", has: "Есть несохранённый текст", dirty: "Есть несохранённая правка",
    none: "Пока тем нет. Нажми «Записать тему», чтобы не забыть о важном до встречи.", rec: "Записано ", edit: "Изменить тему",
    src: "По записи: ", dup: "По этой записи тема уже есть. Её можно поправить.", who: "Специалист увидит тему, если у него есть доступ к твоей сводке.",
    save: "Сохранить", no: "Отмена", wait: "Ждут встречи", was: "Уже обсудили", said: "Обсудили ", done: "Обсудили", back: "Вернуть",
    ch: "Изменить", del: "Удалить", close: "Закрыть"
  };
  var seed = uk ? ["Чому після розмов з керівником так довго не можу заспокоїтися", "Що робити, коли поїзд зупиняється в тунелі", "Як відмовляти без почуття провини", "Чи варто повертатися до ранкових прогулянок"]
    : ["Почему после разговоров с начальником так долго не могу успокоиться", "Что делать, когда поезд встаёт в тоннеле", "Как отказывать без чувства вины", "Стоит ли вернуться к утренним прогулкам"];
  var T = q.get("talk") === "empty" ? [] : [
    { id: "t1", t: seed[0], ts: K.now - 1.1 * DAY, eid: "e1" }, { id: "t2", t: seed[1], ts: K.now - 2.3 * DAY, eid: "e2" },
    { id: "t3", t: seed[2], ts: K.now - 5 * DAY }, { id: "t4", t: seed[3], ts: K.now - 12 * DAY, done: K.now - 8 * DAY }];
  var BUB = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v11H10l-4 4v-4H4z"/><path d="M8 9h8M8 12h5"/></svg>';
  var on = false, cur = null, from = null, drafts = {}, sheet, back = null, esc = K.esc;
  function waiting() { return T.filter(function (x) { return !x.done; }).sort(function (a, b) { return b.ts - a.ts; }); }
  function of(eid) { return waiting().filter(function (x) { return x.eid === eid; })[0]; }
  function count(n) { var a = n % 10, b = n % 100; return n + " " + (a === 1 && b !== 11 ? S.w[0] : a >= 2 && a <= 4 && (b < 12 || b > 14) ? S.w[1] : S.w[2]); }
  function when(ts) { return new Date(ts).toLocaleDateString(K.LOC, { day: "numeric", month: "long" }) + ", " + K.hm(ts); }
  function key() { return cur ? "t:" + cur : from ? "e:" + from : "new"; }
  function dirty(x) { var v = drafts["t:" + x.id]; return v != null && v.trim() !== x.t && !(on && cur === x.id); }
  function card() {
    var n = waiting().length;
    return '<button type="button" class="talkc rv press' + (n ? "" : " none") + '" data-talk="open" data-haptic="light" aria-haspopup="dialog"><span class="bub">' + BUB + '</span><span class="tx"><b>' + S.title +
      '</b><small>' + (n ? count(n) : S.empty) + '</small></span><i aria-hidden="true">' + (n ? "›" : "+") + '</i></button>';
  }
  function btn(e) { var on = of(e.id); return '<button type="button" class="tkgo press' + (on ? " on" : "") + '" data-talk="from" data-eid="' + e.id + '" data-haptic="light">' + (on ? "" : BUB) + '<span>' + (on ? S.got : S.go) + '</span></button>'; }
  function item(x) {
    return '<li class="tki' + (x.done ? " done" : "") + '" data-id="' + x.id + '"><div class="tkd"><b>' + (x.done ? S.rec : "") + when(x.ts) + '</b>' + (x.done ? '<b class="ok">' + S.said + when(x.done) + '</b>' : "") +
      '</div><p>' + esc(x.t) + '</p>' + (dirty(x) ? '<small>' + S.dirty + '</small>' : "") + '<div class="tka"><button type="button" data-talk="done" class="' + (x.done ? "" : "ok") + '">' + (x.done ? S.back : S.done) +
      '</button><button type="button" data-talk="edit">' + S.ch + '</button><button type="button" data-talk="del">' + S.del + '</button></div></li>';
  }
  function $(c) { return sheet.querySelector(c); }
  function cardOf(id) { return $('.tki[data-id="' + id + '"]'); }
  /* Поле одно на всё окно: новая тема — вверху вместо кнопки, правка — внутри карточки этой темы (как tkPlace в приложении) */
  function render() {
    var w = waiting(), d = T.filter(function (x) { return x.done; }).sort(function (a, b) { return b.done - a.done; }), f = $(".tkf");
    $(".tkn").append(f);
    $(".tkl").innerHTML = (w.length ? "<h3>" + S.wait + "</h3><ul>" + w.map(item).join("") + "</ul>" : "") + (d.length ? "<h3>" + S.was + "</h3><ul>" + d.map(item).join("") + "</ul>" : "") || '<p class="tke">' + S.none + '</p>';
    var c = on && cur ? cardOf(cur) : null, add = on && !c, has = !!(drafts["new"] || "").trim();
    if (c) { c.append(f); c.classList.add("ed"); }
    f.hidden = !on; $("label").textContent = c ? S.edit : S.ask;
    $(".tkadd").hidden = add; $(".tkadd").textContent = has ? S.cont : S.add; $(".tkhas").hidden = add || !has; $(".tkl").classList.toggle("add", add);
    document.querySelectorAll(".talkc").forEach(function (c) { var t = document.createElement("div"); t.innerHTML = card(); t.firstChild.classList.add("in"); c.replaceWith(t.firstChild); });
    document.querySelectorAll(".tkgo").forEach(function (b) { var t = document.createElement("div"); t.innerHTML = btn({ id: b.dataset.eid }); b.replaceWith(t.firstChild); });
  }
  function form(c, fr, text, src) {
    on = true; cur = c; from = fr; var v = drafts[key()];
    $("textarea").value = v != null ? v : text; var s = $(".src"); s.textContent = src || ""; s.hidden = !src; render();
  }
  function hide() {
    var id = cur; on = false; cur = from = null; render();
    var c = id && cardOf(id); (c ? c.querySelector("[data-talk=edit]") : $(".tkadd")).focus({ preventScroll: true }); if (c) c.scrollIntoView({ block: "nearest" }); else $(".body").scrollTop = 0;
  }
  function open(eid) {
    back = document.activeElement; on = false; cur = from = null;
    var e = eid && K.D.entries.filter(function (x) { return x.id === eid; })[0], x = e && of(eid);
    if (x) form(x.id, null, x.t, S.dup); else if (e) form(null, eid, e.sit, S.src + when(e.ts)); else render();
    sheet.classList.add("open"); $(".body").scrollTop = 0; $(".x").focus({ preventScroll: true });
    if (x) cardOf(x.id).scrollIntoView({ block: "nearest" });
  }
  function shut() { sheet.classList.remove("open"); if (back && back.isConnected) back.focus({ preventScroll: true }); }
  function act(ev) {
    var b = ev.target.closest("[data-talk]"); if (!b) return;
    var a = b.dataset.talk, li = b.closest(".tki"), x = li && T.filter(function (y) { return y.id === li.dataset.id; })[0], ta = sheet.querySelector("textarea");
    if (a === "open") return open(); if (a === "from") return open(b.dataset.eid);
    if (a === "add") { form(null, null, ""); return ta.focus(); }
    if (a === "no") { delete drafts[key()]; return hide(); }
    if (a === "edit") { form(x.id, null, x.t); ta.focus({ preventScroll: true }); return cardOf(x.id).scrollIntoView({ block: "nearest" }); }
    if (a === "save") {
      var t = ta.value.trim(); if (!t) return ta.focus();
      if (cur) T.forEach(function (y) { if (y.id === cur) y.t = t; }); else T.push({ id: "n" + Date.now(), t: t, ts: Date.now(), eid: from });
      delete drafts[key()]; K.haptic("success"); return hide();
    }
    if (a === "done") { x.done = x.done ? null : Date.now(); K.haptic("success"); }
    if (a === "del") { T = T.filter(function (y) { return y !== x; }); delete drafts["t:" + x.id]; K.haptic("warning"); if (cur === x.id) return hide(); }
    render();
  }
  function mount() {
    sheet = document.createElement("div"); sheet.className = "sheet talk"; sheet.id = "talk"; sheet.setAttribute("role", "dialog"); sheet.setAttribute("aria-modal", "true"); sheet.setAttribute("aria-labelledby", "tkH");
    sheet.innerHTML = '<div class="scrim"></div><div class="body"><div class="grab"></div><div class="tkh"><h2 id="tkH">' + S.title + '</h2><button type="button" class="x" data-close-sheet aria-label="' + S.close + '">✕</button></div>' +
      '<div class="tkn"><button type="button" class="tkadd press" data-talk="add" data-haptic="light"></button><p class="tkhas" hidden>' + S.has + '</p>' +
      '<div class="tkf" hidden><label for="tkT"></label><p class="src" hidden></p><textarea id="tkT" rows="4" maxlength="4000" placeholder="' + S.ph + '"></textarea><p class="who">' + S.who + '</p><div class="tkb"><button type="button" class="save press" data-talk="save">' + S.save +
      '</button><button type="button" class="no" data-talk="no">' + S.no + '</button></div></div></div><div class="tkl"></div></div>';
    document.body.appendChild(sheet);
    if (q.get("draft")) drafts["new"] = seed[2];
    render();
    $("textarea").addEventListener("input", function () { drafts[key()] = this.value; });
    document.addEventListener("click", act);
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && sheet.classList.contains("open")) shut(); });
    if (q.get("sheet") === "talk") setTimeout(function () {
      if (q.get("from")) open(q.get("from")); else if (q.get("add")) $(".tkadd").click(); else if (q.get("edit")) cardOf(q.get("edit")).querySelector("[data-talk=edit]").click();
    }, 700);
  }
  window.TALK = { card: card, btn: btn, mount: mount, open: open, S: S, uk: uk };
})();
