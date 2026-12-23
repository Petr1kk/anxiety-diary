"""Вечернее напоминание: проход по пользователям — максимум раз в день.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_remind_once.py
Нужны aiohttp и aiogram (сервер и браузер не нужны).

check_reminders() крутится каждые ~5 минут. Весь час REMIND_HOUR он раньше заново проходил по всем
пользователям. Теперь после прохода ставится отметка meta.remind_day: второй запуск в тот же день
пользователей не перебирает, на следующий день — снова один проход. Код выхода 1, если что-то не так.
"""
import asyncio
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

fails = 0


def ok(cond, what):
    global fails
    print(("  OK   " if cond else "  FAIL ") + what)
    if not cond:
        fails += 1


def main() -> int:
    tmp = tempfile.mkdtemp()
    os.environ.update({"BOT_TOKEN": "123456:TEST", "DB_PATH": os.path.join(tmp, "t.db"),
                       "MASTER_KEY": "test-key-" + "x" * 40, "REMIND_HOUR": "21"})
    for k in ("ADMIN_IDS", "ALLOWED_IDS", "E2E_USERS", "WEBAPP_URL"):
        os.environ.pop(k, None)
    import main as M

    sent: list[tuple[int, str]] = []

    class FakeBot:
        async def send_message(self, chat, text, **kw):
            sent.append((chat, text))

        async def get_me(self, **kw):  # проверка «Telegram отвечает» перед проходом
            return None
    M.bot = FakeBot()
    M.ADMINS = set()

    for uid in (111, 222, 333):
        M.db.ensure_user(uid)
        M.db.set_reminders(uid, True)

    calls = {"n": 0}
    orig_all = M.db.all_users

    def counting_all():
        calls["n"] += 1
        return orig_all()
    M.db.all_users = counting_all

    clock = {"t": datetime(2026, 12, 19, 21, 0, tzinfo=M.TZ)}

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["t"]
    M.datetime = FakeDT

    def run_at(h, m, d=19):
        clock["t"] = datetime(2026, 12, d, h, m, tzinfo=M.TZ)
        asyncio.run(M.check_reminders())

    print("1. Днём (не REMIND_HOUR) — по пользователям не ходит")
    run_at(15, 0)
    ok(calls["n"] == 0 and not sent, "в 15:00 all_users не вызван, сообщений нет")

    print("2. Первый запуск в 21:00 — один проход, напоминание всем троим")
    run_at(21, 0)
    ok(calls["n"] == 1, "all_users вызван один раз")
    ok(sorted(c for c, _ in sent) == [111, 222, 333], "напоминание получили все трое")
    ok(M.db.get_meta("remind_day") == "2026-12-19", "отметка remind_day = сегодня")

    print("3. Второй и последующие запуски в тот же час — по пользователям не ходит")
    sent.clear()
    for m in (5, 10, 30, 55):
        run_at(21, m)
    ok(calls["n"] == 1, "all_users больше не вызывался (4 запуска в 21:05–21:55)")
    ok(not sent, "повторных напоминаний нет")

    print("4. После «перезапуска» (отметка в базе) — тоже не ходит")
    from db import DB
    d2 = DB(os.environ["DB_PATH"], os.environ["MASTER_KEY"])
    ok(d2.get_meta("remind_day") == "2026-12-19", "отметка лежит в таблице meta и видна новому подключению")

    print("5. Следующий день — снова ровно один проход")
    run_at(21, 0, d=20)
    run_at(21, 5, d=20)
    ok(calls["n"] == 2, "на следующий день all_users вызван ещё один раз")
    ok(sorted(c for c, _ in sent) == [111, 222, 333], "напоминание снова получили все трое, по одному разу")

    print("ИТОГ:", "всё ок" if not fails else f"ошибок: {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
