"""Лимит запросов и общий IP: соседи не мешают друг другу, но спам и перебор по-прежнему отсекаются.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_rate_shared_ip.py
Настоящее приложение (main.make_app) поднимается в этом же процессе. Код выхода 1 при ошибках.
"""
import asyncio
import hashlib
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
TOKEN = "123456:TEST"
os.environ.update({"BOT_TOKEN": TOKEN, "DB_PATH": os.path.join(tempfile.mkdtemp(), "t.db"),
                   "MASTER_KEY": "test-key-" + "x" * 40, "RATE_LIMIT": "on"})
for k in [k for k in os.environ if k.startswith("RL_")] + ["ALLOWED_USERS", "ADMIN_IDS", "TRUSTED_PROXIES", "WEBAPP_URL"]:
    os.environ.pop(k, None)

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import main as M  # noqa: E402
import ratelimit as rl  # noqa: E402
from auth import sign_init_data  # noqa: E402

fails = 0
IP = "5.5.5.5"


def ok(cond, what):
    global fails
    print(("  OK   " if cond else "  FAIL ") + what)
    if not cond:
        fails += 1


def signed(uid, token=TOKEN):
    return sign_init_data({"id": uid, "first_name": "T"}, token)


def fresh(**caps):
    """Пустые счётчики; caps — свои лимиты для теста."""
    for name, (cap, per) in rl.LIMITS.items():
        rl.BUCKETS[name] = rl.Bucket(caps.get(name, cap), per)


async def run():
    class FakeBot:
        async def send_message(self, *a, **kw):
            pass
    M.bot = FakeBot()
    client = TestClient(TestServer(M.make_app()))
    await client.start_server()

    async def get(path, ip=IP, init=None, **kw):
        h = {"X-Forwarded-For": ip}
        if init is not None:
            h["X-Telegram-Init-Data"] = init
        async with client.get(path, headers=h, **kw) as r:
            await r.read()
            return r.status

    async def many(n, *a, **kw):
        return Counter([await get(*a, **kw) for _ in range(n)])

    print("1. 100 человек за одним IP открывают мини-апп одновременно (лимиты по умолчанию)")
    fresh()
    c = Counter()
    for uid in range(1000, 1100):
        init = signed(uid)
        c[await get("/")] += 1
        c[await get("/", params={"tg": init})] += 1
        for p in ("/lists.js", "/e2e.js"):
            c[await get(p)] += 1
        c += await many(5, "/api/state", init=init)
    ok(c == {200: 900}, f"900 запросов, ни одного 429 ({dict(c)})")

    print("2. Спам одного пользователя")
    fresh(api=20)
    spam = await many(40, "/api/state", init=signed(1))
    ok(spam[429] >= 18, f"спамер получает 429 ({dict(spam)})")
    ok(await get("/api/state", init=signed(2)) == 200, "сосед за тем же IP работает")
    ok(await get("/api/state", ip="6.6.6.6", init=signed(1)) == 429, "смена IP спамеру не помогает")

    print("3. Поддельная подпись")
    fresh(api=20)
    fake = await many(40, "/api/state", init=signed(7, "999:OTHER"))
    ok(fake[429] >= 18 and fake[404] <= 22, f"с чужим ключом подписи считаем по IP ({dict(fake)})")
    c = Counter()
    for uid in range(3000, 3040):
        c[await get("/api/state", ip="7.7.7.7", init=signed(uid, "999:OTHER"))] += 1
    ok(c[429] >= 18, f"смена поддельного uid лимит не обходит ({dict(c)})")
    ok(await get("/api/state", init=signed(7)) == 200, "лимит настоящего пользователя 7 не израсходован")
    bad = await many(40, "/api/state", ip="8.8.4.4", init="user=\udcff&hash=\udcff")
    ok(bad[429] >= 18, f"мусорные байты в подписи лимит не обходят ({dict(bad)})")
    ok(not any(k.startswith("u:") and k != "u:7" for k in rl.BUCKETS["api"].d), "чужие uid в счётчиках не появились")

    print("4. Спам без подписи с одного IP")
    fresh()
    c = await many(500, "/api/state")
    ok(c[429] >= 150, f"спам получает 429 ({dict(c)})")
    ok(await get("/api/state", init=signed(3)) == 200, "человек с подписью за тем же IP работает")

    print("5. Общий потолок на IP")
    fresh(ip=50)
    c = Counter()
    for uid in range(5000, 5100):
        c[await get("/api/state", init=signed(uid))] += 1
    ok(45 <= c[200] <= 55 and c[429] >= 45, f"потолок действует и на верные подписи ({dict(c)})")
    ok(await get("/api/state", ip="6.6.6.6", init=signed(5000)) == 200, "другой IP не задет")

    print("6. Ссылка для браузера после чужого перебора")
    fresh()
    M.db.ensure_user(1)
    live, other = "L" * 43, "K" * 43
    old = "E" * 43
    h = M.db.h(1)
    for tok, exp in ((live, time.time() + 9999), (other, time.time() + 9999), (old, time.time() - 5)):
        M.db.conn.execute("INSERT INTO shares(sid,h,token,days,created,expires,fmt,blob,kind) VALUES(?,?,?,?,?,?,2,?,'link')",
                          (hashlib.sha256(tok.encode()).hexdigest(), h, M.db._enc(tok, "share:" + h), 7,
                           int(time.time()), int(exp), '{"v":2,"n":"x","c":"x"}'))
    M.db.conn.commit()
    c = Counter()
    for i in range(60):
        c[await get(f"/s/{i:043d}")] += 1
    ok(c[404] <= 31 and c[429] >= 29, f"перебор упирается в бан ({dict(c)})")
    ok(await get(f"/s/{live}") == 200 and await get(f"/api/s/{live}") == 200, "настоящая ссылка с того же IP открывается")
    ok(await get(f"/s/{old}") == 429, "просроченная для забаненного неотличима от несуществующей (429)")
    c = await many(60, f"/s/{live}")
    ok(c[429] >= 25, f"спам одной живой ссылкой получает 429 ({dict(c)})")
    ok(await get(f"/s/{other}") == 200, "другая живая ссылка с того же IP открывается")

    print("7. Проверок ссылок с одного IP — ограниченное число")
    fresh(check=50)
    seen = []
    orig = rl._link_live
    rl.setup(rl._signed_uid, lambda t: seen.append(t) or orig(t))
    for i in range(200):
        await get(f"/api/s/{i:043d}")
    ok(50 <= len(seen) <= 60, f"из 200 попыток по базе проверено {len(seen)}")
    rl.setup(rl._signed_uid, orig)

    print("8. Память")
    keep = rl.MAX_KEYS
    rl.MAX_KEYS = 1000
    b = rl.Bucket(1, 3600)
    for i in range(20_000):
        b.hit(f"k{i}", now=i / 1000)
        if i == 19_990:
            b.hit("banned", now=i / 1000)
    ok(len(b.d) <= 1001, f"ключей не больше предела ({len(b.d)})")
    ok(b.wait("banned", now=20) > 0, "свежий бан чистка не снимает")
    rl.MAX_KEYS = keep
    await client.close()


if __name__ == "__main__":
    asyncio.run(run())
    print("ИТОГ:", "всё ок" if not fails else f"ошибок: {fails}")
    sys.exit(1 if fails else 0)
