"""Корзина: удалённые записи можно вернуть в течение срока (users.trash_days).

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_trash.py
Нужно то же, что для tests/ui_check.py (aiohttp, aiogram, playwright + chromium).

API: удаление переносит в корзину; восстановление; «удалить навсегда»; очистка; «не хранить» (0 дн.);
чужую запись нельзя ни восстановить, ни удалить; записи из корзины не видны в state и по ссылке психолога;
просроченное стирается (db.purge_trash — её зовут при старте и раз в сутки).
Браузер (360×800, RU и UK): настройки → «Удалённые записи», вёрстка не шире экрана, «Восстановить», «Удалить навсегда».
Код выхода 1, если что-то не так.
"""
import os
import sqlite3
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port, tg_stub  # noqa: E402
from test_e2e import ok, fails, start, call, MK  # noqa: E402
from auth import sign_init_data  # noqa: E402

A, B = 5555, 6666
DEL_Q = {"ru": "Удалить навсегда? Вернуть будет нельзя.", "uk": "Видалити назавжди? Повернути буде неможливо."}
MOVE_Q = {"ru": "Запись переместится в удалённые", "uk": "Запис переміститься у видалені"}


def init(uid, lang="ru"):
    return sign_init_data({"id": uid, "first_name": "U", "language_code": lang}, TOKEN)


def ids(base, ini):
    _, s = call(base, ini, "GET", "/api/state")
    return {e["id"]: e for e in s.get("entries", [])}


def trash(base, ini):
    _, t = call(base, ini, "GET", "/api/trash")
    return {e["id"]: e for e in t.get("items", [])}


def put(base, ini, eid, open_=False, text=None):
    now = int(time.time() * 1000)
    st, _ = call(base, ini, "PUT", f"/api/entries/{eid}",
                 {"ts": now - 600000, "sit": text or ("ситуация " + eid), "level": 6, "open": open_})
    return st


def api(base, db_path):
    ia, ib = init(A), init(B)
    print("API")
    _, s = call(base, ia, "GET", "/api/state")
    ok(s.get("trash_days") == 30 and s.get("trash") == 0, "по умолчанию хранить 30 дн., корзина пуста")
    ok(all(put(base, ia, e) == 200 for e in ("e1", "e2", "e3")) and put(base, ia, "o1", open_=True) == 200, "записи созданы")

    st, _ = call(base, ia, "DELETE", "/api/entries/e1")
    st2, _ = call(base, ia, "DELETE", "/api/entries/o1?open=1")
    ok(st == 200 and st2 == 200, "удаление законченной и незаконченной — 200")
    cur, tr = ids(base, ia), trash(base, ia)
    ok("e1" not in cur and "o1" not in cur, "удалённые пропали из списка (state)")
    ok(set(tr) == {"e1", "o1"} and all(isinstance(x.get("deleted_at"), int) for x in tr.values()), "обе лежат в корзине с датой удаления")
    _, s = call(base, ia, "GET", "/api/state")
    ok(s.get("trash") == 2, "счётчик корзины в state = 2")

    # чужой пользователь
    st, _ = call(base, ib, "POST", "/api/trash/e1/restore")
    ok(st == 404 and "e1" in trash(base, ia) and "e1" not in ids(base, ia), "чужую запись восстановить нельзя (404)")
    st, _ = call(base, ib, "DELETE", "/api/trash/e1")
    ok(st == 404 and "e1" in trash(base, ia), "чужую запись удалить навсегда нельзя (404)")
    st, r = call(base, ib, "DELETE", "/api/trash")
    ok(st == 200 and r.get("n") == 0 and len(trash(base, ia)) == 2, "чужая «Очистить корзину» не трогает мою")
    ok(trash(base, ib) == {}, "у другого пользователя корзина пуста")

    # восстановление
    st, _ = call(base, ia, "POST", "/api/trash/o1/restore")
    cur = ids(base, ia)
    ok(st == 200 and "o1" in cur and cur["o1"].get("open") and "o1" not in trash(base, ia),
       "восстановленная незаконченная снова в «В процессе»")
    st, _ = call(base, ia, "POST", "/api/trash/e2/restore")
    ok(st == 404, "восстановить запись не из корзины нельзя (404)")

    # психолог: удалённая не видна
    call(base, ia, "DELETE", "/api/entries/e2")
    st, r = call(base, ia, "POST", "/api/shares", {"days": 30, "expires_days": 30, "print": True})
    ok(st == 200 and r.get("url"), "ссылка психологу создана")
    if r.get("url"):
        html = urllib.request.urlopen(r["url"], timeout=10).read().decode()
        ok("ситуация e3" in html and "ситуация e2" not in html and "ситуация e1" not in html,
           "у психолога видна живая запись и не видны удалённые")

    # удалить навсегда
    st, _ = call(base, ia, "DELETE", "/api/trash/e1")
    ok(st == 200 and "e1" not in trash(base, ia) and "e1" not in ids(base, ia), "«Удалить навсегда» — записи нет нигде")
    with sqlite3.connect(db_path) as c:
        ok(c.execute("SELECT COUNT(*) FROM entries WHERE id='e1'").fetchone()[0] == 0, "и в базе строки нет")
    st, _ = call(base, ia, "DELETE", "/api/trash/e1")
    ok(st == 404, "повторно — 404")

    # очистить корзину
    call(base, ia, "DELETE", "/api/entries/e3")
    st, r = call(base, ia, "DELETE", "/api/trash")
    ok(st == 200 and r.get("n") == 2 and trash(base, ia) == {}, f"«Очистить корзину» стёрла 2 записи (n={r.get('n')})")

    # настройки срока
    st, _ = call(base, ia, "PUT", "/api/settings", {"trash_days": 5})
    ok(st == 400, "неверный срок (5) — 400")
    for d in (7, 90, 30):
        st, _ = call(base, ia, "PUT", "/api/settings", {"trash_days": d})
        _, s = call(base, ia, "GET", "/api/state")
        ok(st == 200 and s.get("trash_days") == d, f"срок {d} дн. сохранился")

    # «не хранить»
    put(base, ia, "n1"), put(base, ia, "n2")
    call(base, ia, "DELETE", "/api/entries/n1")
    st, _ = call(base, ia, "PUT", "/api/settings", {"trash_days": 0})
    ok(st == 200 and trash(base, ia) == {}, "переход на «не хранить» очищает корзину")
    call(base, ia, "DELETE", "/api/entries/n2")
    with sqlite3.connect(db_path) as c:
        ok(c.execute("SELECT COUNT(*) FROM entries WHERE id IN ('n1','n2')").fetchone()[0] == 0 and trash(base, ia) == {},
           "при «не хранить» запись удаляется сразу, в корзину не попадает")
    call(base, ia, "PUT", "/api/settings", {"trash_days": 30})
    _, s = call(base, ib, "GET", "/api/state")
    ok(s.get("trash_days") == 30, "у другого пользователя свой срок (30)")

    # просрочка
    put(base, ia, "x1"), put(base, ia, "x2")
    call(base, ia, "DELETE", "/api/entries/x1")
    call(base, ia, "DELETE", "/api/entries/x2")
    with sqlite3.connect(db_path) as c:
        c.execute("UPDATE entries SET deleted_at=? WHERE id='x1'", (int(time.time()) - 31 * 86400,))
    from db import DB
    n = DB(db_path, MK).purge_trash()
    tr = trash(base, ia)
    ok(n == 1 and "x1" not in tr and "x2" in tr, f"просроченная (31 дн. при сроке 30) стёрта, свежая осталась (n={n})")
    call(base, ia, "PUT", "/api/settings", {"trash_days": 7})
    ok("x2" in trash(base, ia), "свежая переживает сокращение срока до 7 дн.")
    with sqlite3.connect(db_path) as c:
        c.execute("UPDATE entries SET deleted_at=? WHERE id='x2'", (int(time.time()) - 8 * 86400,))
    DB(db_path, MK).purge_trash()
    ok("x2" not in trash(base, ia), "при сроке 7 дн. запись 8-дневной давности стёрта")
    call(base, ia, "PUT", "/api/settings", {"trash_days": 30})


def browser(base):
    print("Браузер 360×800")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        for lang in ("ru", "uk"):
            ini = init(A, lang)
            for e in ("t1", "t2"):
                put(base, ini, f"{e}{lang}", text=f"тест корзины {e}")
                call(base, ini, "DELETE", f"/api/entries/{e}{lang}")
            put(base, ini, "live" + lang)
            ok(len(trash(base, ini)) == 2, f"[{lang}] в корзине 2 записи")
            ctx = br.new_context(viewport={"width": 360, "height": 800}, is_mobile=True, has_touch=True)
            ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
            ctx.add_init_script(tg_stub(ini, "dark"))
            ctx.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
            pg = ctx.new_page()
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(base + ("/uk" if lang == "uk" else "/"))
            pg.wait_for_function("typeof go==='function' && document.querySelector('#trashB')", timeout=10000)
            pg.wait_for_timeout(800)
            pg.evaluate("go('set')")
            pg.wait_for_selector("#trashB", state="visible", timeout=5000)
            lbl = pg.inner_text("#trashB").strip()
            ok("(2)" in lbl, f"[{lang}] пункт «{lbl}» показывает 2")
            ok(pg.locator("#trashSeg [data-v]").count() == 4, f"[{lang}] выбор срока: 4 варианта")
            # подтверждение удаления записи с текстом про корзину
            pg.click("#trashB")
            pg.wait_for_selector("#trashM.on .tr-it", timeout=5000)
            pg.screenshot(path=str(ROOT / "tests" / "out" / f"trash_{lang}.png"))
            # нижняя панель вкладок в uk шире 360 и без корзины (старая проблема) — ширину страницы меряем без неё
            d = pg.evaluate("""()=>{const nav=document.querySelector('nav.tabs');if(nav)nav.style.display='none';const W=document.documentElement.scrollWidth;if(nav)nav.style.display='';const m=document.querySelector('#trashM');
              const it=[...m.querySelectorAll('.tr-it')].map(x=>{const r=x.getBoundingClientRect();return [r.left,r.right]});
              const bt=[...m.querySelectorAll('.tr-it button, #trashClr')].map(b=>{const r=b.getBoundingClientRect();return [r.left,r.right,r.height]});
              return {W,it,bt}}""")
            ok(len(d["it"]) == 2, f"[{lang}] в списке 2 записи")
            ok(d["W"] <= 360 and all(l >= 0 and r <= 360 for l, r in d["it"]) and all(l >= 0 and r <= 360 for l, r, _ in d["bt"]),
               f"[{lang}] ничего не вылезает за 360px (ширина страницы {d['W']})")
            ok(all(h >= 32 for _, _, h in d["bt"]), f"[{lang}] кнопки достаточной высоты {[round(h) for _, _, h in d['bt']]}")
            first = pg.get_attribute("#trashList .tr-it", "data-id")
            pg.click(f'#trashList .tr-it[data-id="{first}"] button[data-a="res"]')
            pg.wait_for_selector(f'#trashList .tr-it[data-id="{first}"]', state="detached", timeout=5000)
            ok(first in ids(base, ini) and first not in trash(base, ini), f"[{lang}] «Восстановить» вернула запись на сервере")
            second = pg.get_attribute("#trashList .tr-it", "data-id")
            pg.click(f'#trashList .tr-it[data-id="{second}"] button[data-a="del"]')
            ok(pg.eval_on_selector("#confirm", "e=>e.classList.contains('on')") and pg.inner_text("#cQ").strip() == DEL_Q[lang],
               f"[{lang}] спрашивает «{DEL_Q[lang]}»")
            pg.click("#cYes")
            pg.wait_for_selector(f'#trashList .tr-it[data-id="{second}"]', state="detached", timeout=5000)
            ok(trash(base, ini) == {} and second not in ids(base, ini), f"[{lang}] «Удалить навсегда» — корзина пуста")
            ok(pg.locator("#trashList .tr-it").count() == 0 and pg.is_hidden("#trashClr"), f"[{lang}] список пуст, «Очистить» скрыта")
            ok(not errs, f"[{lang}] без ошибок на странице {errs[:2]}")
            ctx.close()
        br.close()


def main():
    port = free_port()
    db_path = os.path.join(tempfile.mkdtemp(), "t.db")
    (ROOT / "tests" / "out").mkdir(exist_ok=True)
    p = start(port, db_path)
    base = f"http://127.0.0.1:{port}"
    try:
        api(base, db_path)
        browser(base)
    finally:
        p.kill()
        if fails or sys.exc_info()[0]:
            out = p.stdout.read().decode("utf-8", "replace")
            print("--- server ---", out[-3000:])
    print("ИТОГ:", "OK" if not fails else f"{len(fails)} ошибок")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
