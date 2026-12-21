"""Скриншоты ТЕКУЩИХ страниц психолога (/s/, /p/) и политики (/help#privacy).

Временная база с демо-записями, живая БД не трогается.
Запуск из корня репозитория:  python design/tools/shoot_psy_current.py
Результат: design/shots/psy-current/*.png — десктоп 1440×900 и телефон 390×844, светлая и тёмная.
"""
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ui_check as U  # noqa: E402
from shoot_current import demo  # noqa: E402

OUT = ROOT / "design" / "shots" / "psy-current"
OUT.mkdir(parents=True, exist_ok=True)
SIZES = {"d": (1440, 900), "m": (390, 844)}


def main() -> None:
    from auth import sign_init_data
    from playwright.sync_api import sync_playwright

    db_dir = tempfile.mkdtemp()
    port = U.free_port()
    srv = U.start_server(port, db_dir)
    base = f"http://127.0.0.1:{port}"
    init = sign_init_data({"id": U.UID, "first_name": "Аня", "language_code": "ru"}, U.TOKEN)
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context()
            ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
            ctx.add_init_script(U.tg_stub(init, "dark"))
            pg = ctx.new_page()
            pg.goto(base + "/")
            pg.wait_for_timeout(800)
            now = int(time.time() * 1000)
            for eid, rec in demo(now):
                pg.evaluate("([i,r,t])=>fetch('/api/entries/'+i,{method:'PUT',headers:{'X-Telegram-Init-Data':t,'Content-Type':'application/json'},body:JSON.stringify(r)})", [eid, rec, init])
            day = {"kind": "day", "bg": 2, "day": time.strftime("%Y-%m-%d", time.localtime(now / 1000 - 86400)),
                   "notes": [{"t": now - 86400_000, "bg": 2, "x": "С утра фоновая тревога"}], "ts": now - 86400_000}
            pg.evaluate("([r,t])=>fetch('/api/entries/dayx',{method:'PUT',headers:{'X-Telegram-Init-Data':t,'Content-Type':'application/json'},body:JSON.stringify(r)})", [day, init])
            r = pg.evaluate("(t)=>fetch('/api/shares',{method:'POST',headers:{'X-Telegram-Init-Data':t,'Content-Type':'application/json'},body:JSON.stringify({days:30,print:true})}).then(x=>x.json())", init)
            share = base + "/s/" + r["url"].split("/s/")[1]
            ctx.close()

            for theme in ("light", "dark"):
                for sz, (w, h) in SIZES.items():
                    c = br.new_context(viewport={"width": w, "height": h}, device_scale_factor=1 if sz == "d" else 2,
                                       is_mobile=sz == "m", color_scheme=theme)
                    p = c.new_page()
                    p.goto(share)
                    p.wait_for_timeout(700)
                    p.screenshot(path=str(OUT / f"s-{sz}-{theme}-table.png"))
                    p.click("[role=tab][data-v=cal]")
                    p.click(".cd.has >> nth=-1")
                    p.wait_for_timeout(500)
                    p.evaluate("scrollTo(0,0)")
                    p.screenshot(path=str(OUT / f"s-{sz}-{theme}-cal.png"), full_page=sz == "d")
                    p.click("[role=tab][data-v=wins]")
                    p.wait_for_timeout(200)
                    p.screenshot(path=str(OUT / f"s-{sz}-{theme}-wins.png"))
                    p.goto(base + "/help")
                    p.wait_for_timeout(300)
                    p.evaluate("location.hash='privacy'")
                    p.wait_for_timeout(300)
                    p.screenshot(path=str(OUT / f"policy-{sz}-{theme}.png"))
                    c.close()
            # /p/ в обычном браузере (без Telegram) и битая /s/
            c = br.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True)
            c.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
            p = c.new_page()
            p.goto(base + "/p/abcdef123456")
            p.wait_for_timeout(600)
            p.screenshot(path=str(OUT / "p-m-notg.png"))
            p.goto(base + "/s/nonexistenttoken")
            p.wait_for_timeout(300)
            p.screenshot(path=str(OUT / "s-m-404.png"))
            c.close()
            br.close()
    finally:
        srv.kill()
    print("ok", len(list(OUT.glob("*.png"))), "png")


if __name__ == "__main__":
    main()
