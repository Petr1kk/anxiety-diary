"""Скриншоты макетов политики и страницы психолога: десктоп 1440×900 и телефон 390×844, светлая и тёмная.
Сначала собирает политику (build_policy.py). Запуск из корня репозитория:
  python design/tools/shoot_psy_variants.py
Результат: design/shots/psy/*.png"""
import http.server, socketserver, subprocess, sys, threading
from functools import partial
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "shots" / "psy"
OUT.mkdir(parents=True, exist_ok=True)
SIZES = {"d": (1440, 900, 1), "m": (390, 844, 2)}
# (имя файла, путь, query, полная страница)
SHOTS = [
    ("policy-doc", "policy", "style=doc", False),
    ("policy-app", "policy", "style=app", False),
    ("policy-doc-mid", "policy", "style=doc&at=p3", False),
    ("policy-app-toc", "policy", "style=app&toc=1", False),
    ("psy-a", "psy-a", "", False),
    ("psy-b", "psy-b", "", False),
    ("psy-c", "psy-c", "", True),
    ("psy-d", "psy-d", "", False),
    ("psy-d-expired", "psy-d", "state=expired", False),
    ("psy-d-revoked", "psy-d", "state=revoked", False),
    ("psy-d-wait", "psy-d", "state=wait", False),
    ("psy-d-loading", "psy-d", "state=loading", False),
]


def main():
    subprocess.run([sys.executable, str(ROOT / "tools" / "build_policy.py")], check=True)
    handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT))
    handler.log_message = lambda *a: None
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        n = 0
        with sync_playwright() as p:
            b = p.chromium.launch()
            for name, path, q, full in SHOTS:
                for sz, (w, h, dpr) in SIZES.items():
                    if name == "policy-app-toc" and sz == "d":
                        continue
                    for theme in ("light", "dark"):
                        ctx = b.new_context(viewport={"width": w, "height": h}, device_scale_factor=dpr, color_scheme=theme,
                                            is_mobile=sz == "m", has_touch=sz == "m")
                        pg = ctx.new_page()
                        errs = []
                        pg.on("pageerror", lambda e: errs.append(str(e)))
                        pg.goto(f"http://127.0.0.1:{port}/variants/{path}/index.html" + (f"?{q}" if q else ""))
                        pg.wait_for_timeout(700)
                        pg.screenshot(path=str(OUT / f"{name}-{sz}-{theme}.png"), full_page=full and sz == "d")
                        if errs:
                            print(name, sz, theme, "JS errors:", errs)
                        ctx.close(); n += 1
            b.close()
        srv.shutdown()
    print("ok", n, "png")


if __name__ == "__main__":
    main()
