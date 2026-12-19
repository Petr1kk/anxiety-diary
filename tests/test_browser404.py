"""Обычный браузер (не Telegram) видит «404», Telegram открывает приложение как раньше.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_browser404.py
Нужно то же, что для tests/ui_check.py (aiohttp, aiogram, cryptography, playwright + chromium).
Код выхода 1, если что-то не так.
"""
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port, tg_stub  # noqa: E402
from test_e2e import start  # noqa: E402

UID = 7777
fails: list[str] = []
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ok(cond, what):
    print(("  ✓ " if cond else "  ✗ ") + what)
    if not cond:
        fails.append(what)


def req(base, path, method="GET", headers=None, body=None):
    rq = urllib.request.Request(base + path, data=body, method=method, headers=headers or {})
    try:
        with NOPROXY.open(rq, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)


def is_fake404(st, body):
    return st == 200 and "404: Not Found" in body and len(body) < 1500 and "lists.js" not in body \
        and "telegram-web-app" not in body and "Дневник" not in body and "<title>" not in body


def main() -> int:
    from auth import sign_init_data
    from playwright.sync_api import sync_playwright

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    srv = start(port, str(Path(tempfile.mkdtemp()) / "t.db"))
    init = sign_init_data({"id": UID, "first_name": "T", "language_code": "ru"}, TOKEN)
    bad = sign_init_data({"id": UID, "first_name": "T"}, "000:wrong-token")
    tgq = "?tg=" + urllib.parse.quote(init, safe="")
    try:
        print("HTTP без Telegram:")
        for path in ("/", "/uk", "/?tg=abc", "/?tg=" + urllib.parse.quote(bad, safe="")):
            st, body, _ = req(base, path)
            ok(is_fake404(st, body), f"{path[:20]} → вид «404: Not Found», без приложения ({st}, {len(body)} байт)")
        for m, path in (("GET", "/api/state"), ("GET", "/api/lang"), ("PUT", "/api/quick"), ("GET", "/api/nope"),
                        ("DELETE", "/api/me")):
            st, body, _ = req(base, path, m)
            ok(st == 404 and body.strip() == "404: Not Found", f"{m} {path} без подписи → 404 ({st} {body[:30]!r})")
        st, body, _ = req(base, "/api/state", headers={"X-Telegram-Init-Data": bad})
        ok(st == 404, f"/api/state с чужой подписью → 404 ({st})")
        st, body, _ = req(base, "/nope")
        ok(st == 404 and body.strip() == "404: Not Found", "/nope → обычный 404 aiohttp (образец)")
        st, _, _ = req(base, "/api/clientlog", "POST", {"Content-Type": "text/plain"},
                       json.dumps({"kind": "err", "msg": "test"}).encode())
        ok(st == 204, f"/api/clientlog работает без подписи ({st})")
        st, body, _ = req(base, "/health")
        ok(st == 200 and body == "ok", f"/health изнутри → 200 ({st})")
        st, body, _ = req(base, "/health", headers={"X-Forwarded-For": "1.2.3.4", "X-Forwarded-Host": "x"})
        ok(st == 404 and body.strip() == "404: Not Found", f"/health через прокси → 404 ({st})")
        for path in ("/help", "/help?lang=uk"):
            st, body, _ = req(base, path)
            ok(st == 200 and len(body) > 2000, f"{path} → 200 ({st})")

        print("HTTP с подписью Telegram:")
        st, body, h = req(base, "/" + tgq)
        ok(st == 200 and "telegram-web-app" in body and "lists.js" in body, f"/?tg=<подпись> → приложение ({st}, {len(body)} байт)")
        ok(h.get("Cache-Control") == "no-cache" and h.get("Referrer-Policy") == "no-referrer", "заголовки no-cache и no-referrer")
        st, body, _ = req(base, "/uk" + tgq)
        ok(st == 200 and 'lang="uk"' in body, f"/uk?tg=<подпись> → украинское приложение ({st})")
        hdr = {"X-Telegram-Init-Data": init, "Content-Type": "application/json"}
        st, body, _ = req(base, "/api/state", headers=hdr)
        ok(st == 200, f"/api/state с подписью → 200 ({st})")
        st, body, _ = req(base, "/api/shares", "POST", hdr, json.dumps({"days": 30, "expires_days": 1, "print": True}).encode())
        share = json.loads(body).get("url", "") if st == 200 else ""
        ok(bool(share), f"ссылка психолога создана ({st})")
        if share:
            st, body, _ = req(base, urllib.parse.urlsplit(share).path)
            ok(st == 200 and "404" not in body[:200], f"/s/<токен> в обычном браузере → 200 ({st})")

        print("Браузер:")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()

            def ctx_new(stub_init=None, lang="ru"):
                ctx = browser.new_context(viewport={"width": 393, "height": 851}, is_mobile=True, has_touch=True)
                # настоящий telegram-web-app.js заменяем заглушкой (сети нет); подпись она берёт из Python
                body = tg_stub(stub_init, "dark") if stub_init else ""
                ctx.route("https://telegram.org/**", lambda r: r.fulfill(body=body, content_type="text/javascript"))
                ctx.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
                return ctx

            def opened(pg, reqs):
                pg.wait_for_timeout(1200)
                st = pg.evaluate("fetch('/api/state',{headers:{'X-Telegram-Init-Data':Telegram.WebApp.initData}}).then(r=>r.status)")
                return pg.locator("[data-go='rec']").count() > 0 and st == 200 and any("/lists.js" in u for u in reqs)

            # 1) обычный браузер: только «404», скрипты приложения не грузятся
            ctx = ctx_new()
            pg = ctx.new_page()
            reqs: list[str] = []
            pg.on("request", lambda r: reqs.append(r.url))
            for path in ("/", "/uk"):
                reqs.clear()
                pg.goto(base + path)
                pg.wait_for_timeout(400)
                txt = pg.evaluate("document.body.innerText").strip()
                ok(txt == "404: Not Found" and len(reqs) == 1, f"браузер {path}: текст {txt!r}, запросов {len(reqs)}")
            ctx.close()

            # 2) Telegram: подпись во фрагменте адреса (#tgWebAppData=…), как у всех клиентов Telegram
            frag = "#tgWebAppData=" + urllib.parse.quote(init, safe="") + "&tgWebAppVersion=8.0&tgWebAppPlatform=android"
            for lang, path in (("ru", "/"), ("uk", "/"), ("uk", "/uk"), ("ru", "/uk")):
                ctx = ctx_new(init, lang)
                pg = ctx.new_page()
                reqs = []
                errs: list[str] = []
                pg.on("request", lambda r, reqs=reqs: reqs.append(r.url))
                pg.on("pageerror", lambda e, errs=errs: errs.append(str(e)))
                pg.goto(base + path + frag)
                good = opened(pg, reqs)
                u = urllib.parse.urlsplit(pg.url)
                want = "/uk" if lang == "uk" else "/"
                ok(good and u.path == want and u.fragment.startswith("tgWebAppData=") and not errs,
                   f"Telegram {lang} {path}#tgWebAppData → приложение на {u.path} (ошибок JS: {len(errs)})")
                if lang == "ru" and path == "/":
                    pg.reload()
                    ok(opened(pg, reqs), "перезагрузка внутри Telegram — приложение снова открылось")
                ctx.close()

            # 3) подпись только в sessionStorage (как сохраняет telegram-web-app.js), фрагмента нет
            ctx = ctx_new(init)
            ctx.add_init_script("try{sessionStorage.setItem('__telegram__initParams',JSON.stringify({tgWebAppData:%s}))}catch(e){}"
                                % json.dumps(init))
            pg = ctx.new_page()
            reqs = []
            pg.on("request", lambda r: reqs.append(r.url))
            pg.goto(base + "/")
            ok(opened(pg, reqs), "подпись из sessionStorage → приложение")
            ctx.close()

            # 4) поддельная подпись во фрагменте → «404», без зацикливания
            ctx = ctx_new()
            pg = ctx.new_page()
            reqs = []
            pg.on("request", lambda r: reqs.append(r.url))
            pg.goto(base + "/#tgWebAppData=" + urllib.parse.quote(bad, safe=""))
            pg.wait_for_timeout(800)
            ok(pg.evaluate("document.body.innerText").strip() == "404: Not Found" and len(reqs) == 2,
               f"поддельная подпись → «404», запросов {len(reqs)} (без цикла)")
            ctx.close()
            browser.close()
    finally:
        srv.kill()
    print("\n" + ("Проблем не найдено ✅" if not fails else f"Проблемы ({len(fails)}):\n" + "\n".join("- " + f for f in fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
