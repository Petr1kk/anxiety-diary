"""Напоминания об открытой записи и о входящих, статистика админам: не теряются и не задваиваются при сбоях Telegram.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_notify_retry.py [зерно]
Заглушка Telegram — из test_reminders_retry.py. Каждая проверка начинается с пустой базы, порядок проверок
каждый раз случайный (зерно печатается, его можно передать, чтобы повторить порядок). Код выхода 1 при ошибках.
"""
import asyncio
import os
import random
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_reminders_retry as base  # noqa: E402  (готовит окружение и временную базу)
from db import DB, NOTIFY_TRIES  # noqa: E402

M, clock = base.M, base.clock
HOUR = 3600_000
KINDS = ("запись", "входящие", "статистика")
TEXT = {"запись": "всё ещё «в процессе»", "входящие": "ждут под замком", "статистика": "Статистика · Вчера"}
fails = 0
current = ""


def ok(cond, what):
    global fails
    print(("  OK   " if cond else "  FAIL ") + what)
    if not cond:
        fails += 1
        print("       ^ в проверке:", current)


class Telegram(base.Telegram):
    """Ещё помнит тексты и умеет вызвать before(uid), пока запрос «в пути»."""

    def __init__(self):
        super().__init__()
        self.texts, self.before = [], None

    async def handle(self, request):
        if not self.down and not request.path.endswith("/getMe"):
            post = await request.post()
            self.texts.append(post["text"])
            if self.before:
                self.before(int(post["chat_id"]))
        return await super().handle(request)


tg = Telegram()
bots = {}


def at(day, hour, minute=0):
    clock["t"] = datetime(2026, 12, day, hour, minute, tzinfo=M.TZ)


def reset():
    for t in ("users", "entries", "inbox", "activity"):
        M.db.conn.execute(f"DELETE FROM {t}")
    M.db.conn.execute("DELETE FROM meta WHERE key<>'key_check'")
    M.db.conn.commit()
    tg.__init__()
    M.bot, M.ADMINS, M.quiet_until, M.REMIND_TIMEOUT = bots["good"], set(), 0.0, 20
    at(22, 13)


def add_entry(uid, eid="e1", is_open=True, sit="ссора"):
    M.db.put_entry(uid, eid, {"ts": M.now_ms() - 9 * HOUR, "open": is_open, "sit": sit})


def add_inbox(uid, hours=9):
    iid = M.db.inbox_put_plain(uid, {"k": "text", "v": "x"})
    M.db.conn.execute("UPDATE inbox SET ts=? WHERE id=?", (M.now_ms() - hours * HOUR, iid))
    M.db.conn.commit()
    return iid


def setup(kind, uids, plan=None):
    for uid in uids:
        M.db.ensure_user(uid)
        if kind == "запись":
            add_entry(uid)
        if kind == "входящие":
            add_inbox(uid)
    if kind == "статистика":
        M.ADMINS = set(uids)
    tg.plan = {k: list(v) for k, v in (plan or {}).items()}


def mark(kind, uid):
    if kind == "статистика":
        return M.stats_marks("2026-12-22")[M.db.h(uid)]
    table = "entries" if kind == "запись" else "inbox"
    return M.db.conn.execute(f"SELECT nudged FROM {table} WHERE h=?", (M.db.h(uid),)).fetchone()[0]


async def go(times=1):
    for _ in range(times):
        await M.check_reminders()


# ------------------------------------------------ общее для всех трёх уведомлений

async def success(kind):
    setup(kind, [1, 2, 3])
    await go(3)
    ok(sorted(tg.got) == [1, 2, 3], "каждому ровно по одному")
    ok(all(TEXT[kind] in t for t in tg.texts), "текст тот самый")


async def temporary(kind):
    setup(kind, [1, 2, 3, 4], {1: ["500"], 2: ["html502"]})
    await go()
    ok(sorted(tg.got) == [3, 4] and mark(kind, 1) == mark(kind, 2) == -1, "сбой у двоих, остальным дошло")
    await go(2)
    ok(sorted(tg.got) == [1, 2, 3, 4], "следующий проход дослал только им")


async def flood(kind):
    setup(kind, [1, 2, 3], {1: ["429:600"]})
    t = time.monotonic()
    await go()
    ok(time.monotonic() - t < 5, "цикл не ждёт 10 минут")
    ok(590 < M.quiet_until - time.monotonic() <= 600 and mark(kind, 1) == -1, "запомнили, сколько просил Telegram")
    n = len(tg.calls)
    await go(3)
    ok(len(tg.calls) == n, "до срока никому не пишем")
    M.quiet_until -= 601
    await go(2)
    ok(sorted(tg.got) == [1, 2, 3], "срок прошёл — дошло всем по одному")


async def no_connection(kind):
    setup(kind, [1])
    real = M.telegram_ready

    async def ready():  # сеть пропала уже после проверки связи
        return True
    M.bot, M.telegram_ready = bots["dead"], ready
    try:
        await go()
    finally:
        M.bot, M.telegram_ready = bots["good"], real
    ok(mark(kind, 1) == -1, "соединения не было — отметка снята")
    await go(2)
    ok(tg.got == [1], "сеть вернулась — дошло один раз")


async def long_outage(kind):
    setup(kind, [1, 2])
    tg.down = True
    await go(NOTIFY_TRIES + 5)
    ok(mark(kind, 1) == 0 and mark(kind, 2) == 0, "Telegram лежит — попытки не тратятся")
    tg.down = False
    await go(2)
    ok(sorted(tg.got) == [1, 2], "поднялся — дошло всем по одному")


async def lost_answer(kind):
    setup(kind, [1, 2, 3], {1: ["drop"], 2: ["hang"]})
    M.REMIND_TIMEOUT = 1
    await go(3)
    ok(sorted(tg.calls) == [1, 2, 3], "обрыв и таймаут: второй раз не шлём")


async def all_hang(kind):
    uids = range(1, 6)
    setup(kind, uids, {u: ["hang"] for u in uids})
    M.REMIND_TIMEOUT = 0.5
    await go()
    ok(len(tg.calls) == M.REMIND_UNKNOWN_MAX, "после нескольких таймаутов проход прерван")
    ok(sum(mark(kind, u) == 0 for u in uids) == 5 - M.REMIND_UNKNOWN_MAX, "остальные остались на потом")


async def refused(kind):
    setup(kind, [1, 2, 3], {1: ["403"] * 9, 2: ["400"] * 9})
    await go(3)
    ok(sorted(tg.calls) == [1, 2, 3] and tg.got == [3], "заблокировал / чат не найден: одна попытка")


async def odd_answer(kind):
    setup(kind, [1], {1: ["odd"]})
    await go(2)
    ok(tg.calls == [1], "«ok» в незнакомом виде — считаем отправленным")


async def endless(kind):
    setup(kind, [1, 2], {1: ["500"] * 99})
    await go(NOTIFY_TRIES + 5)
    ok(tg.calls.count(1) == NOTIFY_TRIES and tg.got == [2], f"не больше {NOTIFY_TRIES} попыток")


async def restart(kind):
    setup(kind, [1, 2, 3, 4])
    stop = asyncio.Event()
    tg.hook = lambda uid: len(tg.got) == 2 and stop.set()
    task = asyncio.create_task(go())
    await stop.wait()
    task.cancel()  # второе сообщение принято Telegram, но ответ бот обработать не успел
    await asyncio.gather(task, return_exceptions=True)
    ok(task.cancelled() and len(tg.got) == 2, "процесс остановлен на втором получателе")
    M.db, old = DB(os.environ["DB_PATH"], os.environ["MASTER_KEY"]), M.db
    old.conn.close()
    tg.hook = None
    await go(2)
    ok(sorted(tg.got) == [1, 2, 3, 4], "после перезапуска дошло остальным, никому дважды")


# ------------------------------------------------ устаревшее и особые случаи

async def entry_outdated():
    setup("запись", [1, 2, 3, 4], {u: ["500"] for u in (1, 2, 3, 4)})
    await go()
    add_entry(1, is_open=False)
    M.db.delete_entry(2, "e1")
    M.db.set_reminders(3, False)
    await go(2)
    ok(tg.got == [4], "закрыта, удалена, напоминания выключены — не шлём; остальным дошло")


async def entry_outdated_mid_pass():
    setup("запись", [1, 2, 3])

    def others(uid):
        a, b = [u for u in (1, 2, 3) if u != uid]
        if len(tg.got) == 1:
            add_entry(a, is_open=False)
            M.db.set_reminders(b, False)
    tg.hook = others
    await go(2)
    ok(len(tg.got) == 1, "изменилось посреди прохода — остальным не шлём")


async def entry_edited():
    setup("запись", [1], {1: ["500", "500"]})
    await go()
    add_entry(1, sit="новый текст")
    ok(mark("запись", 1) == -1, "правка открытой записи не сбрасывает счёт попыток")
    await go(2)
    ok(tg.got == [1] and "новый текст" in tg.texts[-1], "повтор — со свежим текстом")


async def entry_closed_in_flight():
    setup("запись", [1], {1: ["500"]})
    tg.before = lambda uid: add_entry(1, is_open=False)
    await go()
    tg.before = None
    await go(2)
    ok(tg.calls == [1], "закрыли, пока запрос был в пути, — повтора нет")


async def entry_odd_data():
    setup("запись", [1])
    add_entry(1, sit=["не", "строка"])
    await go(2)
    ok(tg.got == [1], "странное содержимое записи не ломает проход")


async def inbox_outdated():
    setup("входящие", [1, 2, 3], {u: ["500"] for u in (1, 2, 3)})
    await go()
    M.db.inbox_delete(1, [x["id"] for x in M.db.inbox_list(1)])
    M.db.set_reminders(2, False)
    await go(2)
    ok(tg.got == [3], "прочитано, напоминания выключены — не шлём; остальным дошло")


async def inbox_old_ones():
    setup("входящие", [1])
    await go()
    fresh = add_inbox(1)
    tg.plan = {1: ["500"]}
    await go()
    M.db.inbox_delete(1, [fresh])
    await go(2)
    ok(len(tg.calls) == 2 and tg.got == [1], "о старом входящем уже напомнили — сбой с новым его не «оживляет»")


async def stats_one_admin_fails():
    setup("статистика", [1, 2], {1: ["500", "500"]})
    await go()
    ok(M.db.get_meta("stats_sent") is None, "день не закрыт, пока одному не дошло")
    await go(3)
    ok(sorted(tg.got) == [1, 2] and M.db.get_meta("stats_sent") == "2026-12-22", "дошло обоим по одному, день закрыт")
    at(23, 13)
    await go(2)
    ok(sorted(tg.got) == [1, 1, 2, 2], "на следующий день — снова по одному")


async def stats_next_day():
    setup("статистика", [1], {1: ["500"]})
    await go()
    at(23, 0, 5)
    await go()
    ok(len(tg.calls) == 1, "после полуночи вчерашнюю не досылаем")
    at(23, 12)
    await go(2)
    ok(tg.got == [1], "в полдень уходит новая, одна")


async def stats_already_sent_by_old_version():
    setup("статистика", [1])
    M.db.set_meta("stats_sent", "2026-12-22")
    await go()
    ok(not tg.calls, "обновили бота днём — статистика не приходит второй раз")


async def evening_not_blocked():
    setup("запись", [1], {1: ["429:600"]})
    M.db.ensure_user(2)
    at(22, 21)
    await go()
    ok(tg.calls[0] == 1 and tg.got == [2], "пауза из-за 429 не мешает вечерним напоминаниям")


COMMON = [success, temporary, flood, no_connection, long_outage, lost_answer, all_hang, refused, odd_answer, endless, restart]
SPECIAL = [entry_outdated, entry_outdated_mid_pass, entry_edited, entry_closed_in_flight, entry_odd_data, inbox_outdated,
           inbox_old_ones, stats_one_admin_fails, stats_next_day, stats_already_sent_by_old_version, evening_not_blocked]


async def run(seed):
    global current
    app = base.web.Application()
    app.router.add_route("*", "/{x:.*}", tg.handle)
    runner = base.web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    site = base.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    for name, port in (("good", site._server.sockets[0].getsockname()[1]), ("dead", 1)):
        api = base.TelegramAPIServer.from_base(f"http://127.0.0.1:{port}")
        bots[name] = base.Bot("123456:TEST", session=base.AiohttpSession(api=api))
    M.datetime = base.FakeDT
    checks = [(f"{f.__name__} · {k}", f, (k,)) for f in COMMON for k in KINDS] + [(f.__name__, f, ()) for f in SPECIAL]
    random.Random(seed).shuffle(checks)
    for current, f, args in checks:
        print(current)
        reset()
        await f(*args)
    for b in bots.values():
        await b.session.close()
    await runner.cleanup()


if __name__ == "__main__":
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else random.randrange(10**6)
    print("aiogram", base.aiogram.__version__, "· зерно порядка", seed)
    asyncio.run(run(seed))
    print("ИТОГ:", "всё ок" if not fails else f"ошибок: {fails}")
    sys.exit(1 if fails else 0)
