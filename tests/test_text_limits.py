"""Длинные тексты: новые пределы, рост полей, «Осталось N символов», ничего не обрезается и не теряется.

Запуск: PYTHONIOENCODING=utf-8 python tests/test_text_limits.py
Часть 1 — серверные пределы без шифрования. Часть 2 — приложение с шифрованием: сохранить, перезагрузить, показать,
сбой сети, клавиатура, сводка специалиста. Часть 3 — украинская версия.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port, tg_stub  # noqa: E402
from test_e2e import ADMIN, call, fails, ok, start  # noqa: E402

LIMITS = {"#winIn": 4000, "#grIn": 4000, "#mTxt": 4000, "#dayBG .bgn": 2000, "#supL": 4000, "#tkT": 4000, "#supIIn": 500,
          "#supCN": 80, "#supCP": 80}
DAY = 86400000


def text(tag, n):
    """Ровно n символов: метка, переводы строк, длинное слово без пробелов, хвост «КОНЕЦ»."""
    body = f"{tag} начало\nвторая строка " + "Ж" * 150 + " " + "слово за словом " * 400
    return body[:n - 5].rstrip().ljust(n - 5, "я") + "КОНЕЦ"


def main_():
    from playwright.sync_api import sync_playwright
    from auth import sign_init_data
    os.environ["RATE_LIMIT"] = "off"
    port = free_port()
    proc = start(port, os.path.join(tempfile.mkdtemp(), "t.db"))
    base = f"http://127.0.0.1:{port}"
    try:
        ia = sign_init_data({"id": ADMIN, "first_name": "A", "language_code": "ru"}, TOKEN)
        now = int(time.time() * 1000)
        print("1. Сервер без шифрования")
        for i, b in {"w0": {"kind": "win", "t": text("ПОБЕДА0", 4000), "ts": now - DAY},
                     "e0": {"ts": now - DAY, "sit": text("ЗАПИСЬ0", 4000), "level": 5, "open": False},
                     "day-2026-11-05": {"kind": "day", "day": "2026-11-05", "bg": 1, "ts": now - DAY,
                                        "notes": [{"t": now - DAY + k, "bg": 1, "x": text(f"Д{k}", 2000)} for k in range(40)]}}.items():
            st, _ = call(base, ia, "PUT", "/api/entries/" + i, b)
            ok(st == 200, f"{i}: сохранено ({st})")
        st, js = call(base, ia, "GET", "/api/state")
        got = {e["id"]: e for e in js["entries"]}
        ok(got["w0"]["t"] == text("ПОБЕДА0", 4000) and got["e0"]["sit"] == text("ЗАПИСЬ0", 4000), "4000 символов вернулись целиком")
        ok([n["x"] for n in got["day-2026-11-05"]["notes"]] == [text(f"Д{k}", 2000) for k in range(40)],
           "40 описаний по 2000 символов в одном дне целы")

        with sync_playwright() as pw:
            br = pw.chromium.launch()
            errs = []

            def page(w=390, h=800, lang="ru"):
                c = br.new_context(viewport={"width": w, "height": h}, is_mobile=True, has_touch=True)
                c.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                c.add_init_script(tg_stub(ia, "dark"))
                c.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
                p = c.new_page()
                p.set_default_timeout(10000)
                p.on("pageerror", lambda e: errs.append(str(e)))
                return p

            print("2. Приложение с шифрованием")
            a = page()
            a.goto(base + "/")
            a.click("#e2eGo")
            a.wait_for_selector("#e2eCode:not([hidden])")
            code = a.inner_text("#e2eV").replace("-", "").replace("\n", "").strip()
            a.fill("#e2eChk", code[-4:].lower())
            a.click("#e2eSaved")
            a.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
            a.wait_for_function("__app.xtra.length>0")

            def enter(p):
                p.goto(base + "/")
                p.wait_for_selector("#e2eIn", state="visible")
                p.fill("#e2eIn", code)
                p.click("#e2eOpen")
                p.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
                p.wait_for_function("__app.xtra.length>0")

            def go(p, s):
                p.evaluate(f"document.activeElement.blur();__app.go('{s}')")

            def open_day(p):
                go(p, "hist")
                p.evaluate("document.querySelector('#dayBG').hidden&&document.querySelector('#calG .cd[data-d]:not([disabled])').click()")
                p.wait_for_selector("#dayBG .bgn")

            def open_mom(p):
                go(p, "home")
                p.evaluate("document.querySelector('#momB').click()")

            def open_talk(p):
                go(p, "home")
                p.click("#talkB")
                p.click("#tkAdd")

            opens = {"#winIn": lambda p: go(p, "wins"), "#grIn": lambda p: go(p, "grat"), "#supL": lambda p: go(p, "sup"),
                     "#dayBG .bgn": open_day, "#mTxt": open_mom, "#tkT": open_talk}
            shuts = {"#mTxt": "#mNo", "#tkT": "#tkClose"}
            height = lambda p, s: p.locator(s).bounding_box()["height"]  # noqa: E731
            hint = lambda p, s: p.evaluate(  # noqa: E731
                "s=>{const e=document.querySelector(s),h=(e.closest('.tw,.addr')||e).nextElementSibling;"
                "return h&&h.matches('.left')&&!h.hidden?h.textContent:''}", s)

            open_day(a)
            for sel, n in LIMITS.items():
                ok(a.get_attribute(sel, "maxlength") == str(n), f"{sel}: предел {n}")

            for f in ("index.html", "index.uk.html"):
                ok('id="pickIn" maxlength="120"' in (ROOT / "app/static" / f).read_text(encoding="utf-8"), f"{f}: свой вариант остался 120")

            for sel, op in opens.items():
                op(a)
                n, h0 = LIMITS[sel], height(a, sel)
                a.fill(sel, "строка\n" * 5)
                h1 = height(a, sel)
                a.fill(sel, text("Т", n - 201))
                h2 = height(a, sel)
                ok(h0 < h1 <= h2 <= 361 and h0 <= 150, f"{sel}: растёт {h0:.0f} → {h1:.0f} → {h2:.0f}, есть потолок")
                ok(hint(a, sel) == "", f"{sel}: 201 до предела — подсказки нет")
                for left, want in ((200, "Осталось 200 символов"), (121, "Остался 121 символ"), (111, "Осталось 111 символов"),
                                   (2, "Осталось 2 символа"), (0, "Осталось 0 символов")):
                    a.fill(sel, text("Т", n - left))
                    ok(hint(a, sel) == want, f"{sel}: «{hint(a, sel)}»")
                ok(a.evaluate("document.documentElement.scrollWidth<=innerWidth"), f"{sel}: нет горизонтальной прокрутки")
                a.fill(sel, "")
                ok(abs(height(a, sel) - h0) < 1 and hint(a, sel) == "", f"{sel}: очистили — исходная высота, подсказки нет")
                if sel in shuts:
                    a.click(shuts[sel])
            go(a, "sup")
            a.fill("#supL", "")
            for left, want in ((51, ""), (50, "Осталось 50 символов"), (1, "Остался 1 символ")):
                a.fill("#supIIn", "я" * (500 - left))
                ok(hint(a, "#supIIn") == want, f"#supIIn: осталось {left} — «{want}»")
            a.fill("#supIIn", "")

            print("2а. Читалка и вставка")
            go(a, "wins")
            a.evaluate("window.__said=[];new MutationObserver(()=>{const t=document.querySelector('.sr-left')?.textContent;"
                       "if(t&&t!==__said.at(-1))__said.push(t)}).observe(document.body,{subtree:true,childList:true,characterData:true})")
            a.fill("#winIn", "я" * 3800)
            a.wait_for_timeout(1150)
            a.focus("#winIn")
            a.keyboard.press("End")
            a.keyboard.type("абвгдежзик")
            a.wait_for_timeout(1150)
            said = a.evaluate("__said")
            ok(said == ["Осталось 200 символов"], f"на 10 букв читалка молчит, порог назван один раз ({said})")
            ok(a.get_attribute(".left", "aria-hidden") == "true" and a.get_attribute(".sr-left", "role") == "status",
               "видимая строка скрыта от читалки, объявляет отдельная")
            a.keyboard.insert_text("ю" * 300)
            ok(len(a.input_value("#winIn")) == 4000 and "Вставилось не всё" in a.inner_text("#msg"), "вставка длиннее предела — есть сообщение")
            a.fill("#winIn", "")

            print("3. Сохранение, перезагрузка, показ")
            T = {k: text(k, n) for k, n in (("ПОБЕДА", 4000), ("БЛАГО", 4000), ("МОМЕНТ", 4000), ("ДЕНЬ", 2000),
                                            ("ПИСЬМО", 4000), ("ТЕМА", 4000))}
            INSP = "И" * 495 + "КОНЕЦ"
            h0 = height(a, "#winIn")
            a.fill("#winIn", T["ПОБЕДА"])
            a.click("#winAdd")
            a.wait_for_function("document.querySelector('#winIn').value===''")
            ok(abs(height(a, "#winIn") - h0) < 1, "после сохранения поле исходной высоты")
            go(a, "grat")
            a.fill("#grIn", T["БЛАГО"])
            a.click("#grAdd")
            a.wait_for_function("document.querySelector('#grIn').value===''")
            go(a, "sup")
            a.fill("#supL", T["ПИСЬМО"])
            a.fill("#supIIn", INSP)
            a.click("#supIAdd")
            a.wait_for_function("__app.xtra.some(x=>x.kind==='prefs'&&x.insp&&x.insp.length===1)")
            ok(a.input_value("#supL") == T["ПИСЬМО"], "письмо не стёрлось при добавлении вдохновения")
            open_mom(a)
            a.fill("#mTxt", T["МОМЕНТ"])
            a.click("#mScale [data-l='4']")
            a.wait_for_function("document.querySelector('#mTxt').value===''")
            open_day(a)
            a.fill("#dayBG .bgn", T["ДЕНЬ"])
            a.click("#dayBG .bgs")
            a.wait_for_selector("#dayBG .dn")
            open_talk(a)
            a.fill("#tkT", T["ТЕМА"])
            a.click("#tkSave")
            a.wait_for_function("__app.xtra.some(x=>x.kind==='talk')")

            b = page(360)
            enter(b)
            d = b.evaluate("({win:__app.xtra.filter(x=>x.kind==='win').map(x=>x.t),grat:__app.xtra.find(x=>x.kind==='grat').t,"
                           "p:__app.xtra.find(x=>x.kind==='prefs'),talk:__app.xtra.find(x=>x.kind==='talk').t,"
                           "sit:__app.entries.map(x=>x.sit),day:__app.entries.filter(x=>x.kind==='day').map(x=>x.notes.map(n=>n.x))})")
            ok(T["ПОБЕДА"] in d["win"] and d["grat"] == T["БЛАГО"] and d["talk"] == T["ТЕМА"], "победа, благодарность и тема целы")
            ok(T["МОМЕНТ"] in d["sit"] and d["p"]["letter"] == T["ПИСЬМО"] and d["p"]["insp"] == [INSP], "отметка, письмо и вдохновение целы")
            ok([T["ДЕНЬ"]] in d["day"] and [text(f"Д{k}", 2000) for k in range(40)] in d["day"],
               "описание дня и старый день из 40 описаний целы после включения шифрования")
            for scr, sel, want in (("wins", "#winList", T["ПОБЕДА"]), ("grat", "#grList", T["БЛАГО"]), ("sup", "#supI", INSP),
                                   ("hist", "#list", text("ЗАПИСЬ0", 4000)), ("home", "#openList", T["МОМЕНТ"])):
                go(b, scr)
                body = b.evaluate("s=>[...document.querySelectorAll(s)].map(e=>e.innerText).join('\\n')", sel)
                ok("КОНЕЦ" in body and want[:20].split("\n")[0] in body, f"{scr}: текст показан до конца")
                ok(b.evaluate("document.documentElement.scrollWidth<=innerWidth"), f"{scr}: 360px без горизонтальной прокрутки")
                wide = b.evaluate("[...document.querySelectorAll('.scr:not([hidden]) *')].filter(e=>e.clientWidth&&e.getBoundingClientRect()"
                                  ".right>innerWidth+1&&/Ж{50}|И{50}/.test(e.textContent)).length")
                ok(wide == 0, f"{scr}: длинное слово не вылезает")
            ok("начало\nвторая" in (go(b, "wins") or b.inner_text("#winList")), "перевод строки в победе виден")
            open_day(b)
            ok("КОНЕЦ" in b.inner_text("#dayBG .dn"), "описание дня показано до конца")
            b.click("#dayBG .dn")
            ok(b.input_value("#dayBG .bgn") == T["ДЕНЬ"] and height(b, "#dayBG .bgn") > 150, "правка: поле сразу высокое, текст цел")
            b.click("#dayBG .bgc")
            go(b, "sup")
            ok(b.input_value("#supL") == T["ПИСЬМО"] and height(b, "#supL") > 200, "письмо открывается сразу по росту")
            lines = b.evaluate("""()=>{const c=document.createElement('canvas').getContext('2d');c.font='26px sans-serif';
              const s='до '+'Ж'.repeat(300)+'😀'.repeat(60)+' после',o=wrap(c,s,500);
              return {fit:o.every(x=>c.measureText(x).width<=501),same:o.join('').replace(/ /g,'')===s.replace(/ /g,''),
                old:wrap(c,'один два\\nтри',500)}}""")
            ok(lines["fit"] and lines["same"] and lines["old"] == ["один два", "три"], "картинка-отчёт: длинное слово делится, буквы целы")

            print("4. Сбой сети: текст остаётся")
            b.route("**/api/entries/*", lambda r: r.abort())
            open_mom(b)
            b.fill("#mTxt", T["МОМЕНТ"])
            b.click("#mScale [data-l='3']")
            b.wait_for_function("document.querySelector('#msg').textContent.includes('Текст на месте')")
            ok(b.is_visible("#mTxt") and b.input_value("#mTxt") == T["МОМЕНТ"], "отметка: окно снова открыто, текст цел")
            b.touchscreen.tap(180, 8)
            ok(not b.is_visible("#mTxt"), "тап мимо закрывает окно")
            open_mom(b)
            ok(b.input_value("#mTxt") == T["МОМЕНТ"], "тап мимо не стирает текст")
            b.click("#mNo")
            open_mom(b)
            ok(b.input_value("#mTxt") == "", "«Отмена» стирает")
            b.click("#mNo")
            for scr, sel, btn, val in (("wins", "#winIn", "#winAdd", T["ПОБЕДА"]), ("grat", "#grIn", "#grAdd", T["БЛАГО"]),
                                       ("sup", "#supIIn", "#supIAdd", "Й" * 500)):
                go(b, scr)
                b.evaluate("document.querySelector('#msg').textContent=''")
                b.fill(sel, val)
                b.click(btn)
                b.wait_for_function("document.querySelector('#msg').textContent.includes('Не получилось')")
                ok(b.input_value(sel) == val, f"{sel}: при сбое текст в поле")
            ok(b.locator("#supI .chip").count() == 1, "несохранённое вдохновение не висит в списке")
            b.fill("#supL", "черновик письма")
            go(b, "home")
            go(b, "sup")
            ok(b.input_value("#supL") == "черновик письма", "несохранённое письмо переживает уход с экрана")
            b.unroute("**/api/entries/*")

            print("5. Клавиатура")
            for w in (360, 390):
                k = page(w, 780)
                enter(k)
                for sel, op in opens.items():
                    k.set_viewport_size({"width": w, "height": 780})
                    op(k)
                    k.locator(sel).tap()
                    k.set_viewport_size({"width": w, "height": 420})
                    k.wait_for_timeout(500)
                    k.fill(sel, "")
                    ys = []
                    for part in ("строка\n" * 4, "строка\n" * 9, "ещё немного слов " * 20):
                        k.keyboard.insert_text(part)
                        ys.append(k.locator(sel).bounding_box())
                    r = ys[-1]
                    ok(r["y"] >= 0 and r["y"] + r["height"] <= 420, f"{w} {sel}: поле целиком над клавиатурой")
                    btn = {"#winIn": "#winAdd", "#grIn": "#grAdd", "#dayBG .bgn": "#dayBG .bgs", "#tkT": "#tkSave"}.get(sel)
                    if btn:
                        q = k.locator(btn).bounding_box()
                        ok(q["y"] + q["height"] <= 421, f"{w} {sel}: кнопка над клавиатурой ({q['y'] + q['height']:.0f} из 420)")
                    y0 = k.evaluate("scrollY")
                    k.keyboard.type("абв")
                    ok(abs(k.evaluate("scrollY") - y0) <= 1 and abs(k.locator(sel).bounding_box()["y"] - r["y"]) <= 1, f"{w} {sel}: на буквах не прыгает")
                    k.fill(sel, "")
                    if sel in shuts:
                        k.set_viewport_size({"width": w, "height": 780})
                        k.wait_for_timeout(200)
                        k.click(shuts[sel])
                k.context.close()

            print("6. Сводка специалиста")
            url = b.evaluate("(async()=>{const r=await __app.api('POST','/api/shares',{days:30,expires_days:1,print:true});"
                             "await __app.shareMake(r.id,null,30);return __app.shareUrl({id:r.id,url:r.url,fmt:2})})()")
            s = br.new_context(viewport={"width": 390, "height": 800}).new_page()
            s.on("pageerror", lambda e: errs.append(str(e)))
            s.goto(url)
            s.locator("[role=tab][data-v=talk]").wait_for()
            allt = s.evaluate("document.body.textContent")
            for key in ("ПОБЕДА", "МОМЕНТ", "ДЕНЬ", "ТЕМА"):
                ok(T[key] in allt, f"/s/: {key} целиком")
            ok(T["ПИСЬМО"][:20] not in allt and INSP not in allt, "/s/: письма и вдохновений там нет")
            ok(s.evaluate("[...document.querySelectorAll('.sheet .u')].every(e=>getComputedStyle(e).whiteSpace==='pre-line')"), "/s/: строки не слипаются")

            print("7. Украинская версия")
            u = page(360, lang="uk")
            enter(u)
            go(u, "wins")
            for left, want in ((1, "Залишився 1 символ"), (3, "Залишилося 3 символи"), (12, "Залишилося 12 символів")):
                u.fill("#winIn", "я" * (4000 - left))
                ok(hint(u, "#winIn") == want, f"«{hint(u, '#winIn')}»")
            u.focus("#winIn")
            u.keyboard.insert_text("ю" * 300)
            ok("Вставилося не все" in u.inner_text("#msg"), "сообщение о вставке по-украински")
            ok(not errs, "без ошибок JS: " + "; ".join(errs)[:300])
            br.close()

        print("8. Большие зашифрованные записи")
        import main
        ok(main.BLOB_MAX * 1.2 < main.MAX_BODY, "зашифрованная запись предельного размера проходит и по размеру запроса")
        blob = lambda n: {"ts": now, "open": False, "blob": "A" * n}  # noqa: E731
        for n, want in ((main.BLOB_MAX, 200), (main.BLOB_MAX + 1, 400)):
            st, _ = call(base, ia, "PUT", "/api/entries/big", blob(n))
            ok(st == want, f"блоб {n}: {st}, ждали {want}")
        day = {"notes": [{"t": now, "bg": 1, "x": "ж" * 2000}] * 60}
        size = len(json.dumps(day, ensure_ascii=False).encode()) * 4 // 3
        ok(size < main.BLOB_MAX, f"60 полных описаний за день помещаются ({size})")
    finally:
        proc.terminate()
    print("\nИТОГ:", "OK" if not fails else f"{len(fails)} ошибок: " + "; ".join(fails))
    return 1 if fails else 0


def test_text_limits():
    import subprocess
    r = subprocess.run([sys.executable, __file__], env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]


if __name__ == "__main__":
    os.environ.setdefault("BOT_TOKEN", TOKEN)
    os.environ.setdefault("MASTER_KEY", __import__("test_e2e").MK)
    os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "unit.db"))
    sys.exit(main_())
