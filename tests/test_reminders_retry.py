"""Вечерние напоминания не теряются и не задваиваются при ошибках Telegram.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_reminders_retry.py
Бот настоящий (aiogram), а вместо Telegram — заглушка на localhost: так проверяются и настоящие
классы ошибок aiogram. Сообщение считается дошедшим, если заглушка его приняла. Код выхода 1 при ошибках.
"""
import asyncio
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
tmp = tempfile.mkdtemp()
os.environ.update({"BOT_TOKEN": "123456:TEST", "DB_PATH": os.path.join(tmp, "t.db"),
                   "MASTER_KEY": "test-key-" + "x" * 40, "REMIND_HOUR": "21"})
for k in ("ADMIN_IDS", "ALLOWED_USERS", "E2E_USERS", "WEBAPP_URL"):
    os.environ.pop(k, None)

import aiogram  # noqa: E402
from aiogram import Bot  # noqa: E402
from aiogram.client.session.aiohttp import AiohttpSession  # noqa: E402
from aiogram.client.telegram import TelegramAPIServer  # noqa: E402
from aiohttp import web  # noqa: E402

import main as M  # noqa: E402

fails = 0
DAY = "2026-12-22"
clock = {"t": datetime(2026, 12, 22, 21, 0, tzinfo=M.TZ)}


def ok(cond, what):
    global fails
    print(("  OK   " if cond else "  FAIL ") + what)
    if not cond:
        fails += 1


class FakeDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return clock["t"]


class Telegram:
    """plan[uid] — очередь ответов: ok, 429:<сек>, 500, html502, 403, 400, drop, hang, odd. Пусто — ok."""

    def __init__(self):
        self.plan, self.calls, self.got, self.times = {}, [], [], []
        self.down = False
        self.hook = None

    async def handle(self, request):
        if self.down:
            return web.Response(status=502, text="<html>Bad Gateway</html>")
        if request.path.endswith("/getMe"):
            return web.json_response({"ok": True, "result": {"id": 1, "is_bot": True, "first_name": "b"}})
        uid = int((await request.post())["chat_id"])
        self.calls.append(uid)
        self.times.append(time.monotonic())
        act = self.plan[uid].pop(0) if self.plan.get(uid) else "ok"

        def err(code, text, **p):
            return web.json_response({"ok": False, "error_code": code, "description": text, "parameters": p}, status=code)
        if act.startswith("429"):
            return err(429, "Too Many Requests", retry_after=int(act[4:]))
        if act == "500":
            return err(500, "Internal Server Error")
        if act == "html502":
            return web.Response(status=502, text="<html>Bad Gateway</html>")
        if act == "403":
            return err(403, "Forbidden: bot was blocked by the user")
        if act == "400":
            return err(400, "Bad Request: chat not found")
        self.got.append(uid)  # дальше сообщение уже принято
        if self.hook:
            self.hook(uid)
        if act == "drop":
            request.transport.close()
        if act == "odd":  # успех, но ответ в незнакомом виде
            return web.json_response({"ok": True, "result": {"unexpected": 1}})
        if act == "hang":
            await asyncio.sleep(30)
        return web.json_response({"ok": True, "result": {"message_id": 1, "date": 1, "text": "x",
                                                         "chat": {"id": uid, "type": "private"}}})


async def scenario(name, uids, plan=None):
    """Чистые отметки, без записей прошлых проверок, новая заглушка; напоминания включены только у uids."""
    print(name)
    M.db.conn.execute("UPDATE users SET reminders=0, last_remind=NULL")
    M.db.conn.execute("DELETE FROM entries")
    M.db.set_meta("remind_day", "")
    clock["t"] = datetime(2026, 12, 22, 21, 0, tzinfo=M.TZ)
    for uid in uids:
        M.db.set_reminders(uid, True)
    tg.__init__()
    tg.plan = {k: list(v) for k, v in (plan or {}).items()}


def closed():
    return M.db.get_meta("remind_day") == DAY


async def run():
    app = web.Application()
    app.router.add_route("*", "/{x:.*}", tg.handle)
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    def make_bot(p):
        return Bot("123456:TEST", session=AiohttpSession(api=TelegramAPIServer.from_base(f"http://127.0.0.1:{p}")))
    good, dead = make_bot(port), make_bot(1)
    M.bot, M.ADMINS, M.datetime = good, set(), FakeDT
    go = M.check_reminders

    await scenario("1. Успех", [1, 2, 3])
    await go()
    await go()
    ok(sorted(tg.got) == [1, 2, 3], "все получили ровно по одному")
    ok(closed() and M.db.get_user(1)["last_remind"] == DAY, "день закрыт, отметка у человека стоит")

    await scenario("2. 429: подождать и повторить", [1, 2], {1: ["429:1"]})
    await go()
    first = tg.calls.index(1)
    gap = tg.times[tg.calls.index(1, first + 1)] - tg.times[first]
    ok(sorted(tg.got) == [1, 2] and closed(), "после ожидания дошло всем, по одному")
    ok(gap >= 1, f"ждали не меньше, чем просил Telegram ({gap:.2f} с)")

    await scenario("3. 429 с долгим ожиданием", [1, 2, 3], {1: ["429:600"]})
    t = time.monotonic()
    await go()
    ok(time.monotonic() - t < 5 and not closed(), "не ждём 10 минут, день не закрыт")
    await go()
    ok(sorted(tg.got) == [1, 2, 3] and closed(), "следующий проход дослал остальным без повторов")

    await scenario("4. 429 без конца", [1], {1: ["429:1"] * 50})
    await go()
    ok(len(tg.calls) == M.REMIND_TRIES and not closed(), f"не больше {M.REMIND_TRIES} попыток за проход")

    await scenario("5. Временные ошибки: 5xx и 429 без времени ожидания", [1, 2, 3, 4], {1: ["500"], 2: ["html502"], 4: ["429:0"]})
    await go()
    ok(tg.got == [3] and not closed(), "остальным дошло, день не закрыт")
    await go()
    ok(sorted(tg.got) == [1, 2, 3, 4] and closed(), "следующий проход дослал, без повторов")

    await scenario("6. Нет сети", [1, 2])
    M.bot = dead
    await go()
    ok(not closed() and M.db.get_user(1)["last_remind"] is None, "никто не отмечен, день не закрыт")
    ok(await M.send_reminder(1, DAY) == ("retry", 0) and M.db.get_user(1)["last_remind"] is None,
       "отказ в соединении при самой отправке — тоже повтор")
    M.bot = good
    await go()
    ok(sorted(tg.got) == [1, 2] and closed(), "сеть вернулась — дошло всем")

    await scenario("7. Telegram лежит весь час", [1, 2])
    tg.down = True
    await go()
    clock["t"] = datetime(2026, 12, 22, 22, 1, tzinfo=M.TZ)
    tg.down = False
    await go()
    ok(not tg.calls, "в 22:01 уже не пишем")

    await scenario("8. Бот заблокирован / чат не найден", [1, 2, 3], {1: ["403"] * 9, 2: ["400"] * 9})
    await go()
    await go()
    ok(sorted(tg.calls) == [1, 2, 3] and tg.got == [3] and closed(), "по одной попытке, день закрыт")

    await scenario("9. Ответ потерялся: обрыв и таймаут", [1, 2, 3], {1: ["drop"], 2: ["hang"]})
    M.REMIND_TIMEOUT = 1
    await go()
    ok(M.db.get_user(1)["last_remind"] == DAY + "?" and M.db.get_user(2)["last_remind"] == DAY + "?",
       "исход неизвестен — отметка «дата?»")
    await go()
    ok(sorted(tg.got) == [1, 2, 3] and closed(), "второй раз не прислали")

    await scenario("10. Все отправки без ответа", range(1, 9), {u: ["hang"] for u in range(1, 9)})
    M.REMIND_TIMEOUT = 0.3
    await go()
    ok(len(tg.calls) == M.REMIND_UNKNOWN_MAX and not closed(), "проход прерван, остальные не помечены")
    M.REMIND_TIMEOUT = 20

    await scenario("11. Перезапуск посреди прохода", range(1, 7))
    stop = asyncio.Event()
    tg.hook = lambda uid: len(tg.got) == 3 and stop.set()
    task = asyncio.create_task(go())
    await stop.wait()
    task.cancel()  # третье сообщение принято Telegram, но ответ бот обработать не успел
    try:
        await task
    except asyncio.CancelledError:
        pass
    ok(task.cancelled() and len(tg.got) == 3 and not closed(), "процесс остановлен на третьем человеке")
    from db import DB
    M.db, old = DB(os.environ["DB_PATH"], os.environ["MASTER_KEY"]), M.db
    old.conn.close()
    tg.hook = None
    await go()
    ok(sorted(tg.got) == [1, 2, 3, 4, 5, 6] and closed(), "после перезапуска дошло остальным, никому дважды")

    await scenario("12. Проверка перед самой отправкой", [1, 2, 3])

    def others(uid):  # пока шло первое сообщение, один выключил напоминания, другой сделал запись
        a, b = [u for u in (1, 2, 3) if u != uid]
        if len(tg.got) == 1:
            M.db.set_reminders(a, False)
            M.db.put_entry(b, "e1", {"id": "e1", "ts": int(clock["t"].timestamp() * 1000), "sit": "x"})
    tg.hook = others
    await go()
    ok(len(tg.got) == 1 and closed(), "выключившему и уже записавшему не пишем")

    await scenario("13. Час кончился посреди прохода", [1, 2, 3])
    tg.hook = lambda uid: clock.update(t=datetime(2026, 12, 22, 22, 0, tzinfo=M.TZ))
    await go()
    ok(len(tg.got) == 1, "после 22:00 отправка прекращается")

    await scenario("14. Telegram ответил «ok», но aiogram не разобрал ответ", [1, 2], {1: ["odd"]})
    await go()
    await go()
    ok(sorted(tg.got) == [1, 2] and closed(), "считаем отправленным, дубля нет")

    people = list(range(100, 140))
    for u in people:
        M.db.ensure_user(u)
    await scenario("15. Скорость", people)
    await go()
    rate = (len(tg.times) - 1) / (tg.times[-1] - tg.times[0])
    ok(len(tg.got) == 40 and rate <= 20.5, f"не больше ~20 в секунду (вышло {rate:.1f})")

    await good.session.close()
    await dead.session.close()
    await runner.cleanup()


tg = Telegram()
if __name__ == "__main__":
    print("aiogram", aiogram.__version__)
    for u in range(1, 9):
        M.db.ensure_user(u)
    asyncio.run(run())
    print("ИТОГ:", "всё ок" if not fails else f"ошибок: {fails}")
    sys.exit(1 if fails else 0)
