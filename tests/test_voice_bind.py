"""Привязка голосовых и текстов из чата к конкретной записи (inbox.target, кнопки vb:…, /api/inbox/attach).

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_voice_bind.py
Нужно то же, что для tests/ui_check.py (aiohttp, aiogram, playwright + chromium).

Проверяет: колонки target/enc в inbox; кнопки бота (до 3 незаконченных записей за сегодня + «Новая запись»
+ «Решу в дневнике»); голосовая и текст попадают ровно в выбранную запись (голосовая с пометкой chat:1);
«Новая запись» создаёт запись; «Решу в дневнике» оставляет в «Из чата» без автоприкрепления;
E2E — сервер запоминает только id цели; HTTP /api/inbox/attach; браузер 360px (RU и UK): панель вкладок
не вылезает, блок «Из чата» с кнопкой «Прикрепить к…» прикрепляет к выбранной записи.
Код выхода 1, если что-то не так.
"""
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port, tg_stub  # noqa: E402
from test_e2e import ok, fails, start, call, MK, ADMIN  # noqa: E402
from auth import sign_init_data  # noqa: E402

A, C, E = 5555, 7777, 8888
ATT = {"ru": "Прикрепить к", "uk": "Прикріпити до"}


def init(uid, lang="ru"):
    return sign_init_data({"id": uid, "first_name": "U", "language_code": lang}, TOKEN)


def ents(base, ini):
    _, s = call(base, ini, "GET", "/api/state")
    return {e["id"]: e for e in s.get("entries", [])}


def put(base, ini, eid, ts, open_=True):
    st, _ = call(base, ini, "PUT", f"/api/entries/{eid}",
                 {"ts": ts, "sit": ["ситуация " + eid], "level": 5, "open": open_})
    return st


def main():
    port = free_port()
    db_path = os.path.join(tempfile.mkdtemp(), "t.db")
    p = start(port, db_path)
    base = f"http://127.0.0.1:{port}"
    ia = init(A)
    try:
        now = int(time.time() * 1000)
        lt = time.localtime()
        day0 = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)) * 1000)
        t1 = max(now - 60000, day0 + 1000)
        t2 = max(now - 30000, day0 + 2000)
        ok(put(base, ia, "e1", t1) == 200 and put(base, ia, "e2", t2) == 200
           and put(base, ia, "done", t2, open_=False) == 200, "записи созданы")

        os.environ.update({"BOT_TOKEN": TOKEN, "DB_PATH": db_path, "MASTER_KEY": MK,
                           "ADMIN_IDS": str(ADMIN), "WEBAPP_URL": base})
        os.environ.pop("E2E_USERS", None)
        import main as M

        print("БД")
        cols = {r[1] for r in sqlite3.connect(db_path).execute("PRAGMA table_info(inbox)")}
        ok({"target", "enc"} <= cols, "в inbox есть колонки target и enc")

        print("Кнопки бота")
        iid = M.to_inbox(A, {"k": "voice", "tg": "F1", "kind": "voice", "dur": 3, "text": "голос раз"})
        ok(bool(iid), "голосовая легла в inbox")
        kb = M.bind_kb(A, iid)
        rows = [(b.text, b.callback_data) for r in kb.inline_keyboard for b in r]
        texts = [t for t, _ in rows]
        cbs = [c for _, c in rows]
        ok(f"vb:{iid}:e1" in cbs and f"vb:{iid}:e2" in cbs, "кнопки к обеим незаконченным записям")
        ok(f"vb:{iid}:done" not in cbs, "завершённой записи в кнопках нет")
        ok(any("(в процессе)" in t and t.startswith("К записи ") for t in texts), "текст «К записи HH:MM (в процессе)»")
        ok(cbs[-2:] == [f"vb:{iid}:new", f"vb:{iid}:later"] and texts[-2:] == ["Новая запись", "Решу в дневнике"],
           "в конце «Новая запись» и «Решу в дневнике»")
        ok(cbs.index(f"vb:{iid}:e2") < cbs.index(f"vb:{iid}:e1"), "свежая запись первой")
        for k in range(3):
            put(base, ia, f"x{k}", t2 + 10 + k)
        n = sum(1 for c in M.bind_kb(A, iid).inline_keyboard for b in c if b.callback_data.split(":")[2] not in ("new", "later"))
        ok(n == 3, f"не больше 3 записей в кнопках (было {n})")
        for k in range(3):
            call(base, ia, "DELETE", f"/api/entries/x{k}?open=1")

        print("Голосовая → выбранная запись")
        r = M.bind_inbox(A, iid, "e1")
        ok(r.get("ok") and r.get("id") == "e1", "bind_inbox → e1")
        e = ents(base, ia)
        v = (e["e1"].get("voice") or [{}])[-1]
        ok(v.get("tg") == "F1" and v.get("chat") == 1, "голосовая в e1 с пометкой «из чата»")
        ok(not e["e2"].get("voice"), "в e2 (свежую) ничего не попало")
        ok(M.db.inbox_get(A, iid) is None, "из inbox удалена")

        print("Текст → выбранная запись")
        it = M.to_inbox(A, {"k": "text", "v": "текст в e2"})
        r = M.bind_inbox(A, it, "e2")
        ok(r.get("ok") and "текст в e2" in str(ents(base, ia)["e2"].get("note", "")), "текст попал в note записи e2")

        print("Новая запись")
        iv = M.to_inbox(A, {"k": "voice", "tg": "F2", "kind": "voice", "dur": 5})
        r = M.bind_inbox(A, iv, "new")
        ne = ents(base, ia).get(r.get("id"), {})
        ok(r.get("ok") and r.get("created") and ne.get("open") and (ne.get("voice") or [{}])[0].get("chat") == 1,
           "«Новая запись» создаёт незаконченную запись с голосовой")

        print("Решу в дневнике")
        il = M.to_inbox(A, {"k": "voice", "tg": "F3", "kind": "voice", "dur": 2})
        r = M.bind_inbox(A, il, "")
        g = M.db.inbox_get(A, il)
        ok(r.get("ok") and g and not g.get("target"), "осталась в inbox без цели")
        ok(not any(x.get("tg") == "F3" for en in ents(base, ia).values() for x in en.get("voice") or []),
           "автоприкрепления к свежей записи нет")
        ok(not M.bind_inbox(A, il, "nope").get("ok"), "чужая/несуществующая запись → ok False")
        ok(not M.bind_inbox(C, il, "e1").get("ok"), "чужой пользователь не прикрепит")

        print("HTTP /api/inbox/attach")
        st, _ = call(base, ia, "POST", "/api/inbox/attach", {"id": il, "target": "zzz"})
        ok(st == 404, f"несуществующая запись → 404 ({st})")
        st, _ = call(base, ia, "POST", "/api/inbox/attach", {"id": 5, "target": "e1"})
        ok(st == 400, f"плохой id → 400 ({st})")
        st, _ = call(base, init(C), "POST", "/api/inbox/attach", {"id": il, "target": "e1"})
        ok(st == 404, f"чужой inbox → 404 ({st})")
        st, j = call(base, ia, "POST", "/api/inbox/attach", {"id": il, "target": "e1"})
        ok(st == 200 and j.get("ok") and M.db.inbox_get(A, il) is None
           and any(x.get("tg") == "F3" and x.get("chat") == 1 for x in ents(base, ia)["e1"].get("voice", [])),
           "200 и голосовая в e1")

        print("E2E: сервер видит только id")
        call(base, init(E), "GET", "/api/state")
        h = M.db.h(E)
        con = sqlite3.connect(db_path)
        con.execute("UPDATE users SET e2e=1, pubkey='x' WHERE h=?", (h,))
        con.commit()
        M.db.put_blob(E, "q1", t1, True, "BLOB-Q1")
        icols = [r[1] for r in con.execute("PRAGMA table_info(inbox)")]
        row = {"id": "s1", "h": h, "ts": now, "enc": 0}
        for c in icols:
            if c not in row and c not in ("target",):
                row[c] = "sealed" if c in ("data", "blob", "box", "ct") else row.get(c, "sealed")
        try:
            con.execute(f"INSERT INTO inbox ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
            con.commit()
            r = M.bind_inbox(E, "s1", "q1")
            t = con.execute("SELECT target FROM inbox WHERE id='s1'").fetchone()
            ok(r.get("ok") and r.get("e2e") and t and t[0] == "q1", f"E2E: запомнена только цель, запись не тронута ({r}, {t})")
            b = con.execute("SELECT data, fmt FROM entries WHERE id='q1'").fetchone()
            ok(b == ("BLOB-Q1", 2), f"E2E: сервер в запись ничего не писал ({b})")
            g = M.db.inbox_get(E, "s1")
            ok(g and g.get("data") == "sealed", "E2E: входящее осталось запечатанным")
        except sqlite3.Error as ex:
            ok(False, f"E2E: не удалось вставить строку inbox ({ex}; колонки {icols})")
        con.close()

        print("Браузер 360px")
        im = M.to_inbox(A, {"k": "voice", "tg": "F4", "kind": "voice", "dur": 3})
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            for lang in ("ru", "uk"):
                ini = init(A, lang)
                ctx = br.new_context(viewport={"width": 360, "height": 800}, is_mobile=True, has_touch=True)
                ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                ctx.add_init_script(tg_stub(ini, "dark"))
                ctx.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda ex: errs.append(str(ex)))
                pg.goto(base + ("/uk" if lang == "uk" else "/"))
                pg.wait_for_timeout(1500)
                m = pg.evaluate("""() => {const n=document.querySelector('header .in'); if(!n) return null;
                    const bs=[...n.querySelectorAll('button')].filter(b=>b.offsetWidth);
                    return {sw:n.scrollWidth, cw:n.clientWidth, bad:bs.filter(b=>b.scrollWidth>b.clientWidth+1).map(b=>b.textContent.trim()),
                            out:bs.filter(b=>b.getBoundingClientRect().right>window.innerWidth+0.5).length, n:bs.length}}""")
                ok(m and m["sw"] <= m["cw"] and not m["bad"] and not m["out"] and m["n"] >= 1,
                   f"[{lang}] шапка с меню помещается в 360px ({m})")
                if lang == "ru":
                    box = pg.locator("#chatBox")
                    ok(box.is_visible(), "[ru] блок «Из чата» виден")
                    att = box.locator("[data-ca=att]").first
                    ok(ATT[lang] in (att.text_content() or ""), "[ru] кнопка «Прикрепить к…»")
                    att.click()
                    pg.wait_for_timeout(300)
                    pg.locator("#chatBox [data-ca=to][data-t=e2]").first.click()
                    pg.wait_for_timeout(1500)
                    ok(any(x.get("tg") == "F4" and x.get("chat") == 1 for x in ents(base, ia)["e2"].get("voice", [])),
                       "[ru] «Прикрепить к…» → голосовая в e2 на сервере")
                    ok(M.db.inbox_get(A, im) is None, "[ru] из inbox удалена")
                ok(not errs, f"[{lang}] нет ошибок JS {errs}")
                ctx.close()
            br.close()
    finally:
        p.kill()
    print("\nИТОГ:", "Проблем не найдено ✅" if not fails else f"Проблем: {len(fails)}")
    for f in fails:
        print(" -", f)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
