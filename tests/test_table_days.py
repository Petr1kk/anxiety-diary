"""Таблица специалиста: каждый день — отдельный блок с рамкой (один день = один <tbody>).

Запуск: PYTHONIOENCODING=utf-8 python tests/test_table_days.py   (снимки: DAYS_SHOTS=<папка>)
Одни и те же выдуманные записи рисуют все три страницы: собранная сервером (main.py), /s/ (share.html), /p/ (psy.html).
"""
import datetime
import os
import sys
import tempfile
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port, tg_stub  # noqa: E402
from test_e2e import ADMIN, call, fails, ok, start  # noqa: E402

ZONE = "Europe/Kyiv"  # часовой пояс сервера по умолчанию; браузеру задаём тот же
SHOTS = os.environ.get("DAYS_SHOTS")
XSS = "<img src=x onerror=\"window.__xss=1\">"
LONG = ("Выдуманный комментарий: весь вечер готовился к выступлению, несколько раз переписывал план и проверял слайды. "
        "Потом вышел пройтись, стало спокойнее, и вернулся к делам уже без спешки. ") * 4


def seed():
    noon = datetime.datetime.now(ZoneInfo(ZONE)).replace(hour=12, minute=0, second=0, microsecond=0)

    def ts(ago, h, m=0):
        return int((noon - datetime.timedelta(days=ago)).replace(hour=h, minute=m).timestamp() * 1000)

    def key(ago):
        return (noon - datetime.timedelta(days=ago)).strftime("%Y-%m-%d")
    es = {
        "a1": {"ts": ts(5, 13, 7), "sit": "Не знаю", "bodyT": "Внутренний дискомфорт", "th": "Ничего конкретного, просто о работе",
               "level": 3, "helpT": "Само прошло спустя два часа", "note": "Отвлёкся на домашние дела"},
        "b0": {"kind": "day", "day": key(4), "ts": ts(4, 21), "bg": 2, "notes": [{"t": ts(4, 9), "bg": 2, "x": "Проснулся тревожным"},
                                                                              {"t": ts(4, 21), "bg": 1, "x": "К вечеру отпустило"}]},
        "b1": {"ts": ts(4, 10, 15), "endTs": ts(4, 14, 21), "sit": "Подготовка к выступлению", "bodyT": "Сердцебиение, тревожность",
               "th": "Не справлюсь, все заметят", "level": 3, "levelEnd": 5, "helpT": "Прогулка, дыхание", "note": LONG,
               "summary": "Переживал заранее, а прошло спокойно", "trig": ["x:Выступление"], "needs": ["x:Поддержка"]},
        "b2": {"ts": ts(4, 16, 40), "sit": "Созвон с командой", "bodyT": "Напряжение в плечах", "th": "Сейчас спросят меня", "level": 6},
        "b3": {"ts": ts(4, 19, 5), "sit": "Дорога домой", "level": 2, "note": XSS + " https://example.com/" + "a" * 90},
        "c1": {"ts": ts(3, 11), "sit": "Очередь в магазине", "bodyT": "Ком в горле", "level": 7, "levelEnd": 4, "helpT": "Музыка"},
        "d1": {"ts": ts(1, 9, 30), "sit": "Утро перед работой", "level": 4, "note": "Короткая заметка"},
        "d2": {"ts": ts(1, 18), "sit": "Разговор с соседом", "th": "Сказал лишнее", "level": 5, "helpT": "Отвлёкся на книгу"},
    }
    return es, [[1, key(5)], [4, key(4)], [1, key(3)], [2, key(1)]]


GEOM = """()=>{const v=document.querySelector('.view[data-v=table]'),tb=[...v.querySelectorAll('tbody')],tw=v.querySelector('.tw'),R=e=>e.getBoundingClientRect();
const x=r=>[...r.cells].map(c=>Math.round(R(c).left)),head=x(v.querySelector('thead tr'));
const th=getComputedStyle(tb[0].rows[0].cells[0]);
return {tables:v.querySelectorAll('table').length,heads:v.querySelectorAll('thead').length,rows:tb.map(b=>b.rows.length),
 dates:tb.map(b=>[...new Set([...b.rows].map(r=>r.cells[0].innerText.trim().slice(0,5)))]),
 bgFirst:tb.map(b=>[...b.rows].map(r=>r.className==='dayrow')),
 cols:tb.every(b=>[...b.rows].every(r=>r.className==='dayrow'||x(r).join()===head.join())),
 gaps:tb.slice(1).map((b,i)=>R(b.rows[0]).top-R(tb[i].rows[tb[i].rows.length-1]).bottom),
 radius:tb.every(b=>{const f=b.rows[0].cells,l=b.rows[b.rows.length-1].cells,g=getComputedStyle;return g(f[0]).borderTopLeftRadius==='14px'&&g(f[f.length-1]).borderTopRightRadius==='14px'&&g(l[0]).borderBottomLeftRadius==='14px'&&g(l[l.length-1]).borderBottomRightRadius==='14px'}),
 collapse:getComputedStyle(v.querySelector('table')).borderCollapse,
 fits:tw.scrollWidth<=tw.clientWidth,scroll:tw.scrollWidth-tw.clientWidth,page:document.documentElement.scrollWidth<=innerWidth,
 w:[...v.querySelectorAll('th')].map(c=>Math.round(R(c).width)),text:v.innerText}}"""
# слово разорвано, если его буквы стоят на разных строках (куски длиннее 20 знаков без пробела, например ссылки, не считаем)
TORN = """()=>{const out=[],w=document.createTreeWalker(document.querySelector('.view[data-v=table]'),NodeFilter.SHOW_TEXT);
while(w.nextNode()){const n=w.currentNode;for(const m of n.data.matchAll(/\\S+/g)){if(m[0].length>20)continue;const r=document.createRange();r.setStart(n,m.index);r.setEnd(n,m.index+m[0].length);
if(new Set([...r.getClientRects()].map(q=>Math.round(q.top))).size>1)out.push(m[0])}}return out}"""


def main_():
    from playwright.sync_api import sync_playwright
    from auth import sign_init_data
    port = free_port()
    os.environ["TZ_NAME"] = ZONE
    os.environ["RATE_LIMIT"] = "off"
    proc = start(port, os.path.join(tempfile.mkdtemp(), "t.db"))
    base = f"http://127.0.0.1:{port}"
    try:
        ia = sign_init_data({"id": ADMIN, "first_name": "A", "language_code": "ru"}, TOKEN)
        es, want = seed()
        for i, b in es.items():
            st, _ = call(base, ia, "PUT", "/api/entries/" + i, b)
            assert st == 200, (i, st)
        _, link = call(base, ia, "POST", "/api/shares", {"days": 30, "print": True})
        data = {"days": 30, "entries": list(es.values())}
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            texts = {}
            for name in ("сервер", "/s/", "/p/"):
                print(name)
                errs = []
                p = br.new_context(viewport={"width": 1690, "height": 815}, color_scheme="dark", timezone_id=ZONE).new_page()
                p.on("pageerror", lambda e: errs.append(str(e)))
                p.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                if name == "сервер":
                    p.goto(link["url"])
                else:
                    if name == "/p/":
                        p.add_init_script(tg_stub(ia, "dark"))
                    html = (ROOT / "app/static" / ("share.html" if name == "/s/" else "psy.html")).read_text(encoding="utf-8")
                    html = html.replace("\nmain();\n", "\n")  # без сети и ключей: рисуем готовые данные
                    p.route("**/days-test", lambda r, _q, h=html: r.fulfill(body=h, content_type="text/html; charset=utf-8"))
                    p.goto(base + "/days-test")
                    p.evaluate("d=>render(d)", data)
                g = p.evaluate(GEOM)
                texts[name] = g["text"]
                ok(g["tables"] == 1 and g["heads"] == 1, "одна таблица и одна шапка")
                ok(g["rows"] == [n for n, _ in want], f"один день — один блок {g['rows']}")
                ok(g["dates"] == [[k[8:] + "." + k[5:7]] for _, k in want], f"в блоке записи только своего дня {g['dates']}")
                ok(g["bgFirst"][1] == [True, False, False, False], "«Фон дня» — внутри своего дня, первым")
                ok(g["cols"], "колонки всех дней стоят под шапкой")
                ok(min(g["gaps"]) >= 12, f"промежуток между днями {g['gaps']}")
                ok(g["radius"] and g["collapse"] == "separate", "углы блоков скруглены")
                ok(not p.evaluate("window.__xss") and "<img src=x" in g["text"], "текст экранирован")
                for w in (1690, 1366, 1100):
                    p.set_viewport_size({"width": w, "height": 815})
                    g, torn = p.evaluate(GEOM), p.evaluate(TORN)
                    ok(g["fits"] and g["page"], f"{w}: таблица целиком, лишнее {g['scroll']}px, колонки {g['w']}")
                    ok(not torn, f"{w}: слова не разорваны {torn}")
                    ok(p.evaluate("Math.abs(document.querySelector('.tabs').getBoundingClientRect().left-document.querySelector('.view[data-v=table] .tw').getBoundingClientRect().left)<1"),
                       f"{w}: вкладки вровень с таблицей")
                p.set_viewport_size({"width": 390, "height": 815})
                g = p.evaluate(GEOM)
                moved = p.evaluate("(t=>{t.scrollLeft=9999;const x=t.scrollLeft;t.scrollLeft=0;return x})(document.querySelector('.view[data-v=table] .tw'))")
                ok(g["page"] and moved == g["scroll"] > 300, f"390: таблица листается вбок ({moved}px), страница — нет")
                ok(not p.evaluate(TORN), "390: слова не разорваны")
                p.set_viewport_size({"width": 1690, "height": 815})
                p.click("[role=tab][data-v=cal]")
                k = want[1][1]
                p.evaluate("k=>{document.querySelectorAll('.month').forEach(m=>m.hidden=!m.querySelector(`[data-d='${k}']`))}", k)
                p.click(f".cd.has[data-d='{k}']")
                day = p.locator(f".dayv[data-d='{k}']")
                ok(day.is_visible() and day.locator("tbody").count() == 1 and day.locator("tbody tr").count() == 4,
                   "календарь: день открывается одним блоком")
                if SHOTS and name == "/s/":
                    p.wait_for_timeout(600)
                    p.screenshot(path=os.path.join(SHOTS, "kalendar.png"), full_page=True)
                p.click("[role=tab][data-v=table]")
                p.emulate_media(media="print")
                p.set_viewport_size({"width": 1047, "height": 718})  # A4 альбомная минус поля
                g = p.evaluate(GEOM)
                ok(g["fits"] and g["page"], f"печать: по ширине листа ничего не обрезано ({g['scroll']}px)")
                ok(not p.evaluate(TORN), f"печать: слова не разорваны {p.evaluate(TORN)}")
                p.emulate_media(media="screen")
                if SHOTS and name == "/s/":
                    for w, sch, f in ((1690, "dark", "1_temnaya_1690"), (1690, "light", "2_svetlaya_1690"),
                                      (1100, "dark", "shirina_1100"), (390, "dark", "3_uzkiy_390")):
                        p.set_viewport_size({"width": w, "height": 815})
                        p.emulate_media(color_scheme=sch)
                        p.wait_for_timeout(200)
                        p.screenshot(path=os.path.join(SHOTS, f + ".png"), full_page=True)
                    p.emulate_media(media="print")  # иначе pdf() снимет экранные стили
                    p.pdf(path=os.path.join(SHOTS, "pechat.pdf"), prefer_css_page_size=True)
                    p.evaluate("d=>render(d)", {"days": 0, "entries": [
                        {**e, "ts": e["ts"] + i * 60000, "day": e.get("day")} for i in range(8) for e in es.values() if e.get("kind") != "day"]})
                    p.pdf(path=os.path.join(SHOTS, "pechat_dlinnaya.pdf"), prefer_css_page_size=True)
                ok(not errs, f"ошибок на странице нет {errs}")
            ok(texts["/s/"] == texts["/p/"], "/s/ и /p/ показывают одно и то же")
            br.close()
    finally:
        proc.kill()


if __name__ == "__main__":
    t0 = time.time()
    main_()
    print(f"\n{'ЕСТЬ ОШИБКИ: ' + str(len(fails)) if fails else 'Всё хорошо'} ({time.time() - t0:.0f} с)")
    sys.exit(1 if fails else 0)
