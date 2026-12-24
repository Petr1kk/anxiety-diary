"""Снимки «было → станет» с метками (красная — что меняем, зелёная — как станет).

«Было» — настоящий текущий мини-апп и страница психолога на демо-данных (временная база,
живая БД не трогается). «Станет» — макеты из design/variants или прототип: тот же экран
приложения, в который только на время снимка вставлен кусок вёрстки (код приложения не меняется).
Метки рисует design/tools/ba_mark.js прямо на странице перед снимком.

Запуск из корня репозитория:  python design/tools/shoot_ba.py [id ...]
Результат: design/shots/ba/<id>-before.png, <id>-after-a.png, <id>-after-b.png
"""
import http.server
import socketserver
import sys
import tempfile
import threading
import time
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESIGN = ROOT / "design"
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(DESIGN / "tools"))
import ui_check as U  # noqa: E402
from shoot_current import demo  # noqa: E402

OUT = DESIGN / "shots" / "ba"
OUT.mkdir(parents=True, exist_ok=True)
MARK_JS = (DESIGN / "tools" / "ba_mark.js").read_text(encoding="utf-8") + ";0"
RED, GREEN = "#e5484d", "#16a34a"
M = (390, 844, 2)
D = (1440, 900, 1)

# ---------- вставки-прототипы (только на снимке) ----------
CARD = ("background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.16);border-radius:18px;"
        "padding:14px 16px;margin:12px 0;color:inherit")
JS_LEAF = """window.__leaf=function(t){var a=[].filter.call(document.querySelectorAll('body *'),function(e){
  return e.children.length===0&&e.textContent.trim()===t&&e.getBoundingClientRect().height>0});
  var el=a[0];if(!el)return null;while(el.parentElement&&el.parentElement.children.length===1)el=el.parentElement;return el};"""

MOD_MORE = """document.querySelectorAll('.op .opdel').forEach(function(b){var m=document.createElement('button');
  m.className='opdel opmore';m.textContent='⋯';m.style.cssText='text-decoration:none;font-size:24px;line-height:1;padding:0 12px;letter-spacing:1px';
  b.replaceWith(m)})"""
MOD_CHIP = """document.head.insertAdjacentHTML('beforeend','<style>.chipx{display:table;font-size:12px;font-weight:600;padding:3px 10px;'+
  'border-radius:999px;background:rgba(255,255,255,.13);margin:2px 0 5px;white-space:nowrap}</style>');
  document.querySelectorAll('.e .t, .op .t').forEach(function(t){var m=t.textContent.match(/^(Дома|На работе|В транспорте|Врач), ([\\s\\S]*)$/);
  if(m){t.textContent='';var c=document.createElement('span');c.className='chipx';c.textContent='📍 '+m[1];t.appendChild(c);
  t.appendChild(document.createTextNode(m[2].charAt(0).toUpperCase()+m[2].slice(1)))}})"""
MOD_PRACTICE = JS_LEAF + """var h=__leaf('В процессе');var d=document.createElement('div');d.id='pracx';d.style.cssText='%s';
  d.innerHTML='<div style="font-weight:700;font-size:15px;margin-bottom:4px">Уровень был 7 — давай снизим</div>'+
  '<div style="font-size:13px;opacity:.8;margin-bottom:10px">Дыхание 4-7-8 займёт 2 минуты. После — отметь, как стало.</div>'+
  '<div class="act" style="display:flex;gap:8px"><button class="ghost prim" type="button">Начать дыхание</button><button class="ghost" type="button">Не сейчас</button></div>';
  h.before(d)""" % CARD
MOD_TRAPS = JS_LEAF + """var h=__leaf('Какие мысли были');var row=h.closest('details')||h;
  var d=document.createElement('div');d.id='trapx';d.style.cssText='%s';
  var ch=['Катастрофизация','Чтение мыслей','Всё или ничего','Сверхобобщение','«Я должен»'];
  d.innerHTML='<div style="font-weight:700;font-size:14px;margin-bottom:8px">Похоже на ловушку мышления?</div><div style="display:flex;flex-wrap:wrap;gap:6px">'+
  ch.map(function(c,i){return '<span style="font-size:13px;padding:6px 11px;border-radius:999px;border:1px solid rgba(255,255,255,.25);'+(i===0?'background:rgba(244,114,182,.35)':'')+'">'+c+'</span>'}).join('')+
  '</div><div style="font-size:12px;opacity:.7;margin-top:8px">Нажми, если узнаёшь. Ниже — подсказка, как ответить этой мысли.</div>';
  row.after(d)""" % CARD
MOD_HIST = """document.head.insertAdjacentHTML('beforeend','<style>#histF{display:flex!important;flex-wrap:nowrap!important;overflow-x:auto;'+
  'grid-template-columns:none!important;border-radius:999px}#histF>button{flex:none!important;white-space:nowrap;padding:0 14px}.fab{display:none!important}</style>');
  var t=document.getElementById('hTitle');var b=document.createElement('button');b.id='newx';b.type='button';b.textContent='＋';b.setAttribute('aria-label','Новая запись');
  b.className='ghost prim';b.style.cssText='position:absolute;right:16px;top:'+(t.getBoundingClientRect().top+scrollY+4)+'px;min-height:42px;width:42px;padding:0;font-size:22px;border-radius:50%;z-index:9';
  document.body.appendChild(b)"""
MOD_KPI = """var box=document.getElementById('stAvg');var n=0;box.querySelectorAll('.kpi').forEach(function(k){if(k.textContent.indexOf('—')>=0){k.style.display='none';n++}});
  var p=document.createElement('p');p.id='kpix';p.className='note';p.style.cssText='margin:10px 0 0;font-size:13px;grid-column:1/-1';
  p.textContent='Злость, радость — пока мало данных. Отметь их 3 раза, и здесь появится среднее.';box.appendChild(p)"""
MOD_INSIGHT = JS_LEAF + """var h=__leaf('Общий настрой');var sec=h;for(var i=0;i<6&&sec.parentElement&&sec.parentElement.id!=='state';i++){if(sec.parentElement.children.length>2)break;sec=sec.parentElement}
  var d=document.createElement('div');d.id='insx';d.style.cssText='%s';
  d.innerHTML='<div style="font-weight:700;font-size:15px;margin-bottom:6px">💡 Что заметно за месяц</div>'+
  '<div style="font-size:13px;line-height:1.45">Чаще всего тревога — <b>на работе</b> (3 из 8 записей).<br>Сильнее всего помогало <b>дыхание 4-7-8</b>: −3 балла.<br>Тяжелее всего было в <b>понедельник</b>.</div>';
  sec.before(d)""" % CARD
MOD_TOGGLE = """var b=document.getElementById('remB');var w=document.createElement('label');w.id='togx';
  w.style.cssText='display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:15px;font-weight:600;padding:6px 2px';
  w.innerHTML='<span>Напоминать вечером</span><span style="width:52px;height:30px;border-radius:999px;background:#ec4899;position:relative;flex:none">'+
  '<span style="position:absolute;right:3px;top:3px;width:24px;height:24px;border-radius:50%;background:#fff"></span></span>';
  b.replaceWith(w)"""
MOD_BIG = """var s=document.getElementById('skinSeg');s.style.gridTemplateColumns='repeat(3,1fr)';s.style.display='grid';
  var b=document.createElement('button');b.type='button';b.id='bigx';b.textContent='Крупно Aa';s.appendChild(b)"""
MOD_BL = """var x=document.getElementById('blBox');x.hidden=false;x.style.display='block';x.style.opacity='.95';
  x.querySelectorAll('button').forEach(function(b){b.disabled=true;b.style.opacity='.45'});
  var n=document.createElement('p');n.id='blx';n.className='note';n.style.cssText='margin:8px 0 0;font-size:13px;padding:10px 12px;border-radius:12px;background:rgba(255,255,255,.08)';
  n.innerHTML='🔒 Нужна новая защита записей. <u>Включить в Настройках →</u>';x.appendChild(n)"""
SCROLL_TO = """(function(sel,off){var e=document.querySelector(sel);if(e){e.scrollIntoView({block:'start'});scrollBy(0,-(off||0))}})"""


def scroll(sel: str, off: int = 0) -> str:
    return f"{SCROLL_TO}({sel!r},{off})"


def leaf_scroll(text: str, off: int = 0) -> str:
    return JS_LEAF + f"var e=__leaf({text!r});if(e){{e.scrollIntoView({{block:'start'}});scrollBy(0,-{off})}}"


def center(sel: str) -> str:
    return ("(function(){var e=[].slice.call(document.querySelectorAll(%r)).filter(function(x){return x.offsetParent})[0];"
            "if(e)e.scrollIntoView({block:'center'})})()" % sel)


# темы для встречи (выдуманные, те же, что в макетах): id, текст, дней назад, обсудили дней назад, запись
def talks(now):
    for i, t, d, done, eid in (
        ("t0demo", "Почему после разговоров с начальником так долго не могу успокоиться", 1, None, "e1demo"),
        ("t1demo", "Что делать, когда поезд встаёт в тоннеле", 2, None, "e2demo"),
        ("t2demo", "Как отказывать без чувства вины", 5, None, None),
        ("t3demo", "Стоит ли возвращаться к утренним прогулкам", 12, 6, None),
    ):
        r = {"kind": "talk", "t": t, "ts": now - d * 86_400_000}
        if done:
            r["done"] = now - done * 86_400_000
        if eid:
            r["eid"] = eid
        yield i, r


# ---------- что снимаем ----------
# app: {"screen", "theme", "skin", "pre" (js до метки), "delay_api"}
# mock: {"path", "q", "size", "theme"}
# share: {"kind": "s-m"/"s-d"/"gone", "theme", "pre"}
ITEMS = {
    # Главная
    "v1-head": {
        "before": dict(app=dict(screen="home"), marks=[dict(union=[dict(sel="#hTitle"), dict(text="Ты уже сделал")], label="Шапка и фото — полэкрана до первого действия")]),
        "a": dict(mock=dict(path="v1"), marks=[dict(union=[dict(text="Настроение", sel="h2,h3,b,span,div"), dict(text="Записать тревогу")], label="Сразу: настроение и «Записать тревогу»")]),
    },
    "v2-del": {
        "before": dict(app=dict(screen="home", pre=scroll(".op", 220)), marks=[dict(sel=".op .opdel", pad=8, label="«Удалить» на виду — легко нажать случайно", right=True)]),
        "a": dict(app=dict(screen="home", pre=scroll(".op", 220) + ";" + MOD_MORE), marks=[dict(sel=".op .opmore", pad=6, label="Удаление — в меню «⋯»", right=True)]),
    },
    "v3-chip": {
        "before": dict(app=dict(screen="hist", pre=leaf_scroll("Вчера", 60)), marks=[dict(sel=".e .t", text="Дома, Не мог", label="Место слеплено с текстом: «Дома, Не мог…»")]),
        "a": dict(app=dict(screen="hist", pre=leaf_scroll("Вчера", 60) + ";" + MOD_CHIP), marks=[dict(sel=".e .chipx", text="Дома", pad=5, label="Место — отдельной меткой", right=True)]),
    },
    "v5-load": {
        "before": dict(app=dict(screen="home", delay_api=True), marks=[dict(rect=[12, 380, 366, 420], dash=True, label="Пока грузится — пусто, потом экран «прыгает»")]),
        "a": dict(mock=dict(path="v1", q="state=skeleton"), marks=[dict(rect=[12, 380, 366, 420], label="Серые заготовки на месте будущих карточек")]),
    },
    "f6-practice": {
        "before": dict(app=dict(screen="home", pre=leaf_scroll("В процессе", 300)), marks=[dict(text="В процессе", sel="*", pad=10, dash=True, label="После тяжёлой записи — ни одной подсказки")]),
        "a": dict(app=dict(screen="home", pre=MOD_PRACTICE + ";" + scroll("#pracx", 120)), marks=[dict(sel="#pracx", pad=4, label="Подсказка практики по уровню тревоги")]),
    },
    # Запись
    "f1-quick": {
        "before": dict(app=dict(screen="rec"), marks=[dict(rect=[8, 150, 374, 690], label="Длинная форма: много блоков, чтобы просто записать")]),
        "a": dict(mock=dict(path="v4", q="sheet=s1"), marks=[dict(text="Насколько сильно?", up=1, label="Шаг 1: только уровень — одно касание")]),
        "b": dict(mock=dict(path="v4", q="sheet=s1&step=2"), marks=[dict(text="Где и что случилось?", up=1, label="Шаг 2: где и что — по желанию")]),
    },
    "f4-voice": {
        "before": dict(app=dict(screen="rec", pre="document.querySelector(\"details[data-k=note] summary\").click()", post="document.querySelector('[data-dict]').scrollIntoView({block:'center'})"), marks=[dict(sel="[data-dict]", pad=6, label="Голос есть, но только в самом низу — в «Комментарии»")]),
        "a": dict(mock=dict(path="v4", q="sheet=s1&step=2"), marks=[dict(sel="[aria-label='Надиктовать']", pad=6, label="🎙 Кнопка голоса прямо в поле «что случилось»")]),
    },
    "f5-traps": {
        "before": dict(app=dict(screen="rec"), marks=[dict(text="Какие мысли были", up=2, label="Мысли — только свободный текст")]),
        "a": dict(app=dict(screen="rec", pre=MOD_TRAPS + ";" + scroll("#trapx", 260)), marks=[dict(sel="#trapx", pad=4, label="Подсказки «ловушек мышления» одним касанием")]),
    },
    # История
    "v8-filters": {
        "before": dict(app=dict(screen="hist", ), marks=[dict(sel="#histF", label="Фильтры в два ряда"), dict(sel=".fab", circle=True, pad=4, label="Кнопка закрывает текст записи", right=True)]),
        "a": dict(app=dict(screen="hist", pre=MOD_HIST), marks=[dict(sel="#histF", label="Фильтры в одну строку"), dict(sel="#newx", pad=5, label="«＋» — в шапке, текст не закрывает", right=True, below=True)]),
    },
    "f2-cal": {
        "before": dict(app=dict(screen="hist"), marks=[dict(sel="summary", text="Календарь", label="Календарь спрятан в свёрнутом блоке")]),
        "a": dict(mock=dict(path="v5", q="go=cal"), marks=[dict(union=[dict(text="Лента"), dict(text="Календарь")], label="Вкладки «Лента / Календарь», день красится по пику")]),
    },
    # Меню
    "v4-menu": {
        "before": dict(app=dict(screen="home", pre="document.getElementById('menuB').click()"), marks=[dict(sel="#side .sd-in", pad=-4, label="Меню — длинный список, всё одинаковое")]),
        "a": dict(mock=dict(path="v1", q="drawer=1"), marks=[dict(sel=".drawer", pad=-4, label="Разделы с группами и текущим экраном")]),
    },
    # Состояние
    "v9-kpi": {
        "before": dict(app=dict(screen="state", pre=scroll("#stAvg", 140)), marks=[dict(union=[dict(sel="#stAvg .kpi", text="—", nth=0), dict(sel="#stAvg .kpi", text="—", nth=1), dict(sel="#stAvg .kpi", text="—", nth=2)], label="Пустые плитки «—»")]),
        "a": dict(app=dict(screen="state", pre=MOD_KPI + ";" + scroll("#stAvg", 140)), marks=[dict(sel="#kpix", label="Вместо «—» — понятная подсказка")]),
    },
    "f3-insight": {
        "before": dict(app=dict(screen="state"), marks=[dict(text="Общий настрой", sel="*", up=1, dash=True, label="Цифры есть, вывода — нет")]),
        "a": dict(app=dict(screen="state", pre=MOD_INSIGHT), marks=[dict(sel="#insx", pad=4, label="Короткий вывод простыми словами")]),
    },
    # Настройки
    "v9-rem": {
        "before": dict(app=dict(screen="set", pre=scroll("#remB", 300)), marks=[dict(sel="#remB", label="«Вкл» — включено или нажать, чтобы включить?")]),
        "a": dict(app=dict(screen="set", pre=MOD_TOGGLE + ";" + scroll("#togx", 300)), marks=[dict(sel="#togx", label="Обычный переключатель")]),
    },
    "v11-big": {
        "before": dict(app=dict(screen="set"), marks=[dict(sel="#skinSeg", label="Нет режима «крупно и контрастно»")]),
        "a": dict(app=dict(screen="set", pre=MOD_BIG), marks=[dict(sel="#bigx", label="Третья кнопка «Крупно»", right=True)]),
        "b": dict(mock=dict(path="v7"), marks=[dict(text="Записать тревогу", label="Так выглядит: крупный шрифт, высокий контраст")]),
    },
    # Тема
    "v6-light": {
        "before": dict(app=dict(screen="home", theme="light"), marks=[dict(rect=[6, 8, 378, 360], label="В светлом Telegram приложение всё равно тёмное")]),
        "a": dict(mock=dict(path="v2", theme="light"), marks=[dict(rect=[6, 8, 378, 360], label="Настоящая светлая тема")]),
    },
    "v7-winter": {
        "before": dict(app=dict(screen="home", skin="winter"), marks=[dict(rect=[4, 4, 382, 52], label="Гирлянда налезает на заголовок", below=True), dict(text="Привет!", up=1, label="Синий «телеграмный» блок")]),
        "a": dict(mock=dict(path="v3"), marks=[dict(rect=[6, 8, 378, 360], label="Зима в своей палитре, без наложений")]),
    },
    # Психологу (в приложении)
    "p0-bl": {
        "before": dict(app=dict(screen="psy", pre=scroll("#shareBox", 60)), marks=[dict(text="Создать ссылку", sel="button", up=0, dash=True, pad=14, label="Без новой защиты ссылки для браузера просто нет — и не сказано почему")]),
        "a": dict(app=dict(screen="psy", pre=MOD_BL + ";" + scroll("#blBox", 300)), marks=[dict(sel="#blBox", label="Блок виден, но выключен: «нужна новая защита»")]),
    },
    # Психологу (браузер) — снимки ссылки /s/ берутся из блока E2E ниже
    "p1-mob": {
        "before": dict(share=dict(kind="s", size="m"), marks=[dict(sel=".tw", label="Таблица шире экрана, старые записи сверху")]),
        "a": dict(mock=dict(path="psy-a", size="m", theme="light"), marks=[dict(rect=[8, 300, 374, 530], label="Карточки, у каждого дня своя рамка")]),
        "b": dict(mock=dict(path="psy-d", size="m", theme="light"), marks=[dict(rect=[8, 160, 374, 670], label="Карточки с «пик → после»")]),
    },
    "p2-desk": {
        "before": dict(share=dict(kind="s", size="d"), marks=[dict(sel=".tw", label="Только таблица — сводки нет")]),
        "a": dict(mock=dict(path="psy-a", size="d", theme="light"), marks=[dict(text="Коротко за месяц", up=1, label="Сводка за месяц сверху")]),
        "b": dict(mock=dict(path="psy-c", size="d", theme="light"), marks=[dict(text="Сводка", sel="h2,h3,div,section", up=1, label="Сводка + календарь + записи на одном экране")]),
    },
    "p3-cal": {
        "before": dict(share=dict(kind="cal", size="m"), marks=[dict(sel=".cal", label="Цвет дня — по уровню «после», пик не виден")]),
        "a": dict(mock=dict(path="psy-c", size="m", theme="light", pre=leaf_scroll("Декабрь — пик за день", 20)), marks=[dict(text="Декабрь — пик за день", up=1, label="Цвет дня — по пику тревоги")]),
    },
    "p4-gone": {
        "before": dict(share=dict(kind="gone", size="m"), marks=[dict(sel="body", pad=-10, label="Отозванная ссылка — голый текст")]),
        "a": dict(mock=dict(path="psy-d", q="state=revoked", size="m", theme="light"), marks=[dict(rect=[12, 160, 366, 520], label="Понятный экран: что случилось и что делать")]),
    },
    # Политика
    "pol-mob": {
        "before": dict(policy=dict(size="m"), marks=[dict(rect=[4, 4, 382, 120], label="Меню-чипы обрезаны, всё одной карточкой", below=True)]),
        "a": dict(mock=dict(path="policy", q="style=doc", size="m", theme="light"), marks=[dict(rect=[8, 8, 374, 330], label="Документ с короткими разделами", below=True)]),
        "b": dict(mock=dict(path="policy", q="style=app&toc=1", size="m", theme="light"), marks=[dict(rect=[8, 8, 374, 600], label="Оглавление открывается списком", below=True)]),
    },
    "pol-desk": {
        "before": dict(policy=dict(size="d"), marks=[dict(rect=[8, 8, 1424, 130], label="Чипы-меню и сплошной текст", below=True)]),
        "a": dict(mock=dict(path="policy", q="style=doc", size="d", theme="light"), marks=[dict(rect=[8, 8, 1424, 884], label="Оглавление слева, текст колонкой", below=True)]),
    },
    # 25. «Поговорить потом» — «Было» с origin/main a3cecb4 (окно с кнопкой «Записать тему»).
    # П1–П3 тоже пересняты с a3cecb4 (рамки по дням) — отдельным запуском, без talk-*.
    # talk-empty снимается первым: остальные с talks=True сначала засевают темы.
    "talk-empty": {
        "before": dict(app=dict(screen="home", pre=center("#talkB")), marks=[dict(sel="#talkB", pad=5, label="Тем ещё нет")]),
        "a": dict(mock=dict(path="v1", q="talk=empty", pre=center(".talkc")), marks=[dict(sel=".talkc", pad=5, label="Тем ещё нет")]),
    },
    "talk-home": {
        "before": dict(talks=True, app=dict(screen="home", pre=center("#talkB")), marks=[dict(sel="#talkB", pad=5, label="Кнопка со счётчиком")]),
        "a": dict(mock=dict(path="v1", pre=center(".talkc")), marks=[dict(sel=".talkc", pad=5, label="Там же, под настроем")]),
        "b": dict(mock=dict(path="v3", q="lang=uk", pre=center(".talkc")), marks=[dict(sel=".talkc", pad=5, label="Зимняя тема, украинский")]),
    },
    "talk-win": {
        "before": dict(talks=True, app=dict(screen="home", pre="document.querySelector('#talkB').click()"), marks=[dict(sel="#talkM > *", pad=-3, label="Окно с темами")]),
        "a": dict(mock=dict(path="v1", q="sheet=talk"), marks=[dict(sel="#talk", pad=-3, label="Кнопка «Записать тему» и карточки")]),
        "b": dict(mock=dict(path="v2", q="sheet=talk", theme="light"), marks=[dict(sel="#talk", pad=-3, label="Светлая тема")]),
    },
    "talk-add": {
        "before": dict(talks=True, app=dict(screen="home", pre="document.querySelector('#talkB').click();document.querySelector('#tkAdd').click()"), marks=[dict(sel="#tkF", pad=5, label="Поле — после нажатия", below=True)]),
        "a": dict(mock=dict(path="v1", q="sheet=talk&add=1", pre="new Promise(r=>setTimeout(r,2500))"), marks=[dict(sel=".tkn", pad=5, label="Поле — после нажатия", below=True)]),
    },
    "talk-edit": {
        "before": dict(talks=True, app=dict(screen="home", pre="document.querySelector('#talkB').click();document.querySelector('#tkList [data-t=edit]').click()"), marks=[dict(sel="#tkF", pad=5, label="Поле внутри карточки", below=True)]),
        "a": dict(mock=dict(path="v1", q="sheet=talk&edit=t2", pre="new Promise(r=>setTimeout(r,2500))"), marks=[dict(sel=".tki.ed", pad=5, label="Поле внутри карточки", below=True)]),
    },
    "talk-draft": {
        "before": dict(talks=True, app=dict(screen="home", pre="document.querySelector('#talkB').click();document.querySelector('#tkAdd').click();"
                       "var t=document.querySelector('#tkT');t.value='Как просить о помощи';t.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#tkClose').click()",
                       post="document.querySelector('#talkB').click()"), marks=[dict(sel="#tkNew", pad=5, label="Есть черновик", below=True)]),
        "a": dict(mock=dict(path="v3", q="sheet=talk&draft=1&lang=uk", pre="new Promise(r=>setTimeout(r,2500))"), marks=[dict(sel=".tkn", pad=5, label="Есть черновик", below=True)]),
    },
    "talk-open": {
        "before": dict(talks=True, app=dict(screen="home", pre=center("#openList .tkgo")), marks=[dict(sel="#openList .tkgo", pad=5, label="Карточка «В процессе»", below=True)]),
        "a": dict(mock=dict(path="v1", pre=center(".tkgo")), marks=[dict(sel=".tkgo", pad=5, label="Карточка «В процессе»", below=True)]),
    },
    "talk-hist": {
        "before": dict(talks=True, app=dict(screen="hist", pre=center("article.e .tkgo")), marks=[dict(sel="article.e .tkgo", pad=5, label="Карточка в «Моём дневнике»")]),
        "a": dict(mock=dict(path="v1", q="go=hist", pre=center(".tkgo")), marks=[dict(sel=".tkgo", pad=5, label="Карточка в «Моём дневнике»")]),
    },
    "talk-psy": {
        "before": dict(share=dict(kind="talk", size="m"), marks=[dict(union=[dict(sel="[role=tab][data-v=talk]"), dict(sel=".view[data-v=talk]")], pad=4, label="Вкладка «Поговорить»")]),
        "a": dict(mock=dict(path="psy-a", q="tab=talk", theme="light", pre=center("[data-view=talk]")), marks=[dict(sel="[data-view=talk]", pad=4, label="Вкладка «Поговорить»")]),
        "b": dict(mock=dict(path="psy-d", q="tab=talk", theme="light"), marks=[dict(sel="[data-view=talk]", pad=4, label="Вкладка «Поговорить»")]),
    },
}


def ctx_new(br, size, theme, mobile=None):
    w, h, dpr = size
    mob = (w < 800) if mobile is None else mobile
    return br.new_context(viewport={"width": w, "height": h}, device_scale_factor=dpr, color_scheme=theme,
                          is_mobile=mob, has_touch=mob)


def mark_and_shoot(pg, marks, color, path):
    pg.wait_for_timeout(350)
    pg.evaluate(MARK_JS)
    miss = pg.evaluate("([s,c])=>__baMark(s,c)", [marks, color])
    pg.wait_for_timeout(120)
    pg.screenshot(path=str(path))
    if miss:
        print("  промах", path.name, miss)


def main(only):
    from auth import sign_init_data
    from playwright.sync_api import sync_playwright
    import test_e2e as E

    todo = {k: v for k, v in ITEMS.items() if not only or k in only}
    # статика макетов
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    handler = partial(Quiet, directory=str(DESIGN))
    mock_srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
    # приложение без E2E (как у большинства сейчас)
    db_dir = tempfile.mkdtemp()
    port = U.free_port()
    srv = U.start_server(port, db_dir)
    base = f"http://127.0.0.1:{port}"
    init = sign_init_data({"id": U.UID, "first_name": "Аня", "language_code": "ru"}, U.TOKEN)
    # приложение с E2E (админ — для ссылки в браузере)
    port2 = U.free_port()
    srv2 = E.start(port2, str(Path(tempfile.mkdtemp()) / "e2e.db"))
    base2 = f"http://127.0.0.1:{port2}"
    ia = sign_init_data({"id": E.ADMIN, "first_name": "Аня", "language_code": "ru"}, E.TOKEN)
    n = 0
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch()

            def app_page(theme="dark", skin="", delay_api=False, b=base, ini=init):
                ctx = ctx_new(br, M, theme)
                ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                if delay_api:
                    held = []  # ответы API «висят» — так видно, что на экране во время загрузки
                    ctx.route("**/api/**", lambda r: held.append(r))
                ctx.add_init_script(U.tg_stub(ini, theme))
                ctx.add_init_script("try{localStorage.setItem('lang','ru');localStorage.setItem('ad_onb','1');"
                                    f"localStorage.setItem('ad_skin','{skin}')}}catch(e){{}}")
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: print("  JS:", e))
                pg.goto(b + "/", wait_until="domcontentloaded" if delay_api else "load")
                pg.wait_for_timeout(1300 if not delay_api else 1500)
                pg.evaluate("document.querySelectorAll('#onb.on').forEach(x=>x.classList.remove('on'))")
                return ctx, pg

            # засеять демо в обе базы
            ctx, pg = app_page()
            now = int(time.time() * 1000)
            put = "([i,r,t])=>fetch('/api/entries/'+i,{method:'PUT',headers:{'X-Telegram-Init-Data':t,'Content-Type':'application/json'},body:JSON.stringify(r)}).then(x=>x.status)"
            for eid, rec in demo(now):
                pg.evaluate(put, [eid, rec, init])
            ctx.close()

            def seed_talks(b, ini):
                c, p = app_page(b=b, ini=ini)
                for eid, rec in talks(now):
                    p.evaluate(put, [eid, rec, ini])
                c.close()

            share = {}
            need_share = any("share" in s for it in todo.values() for s in it.values())
            if need_share:
                ctx, pg = app_page(b=base2, ini=ia)
                for eid, rec in demo(now):
                    pg.evaluate(put, [eid, rec, ia])
                if any(k.startswith("talk-") for k in todo):  # остальные пункты снимаются без тем
                    seed_talks(base2, ia)
                pg.reload()
                pg.wait_for_timeout(1300)
                pg.evaluate("document.querySelectorAll('#onb.on').forEach(x=>x.classList.remove('on'))")
                pg.click("#e2eGo")
                pg.wait_for_selector("#e2eCode:not([hidden])")
                code = pg.inner_text("#e2eV").replace("-", "").replace("\n", "").strip()
                pg.fill("#e2eChk", code[-4:].lower())
                pg.click("#e2eSaved")
                pg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
                pg.wait_for_timeout(800)
                pg.evaluate("__app.go('psy')")
                pg.wait_for_timeout(400)
                share["url"] = pg.evaluate(
                    "(async()=>{const r=await __app.api('POST','/api/shares',{link:true,days:30,expires_days:7});"
                    "await __app.shareMake(r.id,null,30);return {id:r.id,u:__app.shareUrl({id:r.id,url:r.url,fmt:2})}})()")
                # отдельная ссылка, которую отзовём, — для экрана «ссылка закрыта»
                share["gone"] = pg.evaluate(
                    "(async()=>{const r=await __app.api('POST','/api/shares',{link:true,days:30,expires_days:7});"
                    "await __app.shareMake(r.id,null,30);const u=__app.shareUrl({id:r.id,url:r.url,fmt:2});"
                    "await __app.api('DELETE','/api/shares/'+r.id);return u})()")
                ctx.close()

            seeded = False
            for iid, it in todo.items():
                for key, spec in it.items():
                    color = RED if key == "before" else GREEN
                    out = OUT / (f"{iid}-before.png" if key == "before" else f"{iid}-after-{key}.png")
                    if spec.get("talks") and not seeded:
                        seed_talks(base, init)
                        seeded = True
                    if "app" in spec:
                        a = spec["app"]
                        ctx, pg = app_page(a.get("theme", "dark"), a.get("skin", ""), a.get("delay_api", False))
                        if a.get("screen", "home") != "home":
                            pg.evaluate(f"(()=>{{const b=document.querySelector(\"[data-go='{a['screen']}']\");b&&b.click();scrollTo(0,0)}})()")
                            pg.wait_for_timeout(500)
                        if a.get("pre"):
                            pg.evaluate(a["pre"])
                        if a.get("post"):
                            pg.wait_for_timeout(700)
                            pg.evaluate(a["post"]); pg.wait_for_timeout(600)
                    elif "mock" in spec:
                        mk = spec["mock"]
                        ctx = ctx_new(br, M if mk.get("size", "m") == "m" else D, mk.get("theme", "dark"))
                        pg = ctx.new_page()
                        pg.on("pageerror", lambda e: print("  JS:", e))
                        q = mk.get("q", "")
                        pg.goto(f"{mock_base}/variants/{mk['path']}/index.html" + (f"?{q}" if q else ""))
                        pg.wait_for_timeout(1500)
                        if mk.get("pre"):
                            pg.evaluate(mk["pre"])
                    elif "share" in spec:
                        sh = spec["share"]
                        ctx = ctx_new(br, M if sh["size"] == "m" else D, "light")
                        pg = ctx.new_page()
                        pg.on("pageerror", lambda e: print("  JS:", e))
                        pg.goto(share["gone"] if sh["kind"] == "gone" else share["url"]["u"])
                        pg.wait_for_timeout(2500)
                        if sh["kind"] in ("cal", "talk"):
                            pg.click(f"[role=tab][data-v={sh['kind']}]")
                            pg.wait_for_timeout(400)
                    elif "policy" in spec:
                        ctx = ctx_new(br, M if spec["policy"]["size"] == "m" else D, "light")
                        pg = ctx.new_page()
                        pg.goto(base + "/help")
                        pg.wait_for_timeout(400)
                        pg.evaluate("location.hash='privacy'")
                        pg.wait_for_timeout(500)
                    mark_and_shoot(pg, spec["marks"], color, out)
                    ctx.close()
                    n += 1
            br.close()
    finally:
        srv.kill()
        srv2.kill()
        mock_srv.shutdown()
    print("ok", n, "png ->", OUT)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
