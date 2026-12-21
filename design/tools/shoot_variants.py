"""Скриншоты макетов design/variants/vN (390×844, DPR 2) -> design/shots/vN*.png.
Раздаёт папку design/ локальным http-сервером на 127.0.0.1 (file:// не грузит общие скрипты).
Запуск: python design/tools/shoot_variants.py [v1 v2 ...]"""
import http.server, socketserver, sys, threading
from functools import partial
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "shots"
# (вариант, суффикс, query, ждать мс, полная страница)
SHOTS = {
    "v1": [("", "", 1400, False), ("-menu", "drawer=1", 1500, False), ("-hist", "go=hist", 1400, False), ("-skeleton", "state=skeleton", 600, False)],
    "v2": [("", "", 1400, False), ("-menu", "drawer=1", 1500, False)],
    "v3": [("", "", 1400, False), ("-menu", "drawer=1", 1500, False)],
    "v4": [("", "", 1400, False), ("-sheet", "sheet=s1", 1500, False), ("-step2", "sheet=s1&step=2", 1500, False)],
    "v5": [("", "", 1400, False), ("-cal", "go=cal", 1400, False)],
    "v6": [("", "", 1400, False), ("-full", "", 1400, True)],
    "v7": [("", "", 1400, False), ("-menu", "drawer=1", 1500, False)],
}


def main(names):
    handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT))
    handler.log_message = lambda *a: None
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        n = 0
        with sync_playwright() as p:
            b = p.chromium.launch()
            for v in names:
                for suf, q, wait, full in SHOTS.get(v, [("", "", 1400, False)]):
                    for scheme in (["dark"] if v != "v2" else ["light"]):
                        ctx = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, color_scheme=scheme,
                                            has_touch=True, is_mobile=True)
                        pg = ctx.new_page()
                        errs = []
                        pg.on("pageerror", lambda e: errs.append(str(e)))
                        pg.goto(f"http://127.0.0.1:{port}/variants/{v}/index.html" + (f"?{q}" if q else ""))
                        pg.wait_for_timeout(wait)
                        if full: pg.evaluate("document.querySelectorAll('.rv').forEach(function(e){e.classList.add('in')})"); pg.wait_for_timeout(700)
                        pg.screenshot(path=str(OUT / f"{v}{suf}.png"), full_page=full)
                        if errs:
                            print(v, suf, "JS errors:", errs)
                        ctx.close(); n += 1
            b.close()
        srv.shutdown()
    print("ok", n, "png")


if __name__ == "__main__":
    main(sys.argv[1:] or list(SHOTS))
