"""E2E этап 3: ссылка для психолога с ключом во фрагменте URL (#ключ).

Запуск: PYTHONIOENCODING=utf-8 python tests/test_e2e_share.py
Проверяет: страница /s/<token>#K открывается без Telegram и расшифровывает данные в браузере;
без ключа — «Ссылка неполная»; чужой ключ — понятная ошибка; ключ не уходит на сервер;
первое открытие учитывается (уведомление); печать; новая запись видна после пересборки;
/send для e2e-ссылки → 409; после закрытия доступа — 404; старые ссылки работают как раньше.
"""
import base64
import hashlib
import json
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
from test_e2e import ADMIN, SECRET, call, fails, ok, py_dec, start  # noqa: E402


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def raw_get(url):
    try:
        with urllib.request.urlopen(url, timeout=40) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")


def main():
    from playwright.sync_api import sync_playwright
    from auth import sign_init_data

    tmp = tempfile.mkdtemp()
    db_path = os.path.join(tmp, "t.db")
    port = free_port()
    proc = start(port, db_path)
    base = f"http://127.0.0.1:{port}"
    try:
        ia = sign_init_data({"id": ADMIN, "first_name": "A", "language_code": "ru"}, TOKEN)
        now = int(time.time() * 1000)
        for i in range(3):
            st, _ = call(base, ia, "PUT", f"/api/entries/e{i}",
                         {"ts": now - i * 60000, "sit": f"{SECRET}-{i}", "level": 4 + i, "open": i == 0})
            assert st == 200, st

        print("1. Старая ссылка (до E2E) — как раньше")
        st, old = call(base, ia, "POST", "/api/shares", {"days": 7})
        ok(st == 200 and old.get("fmt", 1) == 1, "без E2E создаётся обычная ссылка (fmt 1)")
        st, html = raw_get(old["url"])
        ok(st == 200 and f"{SECRET}-0" in html, "старая ссылка рендерится сервером с данными")

        with sync_playwright() as pw:
            br = pw.chromium.launch()

            def app_page():
                ctx = br.new_context(viewport={"width": 393, "height": 851}, is_mobile=True, has_touch=True)
                ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                ctx.add_init_script(tg_stub(ia, "dark"))
                ctx.add_init_script("try{localStorage.setItem('lang','ru')}catch(e){}")
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto(base + "/")
                pg.wait_for_timeout(1200)
                return ctx, pg, errs

            print("2. Переход на E2E через приложение")
            actx, apg, aerrs = app_page()
            apg.click("#e2eGo")
            apg.wait_for_selector("#e2eCode:not([hidden])")
            code = apg.inner_text("#e2eV").replace("-", "").replace("\n", "").strip()
            apg.fill("#e2eChk", code[-4:].lower())
            apg.click("#e2eSaved")
            apg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
            apg.wait_for_timeout(800)

            print("3. Новая ссылка из приложения")
            apg.evaluate("__app.go('psy')")
            apg.wait_for_timeout(300)
            apg.click("#shNew")
            apg.wait_for_function(
                "(__app.shares||[]).some(x=>x.fmt===2 && __app.shareUrl(x))", timeout=15000)
            url = apg.evaluate("(()=>{const x=__app.shares.find(x=>x.fmt===2);return __app.shareUrl(x)})()")
            ok("#" in url and "/s/" in url, "у ссылки есть ключ после #")
            token = url.split("/s/")[1].split("#")[0]
            key = url.split("#", 1)[1]
            K = unb64u(key)
            ok(len(K) == 32, "ключ 256 бит")
            con = sqlite3.connect(db_path)
            con.row_factory = sqlite3.Row
            row = con.execute("SELECT * FROM shares WHERE fmt=2").fetchone()
            ok(row is not None and row["blob"] and row["key_enc"], "в базе есть blob и key_enc")
            sid = None
            if row is not None:
                sid = row["sid"][:16]
                ok(sid == hashlib.sha256(token.encode()).hexdigest()[:16], "id ссылки = sha256(token)[:16]")
                db_txt = json.dumps(dict(row), ensure_ascii=False, default=str)
                ok(SECRET not in db_txt and key not in db_txt, "в базе нет открытого текста и ключа")
                ok(row["views"] == 0, "до открытия просмотров 0")

            print("4. Психолог открывает ссылку без Telegram")
            pctx = br.new_context(viewport={"width": 1100, "height": 900})
            pctx.add_init_script("window.__printed=0;window.print=()=>{window.__printed++}")
            reqs = []
            pctx.on("request", lambda r: reqs.append((r.url, r.post_data or "", json.dumps(r.headers))))
            ppg = pctx.new_page()
            def pgo(u):  # смена только #фрагмента страницу не перезагружает — открываем заново
                ppg.goto("about:blank")
                ppg.goto(u)
            perrs = []
            ppg.on("pageerror", lambda e: perrs.append(str(e)))
            ppg.goto(url)
            ppg.wait_for_selector("body[data-state]", timeout=15000)
            ok(ppg.evaluate("document.body.dataset.state") == "ok", "страница расшифровалась (state=ok)")
            txt = ppg.inner_text("body")
            ok(f"{SECRET}-0" in txt and f"{SECRET}-2" in txt, "записи видны психологу")
            ok("Telegram" not in "".join(perrs) and not perrs, "без ошибок JS: " + "; ".join(perrs)[:200])
            leak = [u for (u, b, h) in reqs if key in u or key in b or key in h]
            ok(not leak, "ключ не уходит на сервер (URL, тело, заголовки)")
            ok(any("/api/s/" + token in u for (u, _, _) in reqs), "данные берутся через /api/s/<token>")
            ppg.click("#prBtn")
            ok(ppg.evaluate("window.__printed") == 1, "кнопка «Печать / PDF» вызывает печать")

            print("5. Первое открытие учтено (уведомление)")
            r2 = con.execute("SELECT views,last_view FROM shares WHERE fmt=2").fetchone()
            ok(r2["views"] >= 1 and r2["last_view"], "views и last_view обновились")

            print("6. Без ключа и с чужим ключом")
            pgo(url.split("#")[0])
            ppg.wait_for_selector("body[data-state]", timeout=15000)
            ok(ppg.evaluate("document.body.dataset.state") == "nokey", "без # → nokey")
            ok("Ссылка неполная" in ppg.inner_text("body"), "текст «Ссылка неполная»")
            pgo(url.split("#")[0] + "#" + b64u(os.urandom(32)))
            ppg.wait_for_selector("body[data-state]", timeout=15000)
            ok(ppg.evaluate("document.body.dataset.state") == "badkey", "чужой ключ → badkey")
            ok(len(ppg.inner_text("#msg").strip()) > 10, "понятное сообщение об ошибке")

            print("7. Python расшифровывает blob тем же ключом")
            st, pub = call(base, "", "GET", "/api/s/" + token)
            ok(st == 200 and pub.get("blob"), "GET /api/s/<token> без авторизации → 200")
            if st == 200 and sid:
                d = py_dec(K, pub["blob"], "ad2|share|" + sid)
                ok(any(e.get("sit") == f"{SECRET}-1" for e in d.get("entries", [])), "blob = записи")

            print("8. Новая запись видна после пересборки")
            apg.evaluate(f"__app.saveX('new1', {{ts:{now + 1000}, sit:'НОВАЯ-{SECRET}', level:3}})")
            apg.wait_for_timeout(3500)
            pgo(url)
            ppg.wait_for_selector("body[data-state='ok']", timeout=15000)
            ok(f"НОВАЯ-{SECRET}" in ppg.inner_text("body"), "новая запись видна психологу")

            print("9. Перезапуск приложения: ключ из key_enc")
            actx.close()
            actx, apg, aerrs2 = app_page()
            if apg.is_visible("#e2eIn"):  # новый контекст = ключа на устройстве нет, вводим код
                apg.fill("#e2eIn", code)
                apg.click("#e2eOpen")
                apg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=30000)
            apg.wait_for_timeout(1500)
            apg.evaluate("__app.go('psy')")
            u2 = apg.evaluate(
                "(async()=>{for(let i=0;i<40;i++){const x=(__app.shares||[]).find(x=>x.fmt===2);"
                "if(x&&__app.shareUrl(x))return __app.shareUrl(x);await new Promise(r=>setTimeout(r,250))}return ''})()")
            ok(u2 == url, "после перезапуска ссылка та же (ключ восстановлен из key_enc)" + ("" if u2 == url else f" [{u2[:60]!r} vs {url[:60]!r}]"))
            ok(not aerrs and not aerrs2, "приложение без ошибок JS: " + "; ".join(aerrs + aerrs2)[:200])

            print("10. Ограничения сервера")
            if sid:
                st, _ = call(base, ia, "POST", f"/api/shares/{sid}/send", {})
                ok(st == 409, f"/send для e2e-ссылки → 409 (получено {st})")
                st, _ = call(base, "", "PUT", f"/api/shares/{sid}", {"blob": "x"})
                ok(st in (401, 403, 404), f"PUT без авторизации отклонён ({st})")
                st, _ = call(base, ia, "PUT", f"/api/shares/{sid}", {})
                ok(st == 400, "PUT без blob → 400")
            st, html = raw_get(base + "/s/" + token)
            ok(st == 200 and SECRET not in html and "<script" in html, "/s/<token> — статичная страница без данных")
            st, html = raw_get(old["url"])
            ok(st == 200 and SECRET not in html and "новую ссылку" in html,
               f"старая ссылка после шифрования: данных нет, просьба о новой ссылке (status {st})")

            print("11. Закрытие доступа")
            if sid:
                st, _ = call(base, ia, "DELETE", f"/api/shares/{sid}")
                ok(st == 200, "DELETE /api/shares/<id> → 200")
                st, _ = call(base, "", "GET", "/api/s/" + token)
                ok(st == 404, "после закрытия /api/s/<token> → 404")
                st, html = raw_get(base + "/s/" + token)
                ok(st == 404 and "доступ закрыт" in html and SECRET not in html, f"страница пишет «доступ закрыт» ({st})")
            br.close()
    finally:
        proc.terminate()

    print("\nИТОГ:", "OK" if not fails else f"{len(fails)} ошибок: " + "; ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
