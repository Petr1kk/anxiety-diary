"""Проверка этапа 1 шифрования на устройстве (E2E): ключи, код восстановления, переход, «новый телефон».

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_e2e.py
Нужно то же, что для tests/ui_check.py (aiohttp, aiogram, cryptography, playwright + chromium).

Поднимает приложение с временной базой; 4242 — админ (ему предлагается переход), 5555 — обычный пользователь.
Код восстановления в вывод не печатается. Код выхода 1, если что-то не так.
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

ADMIN, USER = 4242, 5555
MK = "test-key-" + "x" * 40
SECRET = "секрет-тест-ситуация"
QUICK = {"sit": ["быстрое-" + SECRET], "body": [], "th": [], "help": [], "note": []}
fails: list[str] = []


def ok(cond, what):
    print(("  ✓ " if cond else "  ✗ ") + what)
    if not cond:
        fails.append(what)


def start(port, db_path):
    import subprocess
    env = {**os.environ, "BOT_TOKEN": TOKEN, "DB_PATH": db_path, "PORT": str(port), "MASTER_KEY": MK,
           "WEBAPP_URL": f"http://127.0.0.1:{port}", "ADMIN_IDS": str(ADMIN), "NO_PROXY": "*", "no_proxy": "*"}
    env.pop("E2E_USERS", None)
    code = ("import sys;sys.path.insert(0,'app');import main;from aiohttp import web;"
            f"web.run_app(main.make_app(),host='127.0.0.1',port={port},print=None)")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    import socket
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p
        except OSError:
            time.sleep(0.2)
    p.kill()
    raise SystemExit("Сервер не запустился:\n" + p.stdout.read().decode(errors="replace"))


def call(base, init, method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    rq = urllib.request.Request(base + path, data=data, method=method,
                                headers={"X-Telegram-Init-Data": init, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(rq, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw.decode(errors="replace")


def py_unwrap(code: str, wrapped: str, kdf: dict) -> bytes:
    """Независимая (Python) проверка формата: тот же PBKDF2 → AES-GCM, что в e2e.js."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    kek = hashlib.pbkdf2_hmac("sha256", code.encode(), base64.b64decode(kdf["salt"]), kdf["iter"], 32)
    o = json.loads(wrapped)
    return AESGCM(kek).decrypt(base64.b64decode(o["n"]), base64.b64decode(o["c"]), b"ad2|wrap")


def py_dec(dek: bytes, blob: str, aad: str):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    o = json.loads(blob)
    return json.loads(AESGCM(dek).decrypt(base64.b64decode(o["n"]), base64.b64decode(o["c"]), aad.encode()))


SS_STUB = """(() => { const W = window.Telegram.WebApp, P = 'ss_';
  W.SecureStorage = {
    setItem(k, v, cb){ localStorage.setItem(P+k, v); cb && cb(null, true) },
    getItem(k, cb){ const v = localStorage.getItem(P+k); cb && cb(null, v, false) },
    restoreItem(k, cb){ cb && cb('UNSUPPORTED') },
    removeItem(k, cb){ localStorage.removeItem(P+k); cb && cb(null, true) } };
})();"""


def main() -> int:
    from auth import sign_init_data
    from playwright.sync_api import sync_playwright

    tmp = tempfile.mkdtemp()
    db_path = str(Path(tmp) / "t.db")
    port = free_port()
    srv = start(port, db_path)
    base = f"http://127.0.0.1:{port}"
    ia = sign_init_data({"id": ADMIN, "first_name": "A", "language_code": "ru"}, TOKEN)
    iu = sign_init_data({"id": USER, "first_name": "U", "language_code": "ru"}, TOKEN)
    now = int(time.time() * 1000)
    try:
        print("1. Данные в старом формате (до перехода)")
        for init in (ia, iu):
            for i in range(3):
                st, _ = call(base, init, "PUT", f"/api/entries/e{i}", {"ts": now - i * 60000, "sit": f"{SECRET}-{i}", "level": 4 + i, "open": i == 0})
                assert st == 200, st
            call(base, init, "PUT", "/api/quick", QUICK)
        _, sh = call(base, ia, "POST", "/api/shares", {"days": 30, "expires_days": 30})
        share_url = sh["url"]
        with urllib.request.urlopen(share_url) as r:
            ok(SECRET in r.read().decode(), "ссылка для психолога до перехода показывает записи")
        _, su = call(base, iu, "GET", "/api/state")
        _, sa0 = call(base, ia, "GET", "/api/state")
        ok("e2e_offer" not in su and "e2e" not in su and "wrapped_dek" not in su, "обычному пользователю: в /api/state нет новых полей")
        ok(sa0.get("e2e_offer") is True, "админу предлагается переход (e2e_offer)")
        ok(set(sa0) - {"e2e_offer"} == set(su), "у админа до перехода остальные поля те же")
        st, _ = call(base, iu, "POST", "/api/e2e/setup", {})
        ok(st == 403, "не-админу переход запрещён (403)")

        with sync_playwright() as pw:
            br = pw.chromium.launch()

            def page(init, ss=False):
                ctx = br.new_context(viewport={"width": 393, "height": 851}, is_mobile=True, has_touch=True)
                ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                ctx.add_init_script(tg_stub(init, "dark"))
                ctx.add_init_script("try{localStorage.setItem('lang','ru')}catch(e){}")  # окно выбора языка не мешает
                if ss:
                    ctx.add_init_script(SS_STUB)
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto(base + "/")
                pg.wait_for_timeout(1200)
                return ctx, pg, errs

            print("2. Web Crypto в браузере")
            ctx, pg, errs = page(iu)
            r = pg.evaluate("""async () => { const E = window.E2E, out = {};
              const raw = E.rnd(32), k = await E.importDek(raw);
              const b = await E.enc(k, {a: 'тест', n: 1}, E.entryAad('x1'));
              out.round = JSON.stringify(await E.dec(k, b, E.entryAad('x1'))) === JSON.stringify({a: 'тест', n: 1});
              try { await E.dec(k, b, E.entryAad('x2')); out.aad = false } catch (e) { out.aad = true }
              const code = E.codeGen(); out.codeOk = E.codeNorm(E.codeFmt(code).toLowerCase().replace(/0/g, 'o')) === code;
              const w = await E.wrap(raw, code, 100000);
              out.unwrap = E.b64(await E.unwrap(w.wrapped_dek, w.kdf, code)) === E.b64(raw);
              try { await E.unwrap(w.wrapped_dek, w.kdf, E.codeGen()); out.bad = false } catch (e) { out.bad = e instanceof E.BadCode }
              out.reset = (await E.resetToken(code)).length === 64;
              out.e2eUi = !!document.querySelector('#e2eM.on');
              out.py = {code, raw: E.b64(raw), w};
              return out }""")
            ok(r["round"], "шифр/расшифровка AES-GCM туда-обратно")
            ok(r["aad"], "чужая запись (другой AAD) не расшифровывается")
            ok(r["codeOk"], "код: дефисы, строчные, O вместо 0 — нормализуется")
            ok(r["unwrap"], "ключ, обёрнутый кодом, открывается тем же кодом")
            ok(r["bad"], "неверный код → BadCode")
            ok(r["reset"], "reset-токен 256 бит")
            ok(not r["e2eUi"], "не-админу окно перехода не показывается")
            ok(py_unwrap(r["py"]["code"], r["py"]["w"]["wrapped_dek"], r["py"]["w"]["kdf"]) == base64.b64decode(r["py"]["raw"]),
               "Python (cryptography) открывает обёртку из браузера — формат совпадает")
            ok(not errs, "нет ошибок JS у обычного пользователя" + (f": {errs[:2]}" if errs else ""))
            ctx.close()

            print("3. Админ: переход")
            ctx, pg, errs = page(ia)
            ok(pg.is_visible("#e2eIntro") and pg.is_visible("#e2eM"), "админу показано окно «Новая защита»")
            pg.click("#e2eGo")
            pg.wait_for_selector("#e2eCode:not([hidden])")
            code = pg.inner_text("#e2eV").replace("-", "").replace("\n", "").strip()
            _codes.append(code)
            ok(len(code) == 28, "код показан (28 символов)")
            pg.fill("#e2eChk", "ZZZZ" if code[-4:] != "ZZZZ" else "YYYY")
            pg.click("#e2eSaved")
            ok("не совпали" in pg.inner_text("#e2eMsg"), "неверные последние 4 символа — не пускает дальше")
            pg.fill("#e2eChk", code[-4:].lower())
            pg.click("#e2eSaved")
            pg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
            pg.wait_for_timeout(800)
            ok("Новая защита включена" in pg.inner_text("#msg"), "сообщение «Новая защита включена»")
            ok(SECRET + "-1" in pg.content(), "записи видны в приложении после перехода")
            ok(not errs, "нет ошибок JS при переходе" + (f": {errs[:2]}" if errs else ""))

            con = sqlite3.connect(db_path)
            con.row_factory = sqlite3.Row
            sys.path.insert(0, str(ROOT / "app"))
            from db import DB
            d = DB(db_path, MK)
            ha, hu = d.h(ADMIN), d.h(USER)
            rows = con.execute("SELECT id, fmt, data FROM entries WHERE h=?", (ha,)).fetchall()
            ok(len(rows) == 3 and all(x["fmt"] == 2 for x in rows), "в базе у админа 3 записи, все fmt=2")
            ok(all(SECRET not in x["data"] and json.loads(x["data"]).get("v") == 2 for x in rows), "в базе только шифротекст {v:2,n,c}")
            u = con.execute("SELECT * FROM users WHERE h=?", (ha,)).fetchone()
            ok(u["e2e"] == 1 and u["rec_enc"] is None and SECRET not in (u["quick"] or ""), "users: e2e=1, rec_enc стёрт, quick зашифрован")
            bk = con.execute("SELECT kind, COUNT(*) c FROM e2e_backup WHERE h=? GROUP BY kind", (ha,)).fetchall()
            ok({x["kind"]: x["c"] for x in bk} == {"entry": 3, "quick": 1, "rec": 1}, "старые копии сохранены в e2e_backup (3 записи + quick + rec)")
            ok(d.list_entries(ADMIN) == [] and d.get_quick(ADMIN) is None, "сервер со своим MASTER_KEY записи админа больше не читает")
            dek = py_unwrap(code, u["wrapped_dek"], json.loads(u["kdf"]))
            e1 = py_dec(dek, [x for x in rows if x["id"] == "e1"][0]["data"], "ad2|entry|e1")
            ok(e1.get("sit") == SECRET + "-1" and e1.get("level") == 5, "по коду (вне сервера) запись расшифровывается — данные целы")
            ok(py_dec(dek, u["quick"], "ad2|quick") == QUICK, "quick расшифровывается")
            ok(con.execute("SELECT COUNT(*) FROM entries WHERE h=? AND fmt=1", (hu,)).fetchone()[0] == 3, "записи обычного пользователя не тронуты")
            _, su2 = call(base, iu, "GET", "/api/state")
            ok(su2 == su, "/api/state обычного пользователя не изменился")

            print("4. Админ: сервер не принимает старый формат, бот пишет по-старому → клиент перешифровывает")
            st, _ = call(base, ia, "PUT", "/api/entries/e9", {"ts": now, "sit": "plain"})
            ok(st == 409, "PUT открытым текстом от E2E-пользователя → 409")
            st, _ = call(base, ia, "POST", "/api/shares", {"days": 7})
            ok(st == 409, "ссылки для психолога у E2E → 409 (этап 3)")
            d.put_entry(ADMIN, "bot1", {"ts": now + 1, "sit": "из бота " + SECRET, "open": True})  # как делает бот
            pg.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # как при возврате в приложение
            pg.wait_for_timeout(1500)
            r = con.execute("SELECT fmt FROM entries WHERE h=? AND id='bot1'", (ha,)).fetchone()
            ok(r and r["fmt"] == 2, "запись от бота перешифрована клиентом (fmt=2)")
            ok(con.execute("SELECT COUNT(*) FROM e2e_backup WHERE h=? AND id='bot1'", (ha,)).fetchone()[0] == 1, "её старая копия в e2e_backup")
            ok("из бота" in pg.content(), "запись от бота видна в приложении")
            r = con.execute("SELECT data FROM entries WHERE h=? AND id='bot1'", (ha,)).fetchone()
            ok(r and SECRET not in r["data"] and py_dec(dek, r["data"], "ad2|entry|bot1")["sit"] == "из бота " + SECRET,
               "PUT из приложения уходит шифротекстом и расшифровывается кодом")
            ctx.close()

            print("5. «Новый телефон»: пустое хранилище → код → записи открываются")
            ctx, pg, errs = page(ia)
            ok(pg.is_visible("#e2eAsk"), "просит код восстановления")
            ok(SECRET not in pg.content(), "без кода записей не видно")
            pg.fill("#e2eIn", "0" * 28)
            pg.click("#e2eOpen")
            pg.wait_for_function("document.querySelector('#e2eMsg').textContent.includes('не подошёл')", timeout=30000)
            ok(True, "неверный код → «Код не подошёл»")
            fmt = "-".join(code[i:i + 4] for i in range(0, 28, 4)).lower()
            pg.fill("#e2eIn", fmt)
            pg.click("#e2eOpen")
            pg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=30000)
            pg.wait_for_timeout(800)
            ok(SECRET + "-2" in pg.content() and "из бота " + SECRET in pg.content(), "после кода (с дефисами, строчными) записи открылись")
            ok(not errs, "нет ошибок JS" + (f": {errs[:2]}" if errs else ""))
            ctx.close()

            print("6. Telegram SecureStorage (заглушка): ключ запоминается, повторно код не спрашивает")
            ctx, pg, errs = page(ia, ss=True)
            pg.fill("#e2eIn", code)
            pg.click("#e2eOpen")
            pg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=30000)
            ok(pg.evaluate("!!localStorage.getItem('ss_ad_dek_v2')"), "ключ положен в SecureStorage")
            pg.reload()
            pg.wait_for_timeout(1500)
            ok(not pg.is_visible("#e2eM") and SECRET in pg.content(), "после перезапуска открылось без кода")

            print("7. Сменить код и сброс PIN по коду")
            pg.evaluate("document.querySelector('#e2eNewCode').click()")
            pg.wait_for_selector("#e2eCode:not([hidden])")
            code2 = pg.inner_text("#e2eV").replace("-", "").replace("\n", "").strip()
            _codes.append(code2)
            pg.fill("#e2eChk", code2[-4:])
            pg.click("#e2eSaved")
            pg.wait_for_function("document.querySelector('#msg').textContent.includes('Код сменён')", timeout=60000)
            u = con.execute("SELECT wrapped_dek, kdf FROM users WHERE h=?", (ha,)).fetchone()
            ok(py_unwrap(code2, u["wrapped_dek"], json.loads(u["kdf"])) == dek, "новый код открывает тот же ключ")
            try:
                py_unwrap(code, u["wrapped_dek"], json.loads(u["kdf"]))
                ok(False, "старый код больше не работает")
            except Exception:
                ok(True, "старый код больше не работает")
            ctx.close()
            st, _ = call(base, ia, "PUT", "/api/pin", {"pin": "1234"})
            ok(st == 200, "PIN поставлен")
            from cryptography.hazmat.primitives.kdf.hkdf import HKDF
            from cryptography.hazmat.primitives import hashes
            reset = HKDF(hashes.SHA256(), 32, b"", b"ad2-pin-reset").derive(code2.encode()).hex()
            st, _ = call(base, ia, "POST", "/api/pin/recover", {"reset": "0" * 64})
            ok(st in (400, 403), "сброс PIN неверным токеном не проходит")
            st, _ = call(base, ia, "POST", "/api/pin/recover", {"reset": reset})
            ok(st == 200, "сброс PIN reset-токеном от кода (HKDF как в браузере) проходит")
            ok(not d.has_pin(ADMIN), "PIN снят")
            st, body = call(base, ia, "GET", "/api/state")
            ok(st == 200 and body.get("e2e") is True, "дневник открыт, e2e=True")

            print("8. Журнал ошибок (clientlog) вместе с E2E")
            ctx, pg, errs = page(ia)
            pg.fill("#e2eIn", code2)
            pg.click("#e2eOpen")
            pg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=30000)
            ok(SECRET in pg.content() and not errs, "E2E-страница с журналом ошибок открывается кодом, ошибок JS нет")
            pg.evaluate("setTimeout(()=>{throw new Error('e2e-test-boom')},0)")
            pg.wait_for_timeout(1200)
            ctx.close()
            logs = Path(tmp) / "logs"
            cl = (logs / "client.log").read_text(encoding="utf-8") if (logs / "client.log").exists() else ""
            ok("e2e-test-boom" in cl, "ошибка JS со страницы E2E дошла в client.log")
            alltxt = "".join(f.read_text(encoding="utf-8", errors="replace") for f in logs.glob("*.log*")) if logs.exists() else ""
            ok(not any(c in alltxt for c in _codes) and SECRET not in alltxt, "в журналах нет кода восстановления и текста записей")
            ok(not (logs / "errors.log").exists() or not (logs / "errors.log").read_text(encoding="utf-8").strip(),
               "errors.log сервера пуст")
            print("9. Страница психолога и откат")
            with urllib.request.urlopen(share_url) as r:
                page_txt = r.read().decode()
                ok(SECRET not in page_txt and "Попросите у него новую ссылку" in page_txt,
                   "старая ссылка после перехода: записей нет, просьба взять новую ссылку")
            with urllib.request.urlopen(base + "/health") as r:
                ok(r.status == 200, "health 200")
            from e2e_backup import main as bk_main  # noqa: F401  (проверка, что модуль импортируется)
            n = d.backup_restore(ha)
            ok(n == 4 and not d.is_e2e(ADMIN) and any(e["id"] == "e1" and e["sit"] == SECRET + "-1" for e in d.list_entries(ADMIN)),
               "аварийный откат из e2e_backup возвращает старые записи")
            br.close()
    finally:
        srv.kill()
        out = srv.stdout.read().decode(errors="replace")
        if "Traceback" in out:
            fails.append("Traceback в логе сервера")
            print(out[-3000:])
        if code_leak(out):
            fails.append("код восстановления попал в лог сервера")
    print()
    print("Проблем не найдено ✅" if not fails else "ПРОБЛЕМЫ:\n- " + "\n- ".join(fails))
    return 1 if fails else 0


_codes: list[str] = []


def code_leak(log: str) -> bool:
    return any(c and c in log for c in _codes)


if __name__ == "__main__":
    sys.exit(main())
