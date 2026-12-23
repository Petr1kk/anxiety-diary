"""Шапка с ☰ закреплена на всех экранах, нижнего меню нет, страница не шире экрана.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_header.py
Экраны 360×640 и 393×851, обычная и зимняя тема, русский и украинский. Telegram.WebApp подменён.
"""
import json
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

from test_voice_keep import ROOT, init, ok, fails, req, start_fake
from ui_check import SCREENS, free_port, tg_stub

M = """() => {const h=document.querySelector('header').getBoundingClientRect(),b=menuB.getBoundingClientRect();
  const top=document.elementFromPoint(b.left+b.width/2,b.top+b.height/2);
  return {sw:document.documentElement.scrollWidth,y:Math.round(scrollY),h:Math.round(h.top),hit:menuB.contains(top),hh:Math.round(h.height)}}"""


def main():
    folder = tempfile.mkdtemp()
    port = free_port()
    srv = start_fake(port, folder)
    for i in range(12):
        body = {"ts": int(time.time() * 1000) - i * 7200_000, "level": i % 10, "note": "Запись " * 12, "open": i == 0}
        req(port, init(7001), "PUT", f"/api/entries/h{i}", json.dumps(body), "application/json")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        for w, h in ((360, 640), (393, 851)):
            for skin in ("", "winter"):
                for lang in ("ru", "uk"):
                    c = br.new_context(viewport={"width": w, "height": h}, is_mobile=True, has_touch=True)
                    c.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                    c.add_init_script(tg_stub(init(7001, lang), "dark"))
                    c.add_init_script(f"localStorage.setItem('lang','{lang}');localStorage.setItem('ad_skin','{skin}')")
                    pg = c.new_page()
                    errs = []
                    pg.on("pageerror", lambda ex: errs.append(str(ex)))
                    pg.goto(f"http://127.0.0.1:{port}" + ("/uk" if lang == "uk" else "/"))
                    pg.wait_for_function("window.__app && __app.online")
                    pg.wait_for_timeout(500)
                    name = f"[{w} {skin or 'обычная'} {lang}]"
                    bad, hh = [], 0
                    for s in SCREENS:
                        pg.evaluate(f"go('{s}')")
                        pg.evaluate("window.scrollTo(0,500)")
                        pg.wait_for_timeout(60)
                        m = pg.evaluate(M)
                        hh = max(hh, m["hh"])
                        if m["sw"] > w or m["h"] != 0 or not m["hit"]:
                            bad.append((s, m))
                    ok(not bad, f"{name} {len(SCREENS)} экранов: шапка на месте, ☰ нажимается, ширина ≤ {w}, высота шапки до {hh} {bad[:3]}")
                    ok(pg.evaluate("!document.querySelector('nav.tabs')"), f"{name} нижнего меню нет")
                    pg.evaluate("go('hist')")
                    pg.evaluate("window.scrollTo(0,400)")
                    pg.screenshot(path=str(ROOT / f"tests/out/hd_{w}_{skin or 'std'}_{lang}_hist.png"))
                    pg.click("#menuB")
                    pg.wait_for_timeout(350)
                    ok(pg.is_visible("#side") and pg.locator("#side [data-go]").count() >= 5, f"{name} меню открывается после прокрутки")
                    pg.evaluate("go('rec')")
                    pg.evaluate("window.scrollTo(0,500)")
                    pg.wait_for_timeout(100)
                    pg.screenshot(path=str(ROOT / f"tests/out/hd_{w}_{skin or 'std'}_{lang}_rec.png"))
                    pg.evaluate("document.querySelectorAll('details').forEach(d=>d.open=true)")
                    pg.focus("#note")
                    pg.wait_for_timeout(500)
                    k = pg.evaluate("""() => {const n=note.getBoundingClientRect(),h=document.querySelector('header').getBoundingClientRect(),e=document.elementFromPoint(n.left+20,n.top+12);
                        return {under:n.top<h.bottom-1,seen:e===note||note.parentNode.contains(e)}}""")
                    ok(not k["under"] and k["seen"], f"{name} клавиатура: поле не под шапкой {k}")
                    pg.evaluate("document.activeElement.blur();go('home')")
                    pg.wait_for_timeout(250)
                    pg.screenshot(path=str(ROOT / f"tests/out/hd_{w}_{skin or 'std'}_{lang}_home.png"))
                    ok(not errs, f"{name} ошибок JS нет {errs[:2]}")
                    c.close()
        br.close()
    srv.kill()
    print("\nИТОГ:", "ОК" if not fails else f"Проблем: {len(fails)}")
    for f in fails:
        print(" -", f)
    return 1 if fails else 0


if __name__ == "__main__":
    (ROOT / "tests/out").mkdir(exist_ok=True)
    sys.exit(main())
