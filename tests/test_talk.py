"""«Поговорить потом»: темы для специалиста (kind:"talk").

Запуск: PYTHONIOENCODING=utf-8 python tests/test_talk.py   (снимки экранов: TALK_SHOTS=<папка>)
Часть 1 — без шифрования: страницу для специалиста собирает сервер. Часть 2 — шифрование на устройстве:
создание с главной и из записи, перезагрузка, правка, «Обсудили», удаление, ошибка сохранения,
статистика не меняется, /s/ и /p/ показывают вкладку, старая тема видна, текст экранирован.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port, tg_stub  # noqa: E402
from test_e2e import ADMIN, MK, call, fails, ok, start  # noqa: E402

PSY = 7001
DAY = 86400000
XSS = "<img src=x onerror=\"window.__xss=1\"><b>жирно</b>"
SHOTS = os.environ.get("TALK_SHOTS")


def server_page():
    import main
    now = int(time.time() * 1000)
    since = now - 7 * DAY
    n, h = main.share_talks([
        {"kind": "talk", "t": XSS, "ts": now - 90 * DAY},
        {"kind": "talk", "t": "обсудили недавно", "ts": now - 60 * DAY, "done": now - DAY},
        {"kind": "talk", "t": "обсудили давно", "ts": now - 60 * DAY, "done": now - 30 * DAY},
        {"kind": "talk", "t": "  ", "ts": now}, {"kind": "talk", "ts": now},
        {"kind": "talk", "t": "кривые даты", "ts": "x", "done": "y"},
        {"kind": "win", "t": "чужая победа", "ts": now}], since)
    ok(n == 1, f"сервер: ждёт одна тема ({n})")
    ok("<img" not in h and "&lt;img" in h, "сервер: текст экранирован")
    ok("обсудили недавно" in h and "обсудили давно" not in h, "сервер: обсуждённые — только за период")
    ok("чужая победа" not in h, "сервер: чужих видов записей нет")


def main_():
    from playwright.sync_api import sync_playwright
    from auth import sign_init_data
    from db import DB

    print("1. Страница, собранная сервером")
    os.environ.setdefault("BOT_TOKEN", TOKEN)
    os.environ.setdefault("MASTER_KEY", MK)
    os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "unit.db")
    server_page()

    db_path = os.path.join(tempfile.mkdtemp(), "t.db")
    port = free_port()
    os.environ["RATE_LIMIT"] = "off"
    proc = start(port, db_path)
    base = f"http://127.0.0.1:{port}"
    try:
        ia = sign_init_data({"id": ADMIN, "first_name": "A", "language_code": "ru"}, TOKEN)
        ip = sign_init_data({"id": PSY, "first_name": "P", "language_code": "ru"}, TOKEN)
        now = int(time.time() * 1000)
        seed = {
            "e1": {"ts": now - 40 * 60000, "sit": "Созвон с начальником", "level": 7, "open": True},
            "e2": {"ts": now - 5 * 3600000, "sit": "Ехал в метро в час пик", "level": 6, "levelEnd": 3, "open": False},
            "old": {"ts": now - 50 * DAY, "sit": "СТАРАЯ ЗАПИСЬ", "level": 5, "open": False},
            "w1": {"kind": "win", "t": "Сходил в магазин один", "ts": now - DAY},
            "tOld": {"kind": "talk", "t": "Тема старше периода", "ts": now - 45 * DAY},
            "tDone": {"kind": "talk", "t": "Обсудили недавно", "ts": now - 45 * DAY, "done": now - 2 * DAY},
            "tGone": {"kind": "talk", "t": "Обсудили давно", "ts": now - 60 * DAY, "done": now - 40 * DAY},
            "tX": {"kind": "talk", "t": XSS, "ts": now - 3 * DAY},
        }
        for i, b in seed.items():
            st, _ = call(base, ia, "PUT", "/api/entries/" + i, b)
            assert st == 200, (i, st)
        st, link = call(base, ia, "POST", "/api/shares", {"days": 30, "print": True})

        with sync_playwright() as pw:
            br = pw.chromium.launch()
            errs = []

            def ctx_page(init, w=390, lang="ru", skin="", **kw):
                c = br.new_context(viewport={"width": w, "height": 800}, **kw)
                c.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                if init:
                    c.add_init_script(tg_stub(init, "dark"))
                c.add_init_script(f"try{{localStorage.setItem('lang','{lang}');localStorage.setItem('ad_skin','{skin}')}}catch(e){{}}")
                p = c.new_page()
                p.on("pageerror", lambda e: errs.append(str(e)))
                return p

            def shot(p, name, **kw):
                if SHOTS:
                    p.wait_for_timeout(350)
                    p.screenshot(path=os.path.join(SHOTS, name + ".png"), **kw)

            def spec(p, name, done="Обсудили недавно"):
                """Проверка вкладки у специалиста."""
                tab = p.locator("[role=tab][data-v=talk]")
                tab.wait_for(timeout=15000)
                want = p.locator(".view[data-v=talk] ul.wins").first.locator("li").count()
                ok(f"({want})" in tab.inner_text(), f"{name}: вкладка «{tab.inner_text()}»")
                ok(tab.bounding_box()["height"] >= 44, f"{name}: вкладка от 44px")
                tab.click()
                txt = p.locator(".view[data-v=talk]").inner_text()
                ok(p.locator(".view[data-v=talk]").is_visible(), f"{name}: вкладка открывается")
                ok("Тема старше периода" in txt, f"{name}: старая необсуждённая тема видна")
                ok(done in txt and "Обсудили давно" not in txt, f"{name}: обсуждённые — за период")
                ok("<img src=x" in txt and not p.evaluate("window.__xss"), f"{name}: текст экранирован")
                ok("СТАРАЯ ЗАПИСЬ" not in p.content(), f"{name}: записей старше периода нет")
                ok(p.evaluate("document.documentElement.scrollWidth<=innerWidth"), f"{name}: нет горизонтальной прокрутки")
                p.emulate_media(media="print")
                ok(p.locator(".view[data-v=talk]").is_visible() and p.locator(".view[data-v=wins]").is_visible(),
                   f"{name}: темы есть в печати")
                p.emulate_media(media="screen")

            sp = ctx_page(None)
            sp.goto(link["url"])
            spec(sp, "сервер")

            print("2. Приложение: включаем шифрование")
            a = ctx_page(ia, is_mobile=True, has_touch=True)
            a.goto(base + "/")
            a.click("#e2eGo")
            a.wait_for_selector("#e2eCode:not([hidden])")
            code = a.inner_text("#e2eV").replace("-", "").replace("\n", "").strip()
            a.fill("#e2eChk", code[-4:].lower())
            a.click("#e2eSaved")
            a.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
            a.wait_for_timeout(800)

            def enter(pg):
                """Открыть приложение заново: в тесте ключ не хранится на устройстве, вход по коду."""
                pg.goto(base + "/")
                pg.wait_for_selector("#e2eIn", state="visible", timeout=20000)
                pg.fill("#e2eIn", code)
                pg.click("#e2eOpen")
                pg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
                pg.wait_for_function("__app.xtra.length>0", timeout=20000)

            talks = lambda: a.evaluate("__app.xtra.filter(x=>x.kind==='talk')")  # noqa: E731
            shown = lambda: a.evaluate(  # noqa: E731
                "['hist','state','self'].map(s=>{__app.go(s);const t=document.body.innerText;return t}).join('|')"
                ".replace(/\\d+ (мин|ч|сек)[^|\\n]*/g,'')"
                ".split('\\n').filter(x=>!/^(Поговорить об этом потом|Тема для встречи записана.*)?$/.test(x)).join('\\n')")
            a.evaluate("__app.go('home')")
            n_ent = a.evaluate("__app.entries.length")
            a.evaluate("document.querySelector('#msg').textContent=''")
            stat0 = shown()
            ok("Тема старше периода" not in stat0, "темы не видны в истории и статистике")
            a.evaluate("__app.go('home')")

            print("3. С главной")
            ok("2 темы ждут встречи" in a.inner_text("#talkB"), "счётчик на главной: " + a.inner_text("#talkN"))
            shot(a, "1_glavnaya_390")
            a.click("#talkB")
            n0 = len(talks())
            a.click("#tkSave")
            ok(len(talks()) == n0 and "Сначала напиши" in a.inner_text("#msg"), "пустая тема не сохраняется")
            z = a.evaluate("[...document.querySelectorAll('#msg')].map(e=>+getComputedStyle(e).zIndex)[0]")
            ok(z > a.evaluate("+getComputedStyle(document.querySelector('#talkM')).zIndex"), "сообщение видно поверх окна")
            a.route("**/api/entries/*", lambda r: r.abort())
            a.fill("#tkT", "Почему тревога по утрам")
            a.click("#tkSave")
            a.wait_for_timeout(300)
            ok(a.input_value("#tkT") == "Почему тревога по утрам" and len(talks()) == n0, "ошибка сохранения: текст на месте")
            a.click("#tkClose")
            a.click("#talkB")
            ok(a.input_value("#tkT") == "Почему тревога по утрам", "закрыл и открыл окно: текст на месте")
            a.unroute("**/api/entries/*")
            a.click("#tkSave")
            a.wait_for_function(f"__app.xtra.filter(x=>x.kind==='talk').length==={n0 + 1}")
            ok(a.input_value("#tkT") == "" and "Почему тревога по утрам" in a.inner_text("#tkList"), "тема сохранена и в списке")
            ok(a.locator("#tkList img").count() == 0 and not a.evaluate("window.__xss"), "список в приложении экранирован")
            small = a.evaluate("[...document.querySelectorAll('#talkM button')].filter(b=>b.offsetParent&&(b.offsetHeight<44||b.offsetWidth<44)).map(b=>b.textContent)")
            ok(not small, f"кнопки окна от 44px {small}")
            shot(a, "2_okno_390")
            a.click("#tkClose")

            print("4. Из записи")
            a.click('#openList [data-id="e1"] [data-a=talk]')
            ok(a.input_value("#tkT") == "Созвон с начальником", "ситуация подставлена («В процессе»)")
            a.fill("#tkT", "Созвон: почему я замираю")
            shot(a, "3_iz_zapisi_390")
            a.click("#tkSave")
            a.wait_for_function(f"__app.xtra.filter(x=>x.kind==='talk').length==={n0 + 2}")
            a.click("#tkClose")
            b1 = a.locator('#openList [data-id="e1"] [data-a=talk]')
            ok("записана" in b1.inner_text() and b1.bounding_box()["height"] >= 44, "на записи видно, что тема есть")
            b1.click()
            ok(a.input_value("#tkT") == "Созвон: почему я замираю" and a.is_visible("#tkSrc"), "повтор открывает ту же тему")
            a.fill("#tkT", "Созвон: замираю и молчу")
            a.click("#tkSave")
            a.wait_for_function("__app.xtra.some(x=>x.t==='Созвон: замираю и молчу')")
            ok(len(talks()) == n0 + 2, "вторая тема не создалась, текст изменён")
            a.click("#tkClose")
            a.evaluate("__app.go('hist')")
            b2 = a.locator('article.e[data-id="e2"] [data-a=talk]')
            b2.scroll_into_view_if_needed()
            ok(b2.is_visible() and b2.bounding_box()["height"] >= 44, "кнопка есть в «Мой дневник»")
            shot(a, "4_moy_dnevnik_390")
            b2.click()
            ok(a.input_value("#tkT") == "Ехал в метро в час пик", "ситуация подставлена («Мой дневник»)")
            a.click("#tkSave")
            a.wait_for_function(f"__app.xtra.filter(x=>x.kind==='talk').length==={n0 + 3}")
            a.click("#tkClose")

            print("5. Перезагрузка, «Обсудили», удаление")
            enter(a)
            a.wait_for_function(f"window.__app&&__app.xtra.filter(x=>x.kind==='talk').length==={n0 + 3}", timeout=20000)
            ok(shown() == stat0, "история, статистика и колесо не изменились от новых тем")
            a.evaluate("__app.go('home')")
            ok(any(t["t"] == "Созвон: замираю и молчу" and t.get("eid") == "e1" for t in talks()), "после перезагрузки темы на месте")
            a.click("#talkB")
            item = lambda t: a.locator("#tkList .tki", has_text=t)  # noqa: E731
            item("Почему тревога").locator("[data-t=done]").click()
            a.wait_for_function("__app.xtra.some(x=>x.t==='Почему тревога по утрам'&&x.done)")
            ok("done" in item("Почему тревога").get_attribute("class"), "«Обсудили» — тема внизу")
            item("Почему тревога").locator("[data-t=done]").click()
            a.wait_for_function("__app.xtra.some(x=>x.t==='Почему тревога по утрам'&&!x.done)")
            ok(True, "«Вернуть» работает")
            item("Почему тревога").locator("[data-t=edit]").click()
            a.fill("#tkT", "Тревога по утрам перед работой")
            a.click("#tkSave")
            a.wait_for_function("__app.xtra.some(x=>x.t==='Тревога по утрам перед работой')")
            ok(len(talks()) == n0 + 3, "изменение не создаёт новую тему")
            item("Ехал в метро").locator("[data-t=del]").click()
            a.wait_for_selector("#confirm.on")
            a.click("#cYes")
            a.wait_for_function(f"__app.xtra.filter(x=>x.kind==='talk').length==={n0 + 2}")
            ok(True, "удаление через подтверждение")
            a.click("#tkClose")
            ok(a.evaluate("__app.entries.length") == n_ent, "число обычных записей не изменилось")
            a.evaluate("(async()=>{await __app.api('DELETE','/api/entries/e1')})()")
            enter(a)
            a.wait_for_function("window.__app&&__app.entries.length>0", timeout=20000)
            ok(any(t["t"] == "Созвон: замираю и молчу" for t in talks()), "запись удалена, тема осталась")

            import sqlite3
            raw = Path(db_path).read_bytes() + (Path(db_path + "-wal").read_bytes() if Path(db_path + "-wal").exists() else b"")
            ok("Созвон: замираю".encode() not in raw and b'"talk"' not in raw, "в базе нет открытого текста и вида записи")
            sqlite3.connect(db_path).close()

            print("6. Специалист")
            url = a.evaluate(
                "(async()=>{const r=await __app.api('POST','/api/shares',{days:30,expires_days:1,print:true});"
                "await __app.shareMake(r.id,null,30);return __app.shareUrl({id:r.id,url:r.url,fmt:2})})()")
            s = ctx_page(None, 1000)
            s.goto(url)
            spec(s, "/s/")
            ok("eid" not in s.content(), "/s/: id записи не передаётся")
            shot(s, "5_ssylka_specialista", full_page=True)
            s360 = ctx_page(None, 360)
            s360.goto(url)
            spec(s360, "/s/ 360")
            shot(s360, "6_ssylka_specialista_360")

            js = a.evaluate("(async()=>{const r=await __app.api('POST','/api/shares',{days:30,expires_days:30});"
                            "await __app.shareMake(r.id,null,30);return r})()")  # как кнопка «Пригласить»
            db = DB(db_path, MK)
            ok(db.accept_psy_invite(js["invite"].split("psy_", 1)[1], PSY, "Анна") is not None, "приглашение принято")
            p = ctx_page(ip, 390)
            p.goto(base + "/p/" + js["id"])
            p.wait_for_timeout(1500)          # ключ устройства специалиста ушёл на сервер
            enter(a)                         # приложение владельца запечатывает ключ сводки
            a.wait_for_timeout(4000)
            p.reload()
            spec(p, "/p/")
            shot(p, "7_specialist_telegram_390")
            a.evaluate("__app.go('home')")
            a.click("#talkB")
            a.fill("#tkT", "Добавлено после выдачи доступа")
            a.click("#tkSave")
            a.wait_for_timeout(4000)
            p.reload()
            p.locator("[role=tab][data-v=talk]").click()
            ok("Добавлено после выдачи" in p.locator(".view[data-v=talk]").inner_text(), "открытый доступ обновился сам")

            print("7. Украинский, зима, 360")
            u = ctx_page(ia, 360, "uk", "winter", is_mobile=True, has_touch=True)
            enter(u)
            ok("Поговорити потім" in u.inner_text("#talkB") and "чекають на зустріч" in u.inner_text("#talkB"),
               "украинский: " + u.inner_text("#talkN"))
            u.click("#talkB")
            ok("Зберегти тему" in u.inner_text("#talkM") and "Вже обговорили" in u.inner_text("#talkM"), "украинский: окно")
            ok("ы" not in u.evaluate("[...document.querySelectorAll('#talkM label,#talkM .note,#talkM button,#talkM h2,#talkM h3')].map(e=>e.textContent).join()"),
               "украинский: русских подписей в окне нет")
            shot(u, "11_okno_ukr_360")
            a.evaluate("localStorage.setItem('ad_skin','winter');document.documentElement.dataset.skin='winter'")
            a.set_viewport_size({"width": 360, "height": 740})
            a.click("#tkClose")
            ok(a.evaluate("document.documentElement.scrollWidth<=innerWidth"), "360: главная без горизонтальной прокрутки")
            shot(a, "8_glavnaya_zima_360")
            a.click("#talkB")
            ok(a.evaluate("(e=>e.scrollWidth<=e.clientWidth)(document.querySelector('#talkM .fin-in'))"), "360: окно без прокрутки вбок")
            shot(a, "9_okno_zima_360")
            print("7б. Светлая и тёмная тема Telegram")
            look = """t=>{document.documentElement.dataset.theme=t;
              return ['#talkB','#talkB small','#talkM .fin-in','#tkT','#tkSave','.tki p'].map(q=>{
                const c=getComputedStyle(document.querySelector(q));return [q,c.color,c.backgroundColor,c.borderColor].join()}).join(';')}"""
            for skin in ("", "winter"):
                a.evaluate("s=>{document.documentElement.dataset.skin=s}", skin)
                seen = []
                for theme in ("light", "dark"):
                    a.evaluate(look, theme)
                    a.wait_for_timeout(400)
                    seen.append(a.evaluate(look, theme))
                ok(seen[0] == seen[1], f"{skin or 'обычное'}: цвета в светлой и тёмной теме одинаковые")
            print("8. Клавиатура")
            a.set_viewport_size({"width": 360, "height": 400})
            a.click("#tkT")
            a.evaluate("document.body.classList.add('kb-open');document.documentElement.style.setProperty('--vvh','400px')")
            a.wait_for_timeout(300)
            f, b = a.locator("#tkT").bounding_box(), a.locator("#tkSave").bounding_box()
            ok(f["y"] >= 0 and b["y"] + b["height"] <= 400 and f["y"] + f["height"] <= b["y"] + 1,
               f"поле и кнопка видны вместе (поле {f['y']:.0f}, кнопка до {b['y'] + b['height']:.0f} из 400)")
            shot(a, "10_klaviatura_360")
            ok(not errs, "без ошибок JS: " + "; ".join(errs)[:300])
            br.close()
    finally:
        proc.terminate()
    print("\nИТОГ:", "OK" if not fails else f"{len(fails)} ошибок: " + "; ".join(fails))
    return 1 if fails else 0


def test_talk():
    import subprocess
    r = subprocess.run([sys.executable, __file__], env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]


if __name__ == "__main__":
    sys.exit(main_())
