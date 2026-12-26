"""Уведомление «Ссылку открыли»: время с подписанным поясом, грубое устройство, без следов User-Agent.

Запуск: PYTHONIOENCODING=utf-8 python tests/test_link_notice.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from test_e2e import ADMIN, MK, call, fails, ok  # noqa: E402
from test_share_link import BLOB, get  # noqa: E402
from ui_check import TOKEN, free_port  # noqa: E402

W, M = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
A, I = "Mozilla/5.0 (Linux; Android 14; Pixel 8)", "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)"
K, G = " AppleWebKit/537.36 (KHTML, like Gecko)", " AppleWebKit/605.1.15 (KHTML, like Gecko)"
UAS = {
    W + K + " Chrome/131.0.0.0 Safari/537.36": "Chrome на Windows",
    W + K + " Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0": "Edge на Windows",
    W + K + " Chrome/130.0.0.0 Safari/537.36 OPR/115.0.0.0": "Opera на Windows",
    W + K + " Chrome/130.0.0.0 YaBrowser/24.12 Safari/537.36": "Yandex Browser на Windows",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0": "Firefox на Windows",
    M + G + " Version/18.1 Safari/605.1.15": "Safari на Mac",
    A + K + " Chrome/131.0.0.0 Mobile Safari/537.36": "Chrome на Android",
    A + K + " SamsungBrowser/27.0 Chrome/125.0.0.0 Mobile Safari/537.36": "Samsung Internet на Android",
    I + G + " Version/18.1 Mobile/15E148 Safari/604.1": "Safari на iPhone",
    I + G + " CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1": "Chrome на iPhone",
    I + G + " Mobile/15E148": "браузер на iPhone",
    "Mozilla/5.0 (X11; CrOS x86_64 14541.0.0)" + K + " Chrome/131.0.0.0 Safari/537.36": "Chrome на ChromeOS",
    "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0": "Firefox на Linux",
    "": "неизвестное устройство", "curl/8.9": "неизвестное устройство",
    "<b>Срочно</b> позвони http://evil.example": "неизвестное устройство",
    "x" * 5000 + " Windows Chrome/1": "неизвестное устройство",
}


def texts():
    import main
    import uk_bot
    print("A. Текст уведомления")
    for ua, want in UAS.items():
        got = main.ua_device(ua)
        ok(got == want, f"{want}" + ("" if got == want else f" (вышло «{got}»: {ua[:80]})"))
    now = datetime(2026, 12, 26, 12, 5, tzinfo=timezone.utc)
    evil = '<a href="http://evil.example">Windows</a> Chrome/1 ЗВОНИ'
    t = main.link_opened_text(evil, now)
    ok("evil" not in t and "ЗВОНИ" not in t and "<" not in t and "Chrome на Windows" in t, "чужой текст из заголовка не попадает")
    ok("в 14:05 по киевскому времени" in t, "время киевское и подписано")
    ok("Если это был ты, всё в порядке" in t and "Ещё → Доступ для специалиста" in t, "спокойная фраза и как закрыть доступ")
    old = main.TZ
    try:
        for name, want in (("Asia/Kolkata", "в 17:35 (UTC+05:30)"), ("America/New_York", "в 07:05 (UTC-05:00)")):
            main.TZ = ZoneInfo(name)
            ok(want in main.link_opened_text("", now), f"другой пояс сервера: {want}")
    finally:
        main.TZ = old
    for ua in ("", next(iter(UAS)), I):
        u = uk_bot.tr(main.link_opened_text(ua, now))
        ok(not re.search(r"[ыэъёЫЭЪЁ]|Ссылку|Устройство|неизвест|времени", u), "по-украински: " + u.split("\n")[1])
    ok("о 14:05 за київським часом" in u, "по-украински: время")


def server():
    from auth import sign_init_data
    from db import DB
    print("B. Открытие ссылки на сервере")
    tmp = Path(tempfile.mkdtemp())
    db_path, sent, logf = str(tmp / "n.db"), tmp / "sent.txt", tmp / "log.txt"
    port = free_port()
    env = {**os.environ, "BOT_TOKEN": TOKEN, "DB_PATH": db_path, "PORT": str(port), "MASTER_KEY": MK, "RATE_LIMIT": "off",
           "WEBAPP_URL": f"http://127.0.0.1:{port}", "ADMIN_IDS": str(ADMIN), "NO_PROXY": "*", "no_proxy": "*",
           "SHARE_NOTIFY_MIN": "30", "SENT": str(sent), "PYTHONIOENCODING": "utf-8"}
    code = ("import sys,os,json;sys.path.insert(0,'app');import main;main.BOT_USERNAME='testbot';from aiohttp import web\n"
            "class B:\n"
            "    async def send_message(self, uid, text, **k):\n"
            "        open(os.environ['SENT'],'a',encoding='utf-8').write(json.dumps([uid,text])+'\\n')\n"
            "main.bot=B()\n"
            f"web.run_app(main.make_app(),host='127.0.0.1',port={port},print=None)")
    with open(logf, "wb") as lf:
        srv = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env, stdout=lf, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        import time
        for _ in range(60):
            try:
                if get(base + "/s/x")[0]:
                    break
            except OSError:
                time.sleep(0.2)
        io = sign_init_data({"id": ADMIN, "first_name": "O", "language_code": "ru"}, TOKEN)
        call(base, io, "GET", "/api/state")
        db = DB(db_path, MK)
        db.conn.execute("UPDATE users SET e2e=1 WHERE h=?", (db.h(ADMIN),))
        db.conn.commit()
        st, js = call(base, io, "POST", "/api/shares", {"link": True, "days": 30, "expires_days": 7, "blob": BLOB, "key_enc": BLOB})
        ok(st == 200, "ссылка создана")
        ua = W + K + " Chrome/131.0.0.0 Safari/537.36 Zz9PluralMarker"
        api = f"{base}/api/s/" + js["url"].split("/s/")[1]
        for _ in range(2):
            st, _h, _b = get(api, {"User-Agent": ua, "X-Forwarded-For": "203.0.113.77"})
            ok(st == 200, "снимок отдан")
        got = [json.loads(x) for x in sent.read_text(encoding="utf-8").splitlines()]
        ok(len(got) == 1 and got[0][0] == ADMIN, f"два открытия подряд — одно уведомление владельцу ({len(got)})")
        t = got[0][1]
        ok("Устройство: Chrome на Windows." in t and re.search(r"в \d\d:\d\d по киевскому времени", t), "в нём время и устройство")
        db.conn.execute("PRAGMA wal_checkpoint(FULL)")
        raw = b"".join(p.read_bytes() for p in tmp.rglob("*") if p.is_file() and p != sent)
        for bad in ("Zz9PluralMarker", "203.0.113.77", "Chrome"):
            ok(bad.encode() not in raw, f"в базе и журнале нет «{bad}»")
        ok(not any("Chrome" in str(v) for r in db.conn.execute("SELECT * FROM shares") for v in tuple(r)), "в таблице ссылок устройства нет")
        db.conn.close()
    finally:
        srv.terminate()
        srv.wait()


def main_():
    os.environ.setdefault("BOT_TOKEN", TOKEN)
    os.environ.setdefault("MASTER_KEY", MK)
    os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "unit.db")
    texts()
    server()
    print("\nИТОГ:", "OK" if not fails else f"{len(fails)} ошибок: " + "; ".join(fails))
    return 1 if fails else 0


def test_link_notice():
    r = subprocess.run([sys.executable, __file__], env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]


if __name__ == "__main__":
    sys.exit(main_())
