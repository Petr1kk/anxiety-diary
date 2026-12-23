"""Голосовое в чат боту: расшифровка идёт минуты, а человек за это время что-то делает.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_voice_chat.py
Настоящие: диспетчер бота, база, ручка удаления входящих. Подменены: отправка в Telegram, скачивание и whisper.

Проверяет: обычный аккаунт и E2E; приложение закрыто; голосовую удалили до и после конца расшифровки (E2E: текст
не приходит отдельным сообщением); E2E включили посреди ожидания; очередь: пачка от одного не держит остальных;
сообщение о ходе не дошло; ответ честный.
"""
import asyncio
import base64
import json
import logging
import os
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN  # noqa: E402
from test_e2e import ok, fails, MK, ADMIN  # noqa: E402

PLAIN, SEALED, THIRD = 5555, 6666, 7777


def main():
    os.environ.update({"BOT_TOKEN": TOKEN, "DB_PATH": os.path.join(tempfile.mkdtemp(), "t.db"), "MASTER_KEY": MK,
                       "ADMIN_IDS": str(ADMIN), "WEBAPP_URL": "http://127.0.0.1:1"})
    os.environ.pop("E2E_USERS", None)
    logging.disable(logging.CRITICAL)
    import main as M
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from test_bot_test_mode import Chat, SAID
    bot = Chat(M)
    con = M.db.conn

    def lock(uid):
        pub = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        con.execute("UPDATE users SET e2e=1, pubkey=? WHERE h=?", (base64.b64encode(pub).decode(), M.db.h(uid)))
        con.commit()

    def ids(uid):
        return [r[0] for r in con.execute("SELECT id FROM inbox WHERE h=? ORDER BY rowid", (M.db.h(uid),))]

    def delete(uid, some, drop=True):
        """как это делает приложение: DELETE /api/inbox"""
        class Req(dict):
            async def json(self):
                return {"ids": some, **({"drop": True} if drop else {})}
        old, M.read_json = M.read_json, lambda r: r.json()
        try:            # цикл событий уже занят ботом; ждать в этой ручке нечего — проходим её за один шаг
            M.api_inbox_delete(Req(uid=uid)).send(None)
        except StopIteration as done:
            return json.loads(done.value.text)["deleted"]
        finally:
            M.read_json = old

    for u in (PLAIN, SEALED, THIRD):
        M.db.ensure_user(u)
    lock(SEALED)

    print("1. Обычный аккаунт, приложение закрыто")
    r = bot.send(PLAIN, media="voice")
    v = ids(PLAIN)
    ok("минута" in r[-2][0] and SAID in r[-1][0] and "рядом с голосовой" in r[-1][0], "ожидание честное, текст показан")
    ok(len(v) == 1 and M.db.inbox_get(PLAIN, v[0])["data"].get("text") == SAID, "текст лёг к голосовой во входящих")
    M.db.inbox_delete(PLAIN, v)
    M.db.put_entry(PLAIN, "e1", {"ts": int(time.time() * 1000), "sit": "первая", "open": True})
    r = bot.send(PLAIN, media="voice", during=lambda: M.bind_inbox(PLAIN, ids(PLAIN)[0], "e1"))
    e = M.db.get_entry(PLAIN, "e1")
    ok(e["voice"][0].get("text") == SAID and "рядом с голосовой" in r[-1][0], "прикрепил к записи, пока ждал, — текст пришёл в запись")
    r = bot.send(PLAIN, media="voice", during=lambda: delete(PLAIN, ids(PLAIN)))
    ok(not ids(PLAIN) and SAID in r[-1][0] and M.VOICE_GONE in r[-1][0], "удалил, пока ждал, — текст только в чате, и так и сказано")

    print("2. E2E, приложение закрыто")
    r = bot.send(SEALED, media="voice")
    v = ids(SEALED)
    raw = str([tuple(x) for x in con.execute("SELECT * FROM inbox WHERE h=?", (M.db.h(SEALED),))])
    ok(len(v) == 2 and "под замок" in r[-1][0] and SAID not in raw, "голосовая и текст запечатаны, ждут приложения")
    ok(delete(SEALED, v[:1]) == 2 and not ids(SEALED), "удалил голосовую, а про текст приложение не знало, — ушли оба")
    r = bot.send(SEALED, media="voice", during=lambda: delete(SEALED, ids(SEALED)))
    ok(not ids(SEALED) and M.VOICE_GONE in r[-1][0], "удалил и закрыл приложение до конца расшифровки — текст потом не приходит")
    r = bot.send(SEALED, media="voice", during=lambda: delete(SEALED, ids(SEALED), drop=False))
    ok(len(ids(SEALED)) == 1 and "под замок" in r[-1][0], "прикрепил к записи, пока ждал, — текст всё равно приходит")
    delete(SEALED, ids(SEALED))
    bot.send(SEALED, media="voice")
    v = ids(SEALED)
    delete(PLAIN, v[:1])
    ok(ids(SEALED) == v, "чужой удалить не может")
    delete(SEALED, v)
    bot.fail = True
    r = bot.send(SEALED, media="voice", during=None)
    bot.fail = False
    ok("Не получилось" in r[-1][0] and len(ids(SEALED)) == 1, "не расшифровалось — голосовая на месте")
    delete(SEALED, ids(SEALED))
    ok(SAID not in str(M.CHAT_JOBS), "в памяти сервера только id, текста нет")
    for j in M.CHAT_JOBS.values():
        j["exp"] = 1.0
    M.chat_drop(SEALED, [])
    ok(not M.CHAT_JOBS, "старые отметки убираются")

    print("3. E2E включили, пока шла расшифровка")
    r = bot.send(THIRD, media="voice", during=lambda: lock(THIRD))
    raw = str([tuple(x) for x in con.execute("SELECT * FROM inbox WHERE h=?", (M.db.h(THIRD),))])
    ok(len(ids(THIRD)) == 2 and "под замок" in r[-1][0] and SAID not in raw, "текст запечатан, а не записан ключом сервера")

    print("4. Очередь и сбои")
    began, free = [], asyncio.Event()

    async def hear(data, lang="ru"):
        began.append(data)
        await free.wait()
        return SAID

    async def load(path, **kw):
        import io
        return io.BytesIO(path.encode())
    M.bot.download_file, M.transcribe.transcribe = load, hear

    def msg(uid):
        async def answer(t, **kw):
            return types.SimpleNamespace(edit_text=answer)
        return types.SimpleNamespace(from_user=types.SimpleNamespace(id=uid), answer=answer)

    async def crowd():
        for f in ("A1", "A2", "A3"):
            M.chat_voice(M.voice_to_text(msg(PLAIN), "x", f, 3))
        M.chat_voice(M.voice_to_text(msg(SEALED), "y", "B1", 3))
        await asyncio.sleep(0.1)
        first = list(began)
        free.set()
        await asyncio.wait_for(asyncio.gather(*M.CHAT_TASKS), 5)
        return first
    first = bot.loop.run_until_complete(crowd())
    ok(first == [b"A1", b"B1"], f"пачка от одного не держит второго ({first})")
    ok(began[2:] == [b"A2", b"A3"] and not M.CHAT_TASKS and not M.CHAT_TURN, "остальные по порядку, очередь за собой убирается")

    said = []

    def lame(uid):
        async def answer(t, **kw):
            said.append(t)
            if len(said) == 1:
                raise RuntimeError("нет связи")
        return types.SimpleNamespace(from_user=types.SimpleNamespace(id=uid), answer=answer)
    iid = M.to_inbox(PLAIN, {"k": "voice", "tg": "C1", "kind": "voice", "dur": 3})
    bot.loop.run_until_complete(M.voice_to_text(lame(PLAIN), iid, "C1", 3))
    ok(SAID in said[-1] and M.db.inbox_get(PLAIN, iid)["data"].get("text") == SAID, "сообщение о ходе не дошло — текст всё равно сохранён и показан")

    print("\nИТОГ:", "Проблем не найдено ✅" if not fails else f"Проблем: {len(fails)}")
    for f in fails:
        print(" -", f)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
