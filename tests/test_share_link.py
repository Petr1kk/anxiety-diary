"""Ссылка для браузера (только чтение, E2E) и лимит запросов по IP.

Часть A — модуль ratelimit: ведро, адрес клиента (X-Forwarded-For только от Caddy), выбор корзины.
Часть B — API: создать ссылку, открыть, список, уведомление не чаще раза в N минут, отозвать → 410,
           истечение → 410, неверный токен → 404, заголовки, чужой пользователь, без E2E → 409.
Часть C — сервер с маленькими лимитами: 429, перебор ссылок, разные IP за Caddy.

Запуск: PYTHONIOENCODING=utf-8 python tests/test_share_link.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from test_e2e import ADMIN, MK, call, fails, ok  # noqa: E402
from ui_check import TOKEN, free_port  # noqa: E402

OWNER, OTHER = ADMIN, 7002
BLOB = json.dumps({"v": 2, "n": "bm9uY2U", "c": "Y2lwaGVy"})


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, dict(r.headers), r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode(errors="replace")


def start(db_path, port, extra=None):
    env = {**os.environ, "BOT_TOKEN": TOKEN, "DB_PATH": db_path, "PORT": str(port), "MASTER_KEY": MK,
           "WEBAPP_URL": f"http://127.0.0.1:{port}", "ADMIN_IDS": f"{OWNER},{OTHER}", "NO_PROXY": "*",
           "no_proxy": "*", **(extra or {})}
    code = ("import sys;sys.path.insert(0,'app');import main;main.BOT_USERNAME='testbot';from aiohttp import web;"
            f"web.run_app(main.make_app(),host='127.0.0.1',port={port},print=None)")
    srv = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.2)
    return srv


def part_a():
    import ratelimit as rl
    print("A. Модуль ratelimit")
    b = rl.Bucket(3, 60)
    ok([b.hit("ip", 0) for _ in range(3)] == [0, 0, 0], "3 запроса из 3 проходят")
    ok(b.hit("ip", 0) > 0, "4-й — отказ с временем ожидания")
    ok(b.hit("other", 0) == 0, "другой адрес не страдает")
    ok(b.hit("ip", 25) == 0, "через 20+ секунд жетон вернулся")

    class R:
        def __init__(self, remote, xff=None):
            self.remote, self.headers = remote, ({"X-Forwarded-For": xff} if xff else {})
    ok(rl.client_ip(R("172.18.0.3", "6.6.6.6, 1.2.3.4")) == "1.2.3.4", "от Caddy берём последний адрес из XFF")
    ok(rl.client_ip(R("8.8.8.8", "1.2.3.4")) == "8.8.8.8", "чужой XFF не от Caddy игнорируется")
    ok(rl.client_ip(R("172.18.0.3", "мусор")) == "172.18.0.3", "мусор в XFF не ломает")
    ok(rl.client_ip(R("2001:db8:1:2:3:4:5:6")) == "2001:db8:1:2::/64", "IPv6 считается сетью /64")
    ok(rl.bucket_of("/s/abc") == "share" and rl.bucket_of("/api/s/abc") == "share", "/s/ и /api/s/ — корзина share")
    ok(rl.bucket_of("/p/x") == "psy" and rl.bucket_of("/api/psy/x") == "psy", "/p/ и /api/psy/ — корзина psy")
    ok(rl.bucket_of("/api/transcribe") == "heavy" and rl.bucket_of("/api/state") == "api", "тяжёлое и обычное API")
    ok(rl.bucket_of("/health") is None, "/health без лимита")


def part_b():
    from auth import sign_init_data
    from db import DB
    print("B. API ссылки для браузера")
    db_path = str(Path(tempfile.mkdtemp()) / "b.db")
    port = free_port()
    srv = start(db_path, port, {"RATE_LIMIT": "off", "SHARE_NOTIFY_MIN": "30"})
    base = f"http://127.0.0.1:{port}"
    io = sign_init_data({"id": OWNER, "first_name": "O", "language_code": "ru"}, TOKEN)
    ix = sign_init_data({"id": OTHER, "first_name": "X", "language_code": "ru"}, TOKEN)
    try:
        call(base, io, "GET", "/api/state")
        call(base, ix, "GET", "/api/state")
        st, js = call(base, ix, "POST", "/api/shares", {"link": True, "days": 30, "expires_days": 7})
        ok(st == 409, "без шифрования на устройстве ссылку не создать (409)")
        db = DB(db_path, MK)
        db.conn.execute("UPDATE users SET e2e=1 WHERE h=?", (db.h(OWNER),))
        db.conn.commit()
        st, _ = call(base, io, "POST", "/api/shares", {"link": True, "days": 30, "expires_days": 90,
                                                       "blob": BLOB, "key_enc": BLOB})
        ok(st == 400, "срок только 1, 7 или 30 дней")
        t0 = time.time()
        st, js = call(base, io, "POST", "/api/shares", {"link": True, "days": 30, "expires_days": 7,
                                                        "blob": BLOB, "key_enc": BLOB})
        ok(st == 200 and js.get("kind") == "link" and "/s/" in js.get("url", ""), "ссылка создана")
        sid, url = js["id"], js["url"]
        tok = url.split("/s/")[1]
        ok(len(tok) >= 43, "токен длинный (256 бит)")
        ok(abs(js["expires"] - (t0 + 7 * 86400)) < 60, "истекает через 7 дней")

        st, js = call(base, io, "GET", "/api/state")
        row = [x for x in js["shares"] if x["id"] == sid]
        ok(row and row[0]["kind"] == "link" and row[0]["url"] == url, "в списке есть, с адресом для копирования")
        ok(row and row[0]["created"] and row[0]["expires"] and row[0]["views"] == 0, "создана, истекает, не открывали")
        st, js = call(base, ix, "GET", "/api/state")
        ok(not js.get("shares"), "чужой пользователь ссылку не видит")
        st, _ = call(base, ix, "DELETE", f"/api/shares/{sid}")
        st, h, body = get(f"{base}/api/s/{tok}")
        ok(st == 200, "чужой не может отозвать чужую ссылку")

        st, h, body = get(f"{base}/s/{tok}")
        ok(st == 200 and "share" in body.lower(), "страница открывается в браузере без Telegram")
        csp = h.get("Content-Security-Policy", "")
        ok("frame-ancestors 'none'" in csp and "default-src 'none'" in csp, "есть CSP")
        ok(h.get("Cache-Control") == "no-store" and "noindex" in h.get("X-Robots-Tag", "")
           and h.get("Referrer-Policy") == "no-referrer" and h.get("X-Frame-Options") == "DENY",
           "no-store, noindex, no-referrer, DENY")
        st, h, body = get(f"{base}/api/s/{tok}")
        j = json.loads(body)
        ok(st == 200 and j.get("blob") == BLOB and j.get("id") == sid, "API отдаёт зашифрованный снимок")
        ok("telegram" not in body.lower(), "в ответе нет ничего про Telegram")
        r = db.conn.execute("SELECT views, notified FROM shares WHERE substr(sid,1,16)=?", (sid,)).fetchone()
        ok(r["views"] == 2 and r["notified"], "просмотр засчитан, уведомление отмечено")
        first = r["notified"]
        get(f"{base}/api/s/{tok}")
        r = db.conn.execute("SELECT notified FROM shares WHERE substr(sid,1,16)=?", (sid,)).fetchone()
        ok(r["notified"] == first, "повторное уведомление не раньше чем через 30 минут")
        db.conn.execute("UPDATE shares SET notified=notified-1900 WHERE substr(sid,1,16)=?", (sid,))
        db.conn.commit()
        get(f"{base}/api/s/{tok}")
        r = db.conn.execute("SELECT notified FROM shares WHERE substr(sid,1,16)=?", (sid,)).fetchone()
        ok(r["notified"] > first - 1900, "через 30+ минут — снова уведомление")
        st, js = call(base, io, "GET", "/api/state")
        row = [x for x in js["shares"] if x["id"] == sid][0]
        ok(row["views"] >= 3 and row["last_view"], "в списке видно, что открывали")

        st, _ = call(base, io, "PUT", f"/api/shares/{sid}", {"blob": BLOB})
        ok(st == 200, "владелец обновляет снимок")

        st, h, body = get(f"{base}/s/{'A' * 43}")
        ok(st == 404, "неверный токен — 404")
        st, h, body = get(f"{base}/api/s/bad%20token!")
        ok(st == 404, "мусор вместо токена — 404")
        st, h, body = get(f"{base}/s/{'A' * 200}")
        ok(st == 404, "слишком длинный токен — 404")

        st, _ = call(base, io, "DELETE", f"/api/shares/{sid}")
        ok(st == 200, "отозвана одной кнопкой")
        st, h, body = get(f"{base}/s/{tok}")
        ok(st == 410 and "закрыл доступ" in body, "отозванная: страница 410 с понятным текстом")
        st, h, body = get(f"{base}/api/s/{tok}")
        ok(st == 410 and json.loads(body).get("error") == "revoked", "отозванная: API 410 revoked")
        r = db.conn.execute("SELECT blob, key_enc FROM shares WHERE substr(sid,1,16)=?", (sid,)).fetchone()
        ok(r and r["blob"] is None and r["key_enc"] is None, "снимок отозванной стёрт, строка осталась")
        st, _ = call(base, io, "PUT", f"/api/shares/{sid}", {"blob": BLOB})
        ok(st == 404, "отозванную нельзя «оживить» новым снимком")
        st, js = call(base, io, "GET", "/api/state")
        ok(all(x["id"] != sid for x in js["shares"]), "отозванной нет в списке")

        st, js = call(base, io, "POST", "/api/shares", {"link": True, "days": 0, "expires_days": 1,
                                                        "blob": BLOB, "key_enc": BLOB})
        sid2, tok2 = js["id"], js["url"].split("/s/")[1]
        db.conn.execute("UPDATE shares SET expires=? WHERE substr(sid,1,16)=?", (int(time.time()) - 5, sid2))
        db.conn.commit()
        st, h, body = get(f"{base}/s/{tok2}")
        ok(st == 410 and "истёк" in body, "просроченная: страница 410 «срок истёк»")
        st, h, body = get(f"{base}/api/s/{tok2}")
        ok(st == 410 and json.loads(body).get("error") == "expired", "просроченная: API 410 expired")
        ok(db.purge_links() >= 1, "ежедневная чистка стирает снимок просроченной")
        st, h, body = get(f"{base}/api/s/{tok2}")
        ok(st == 410, "после чистки по-прежнему 410")
    finally:
        srv.kill()


def part_c():
    print("C. Лимиты (маленькие, для теста)")
    db_path = str(Path(tempfile.mkdtemp()) / "c.db")
    port = free_port()
    srv = start(db_path, port, {"RATE_LIMIT": "on", "RL_SHARE_PER_MIN": "5", "RL_MISS_PER_HOUR": "3",
                                "RL_API_PER_MIN": "8", "RL_PAGE_PER_MIN": "50"})
    base = f"http://127.0.0.1:{port}"
    try:
        codes = [get(f"{base}/s/{'B' * 43}", {"X-Forwarded-For": "1.1.1.1"})[0] for _ in range(4)]
        ok(codes[:3] == [404, 404, 404] and codes[3] == 429, f"после 3 промахов — 429 (перебор), было {codes}")
        st, h, body = get(f"{base}/s/{'B' * 43}", {"X-Forwarded-For": "1.1.1.1"})
        ok(st == 429 and h.get("Retry-After") and "Слишком много запросов" in body, "429 с Retry-After и понятной страницей")
        st, h, body = get(f"{base}/api/s/{'B' * 43}", {"X-Forwarded-For": "1.1.1.1"})
        ok(st == 429 and json.loads(body).get("error") == "rate", "API отвечает 429 JSON")
        st, h, body = get(f"{base}/s/{'B' * 43}", {"X-Forwarded-For": "2.2.2.2"})
        ok(st == 404, "другой IP за Caddy не задет")
        codes = [get(f"{base}/api/state", {"X-Forwarded-For": "3.3.3.3"})[0] for _ in range(10)]
        ok(429 in codes and codes[0] != 429, f"API мини-аппа: лимит по IP ({codes})")
        st, *_ = get(f"{base}/health")
        ok(st == 200, "/health без лимита")
    finally:
        srv.kill()


def main() -> int:
    part_a()
    part_b()
    part_c()
    print("ИТОГ:", "OK" if not fails else f"ОШИБКИ ({len(fails)}): " + "; ".join(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
