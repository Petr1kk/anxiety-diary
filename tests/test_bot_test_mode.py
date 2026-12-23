"""Тестовый режим бота (/test) и кнопка «Удалить» в блоке «Из чата».

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_bot_test_mode.py
Нужно то же, что для tests/ui_check.py. Настоящие: диспетчер бота, переводчик исходящих, сервер, база, браузер.
Подменены: отправка в Telegram, скачивание файла и whisper.

Проверяет: в тесте ноль новых строк в inbox, entries, voice и activity (голос, аудио, кружок, текст; обычный и E2E);
режим решается по времени отправки; выключение во время расшифровки; истечение; перезапуск; не-админ; ru/uk;
удаление из «Из чата»: отмена, ошибка сервера, чужое, парная расшифровка E2E, опоздавшая расшифровка.
"""
import asyncio
import datetime
import io
import logging
import os
import sqlite3
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port, tg_stub  # noqa: E402
from test_e2e import ok, fails, start, call, MK, ADMIN, SS_STUB  # noqa: E402
from auth import sign_init_data  # noqa: E402

USER, OTHER = 5555, 7777
MARK = "🧪 Тест, в дневник не сохранено"
SAID, TYPED = "секретная-проба-голосом", "секретная-проба-текстом"


def init(uid, lang="ru"):
    return sign_init_data({"id": uid, "first_name": "U", "language_code": lang}, TOKEN)


class Chat:
    """Шлёт боту сообщения через настоящий диспетчер и собирает его ответы."""

    def __init__(self, M):
        self.M, self.n, self.out, self.gate, self.fail = M, 0, [], None, False
        self.loop = asyncio.new_event_loop()
        M.bot.session.make_request = self._send
        M.bot.get_file, M.bot.download_file = self._file, self._load
        M.transcribe.transcribe, M.transcribe.enabled = self._hear, lambda: True

    async def _send(self, bot, method, timeout=None):
        from aiogram.types import Message
        self.out.append((getattr(method, "text", None) or "", getattr(method, "reply_markup", None)))
        return Message.model_validate({"message_id": 9000 + len(self.out), "date": int(time.time()), "text": "x",
                                       "chat": {"id": method.chat_id, "type": "private"}}).as_(bot)

    async def _file(self, fid, **kw):
        return types.SimpleNamespace(file_path=fid)

    async def _load(self, path, **kw):
        return io.BytesIO(b"OGG")

    async def _hear(self, data, lang="ru"):
        if self.gate:
            await self.gate.wait()
        return "" if self.fail else SAID

    def send(self, uid, text=None, media=None, at=None, during=None):
        """Одно сообщение; during — что сделать, пока идёт расшифровка. Возвращает ответы бота."""
        from aiogram.types import Update
        self.n += 1
        fid = f"FILE{self.n}"
        f = {"file_id": fid, "file_unique_id": fid, "duration": 4}
        msg = {"message_id": self.n, "date": int(at or time.time()), "chat": {"id": uid, "type": "private"},
               "from": {"id": uid, "is_bot": False, "first_name": "U"}}
        if text:
            msg["text"] = text
            if text.startswith("/"):
                msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text)}]
        else:
            msg[media] = {**f, "length": 240} if media == "video_note" else f
        a = len(self.out)

        async def go():
            old = asyncio.all_tasks()
            self.gate = asyncio.Event() if during else None
            await self.M.dp.feed_update(self.M.bot, Update.model_validate({"update_id": self.n, "message": msg}))
            if during:
                await asyncio.sleep(0.05)
                during()
                self.gate.set()
            rest = asyncio.all_tasks() - old
            if rest:
                await asyncio.wait_for(asyncio.gather(*rest), 10)

        # расшифровка идёт в фоне; during — обычная функция, базу она меняет напрямую
        self.loop.run_until_complete(go())
        return self.out[a:]


def main():
    port, db_path = free_port(), os.path.join(tempfile.mkdtemp(), "t.db")
    srv = start(port, db_path)
    base = f"http://127.0.0.1:{port}"
    os.environ.update({"BOT_TOKEN": TOKEN, "DB_PATH": db_path, "MASTER_KEY": MK, "ADMIN_IDS": str(ADMIN), "WEBAPP_URL": base})
    os.environ.pop("E2E_USERS", None)
    logs = io.StringIO()
    logging.basicConfig(level=logging.DEBUG)
    root = logging.getLogger()
    for h in root.handlers[:]:
        root.removeHandler(h)
    root.addHandler(logging.StreamHandler(logs))
    import main as M
    con = sqlite3.connect(db_path, check_same_thread=False)
    ia, iu = init(ADMIN), init(USER)
    bot = Chat(M)

    def rows(uid=ADMIN):
        return [con.execute(f"SELECT COUNT(*) FROM {t} WHERE h=?", (M.db.h(uid),)).fetchone()[0]
                for t in ("inbox", "entries", "voice", "activity")]

    def clean():
        con.execute("DELETE FROM inbox")
        con.commit()

    def quiet(what):
        """всё, что можно прислать, в тесте не оставляет следов"""
        before = rows()
        for media in ("voice", "audio", "video_note"):
            r = bot.send(ADMIN, media=media)
            ok(MARK in r[-1][0] and SAID in r[-1][0] and not any(k for _, k in r), f"{what}: {media} → расшифровка с пометкой, без кнопок")
        r = bot.send(ADMIN, TYPED)
        ok(r == [(MARK, None)], f"{what}: текст → только пометка, без кнопок")
        ok(rows() == before, f"{what}: новых строк нет ({before} → {rows()})")

    def saves(what, at=None):
        before = rows()
        r1, r2 = bot.send(ADMIN, media="voice", at=at), bot.send(ADMIN, "обычный текст", at=at)
        ok(rows()[0] >= before[0] + 2 and MARK not in str(r1 + r2) and r2[-1][1], f"{what}: снова сохраняется, кнопки есть")

    def mode(e2e):
        w = "E2E" if e2e else "обычный"
        clean()
        now = int(time.time())
        r = bot.send(ADMIN, "/test")
        end = datetime.datetime.fromtimestamp(now + 1800, M.TZ)
        ok(len(r) == 1 and "включён до" in r[0][0] and any((end + datetime.timedelta(minutes=d)).strftime("%H:%M") in r[0][0] for d in (0, 1)),
           f"{w}: /test включает и называет время")
        quiet(w)
        a, b = rows(), M.db
        M.db = type(M.db)(db_path, MK)          # перезапуск бота: новый объект базы
        r = bot.send(ADMIN, TYPED)
        ok(r == [(MARK, None)] and rows() == a, f"{w}: после перезапуска режим на месте")
        M.db.conn.close()
        M.db = b
        bot.fail = True
        r = bot.send(ADMIN, media="voice")
        bot.fail = False
        ok(MARK in r[-1][0] and "Не получилось" in r[-1][0] and "сохранена" not in r[-1][0] and rows() == a, f"{w}: сбой расшифровки — честный ответ")
        M.transcribe.enabled = lambda: False
        r = bot.send(ADMIN, media="voice")
        M.transcribe.enabled = lambda: True
        ok(len(r) == 1 and MARK in r[0][0] and rows() == a, f"{w}: расшифровка выключена — пометка есть")
        r = bot.send(ADMIN, "/reminders")
        ok(r and "Напоминания" in r[0][0], f"{w}: другие команды работают")
        r = bot.send(ADMIN, media="voice", during=lambda: M.db.set_test_end(ADMIN, now - 5))
        ok(MARK in r[-1][0] and rows() == a, f"{w}: режим кончился во время расшифровки — всё равно тест")
        saves(f"{w}, после этого")
        clean()
        bot.send(ADMIN, "/test")
        saves(f"{w}, истекли 30 минут", at=time.time() + 1900)
        clean()
        r = bot.send(ADMIN, "/test")
        ok(len(r) == 1 and "выключен" in r[0][0] and "снова сохраняются" in r[0][0], f"{w}: повторная /test выключает")
        saves(f"{w}, после выключения")
        clean()

    try:
        print("1. Режим, обычный аккаунт")
        now = int(time.time() * 1000)
        for i in (ia, iu, init(OTHER)):
            call(base, i, "GET", "/api/state")
        for i in (ia, iu):
            call(base, i, "PUT", "/api/entries/e1", {"ts": now - 60000, "sit": "первая", "level": 5, "open": True})
        mode(False)

        print("2. Не-админ")
        ok(bot.send(USER, "/test") == bot.send(USER, "/nosuchcommand") == [], "не-админу тишина, как на неизвестную команду")
        n = rows(USER)[0]
        bot.send(USER, "после чужой команды")
        ok(rows(USER)[0] == n + 1, "у не-админа всё сохраняется")
        M.db.set_test(USER, 0, int(time.time()) + 999)
        bot.send(USER, "даже если строка есть в базе")
        ok(rows(USER)[0] == n + 2, "режим действует только для ADMINS")
        clean()

        print("3. По-украински")
        M.db.set_lang(ADMIN, "uk")
        t = [bot.send(ADMIN, "/test")[0][0], bot.send(ADMIN, "слово")[0][0], bot.send(ADMIN, media="voice")[-1][0]]
        bot.fail = True
        t.append(bot.send(ADMIN, media="voice")[-1][0])
        bot.fail = False
        t.append(bot.send(ADMIN, "/test")[0][0])
        ok("увімкнено до" in t[0] and "не збережено" in t[1] and SAID in t[2] and "Не вдалося" in t[3] and "вимкнено" in t[4]
           and not any(c in "".join(t) for c in "ыэъё"), "ответы переведены целиком")
        M.db.set_lang(ADMIN, "ru")

        from playwright.sync_api import sync_playwright
        import concurrent.futures as cf
        # playwright держит свой цикл событий в этом потоке — бота во время браузера гоняем в соседнем
        side = cf.ThreadPoolExecutor(1)
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            errs = []

            def page(ini, lang="ru", ss=False):
                c = br.new_context(viewport={"width": 360, "height": 800}, is_mobile=True, has_touch=True)
                c.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                c.add_init_script(tg_stub(ini, "dark"))
                c.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
                if ss:
                    c.add_init_script(SS_STUB)
                pg = c.new_page()
                pg.set_default_timeout(15000)
                pg.on("pageerror", lambda ex: errs.append(str(ex)))
                pg.goto(base + ("/uk" if lang == "uk" else "/"))
                pg.wait_for_function("window.__app && __app.online")
                return pg

            def ids(uid):
                return {r[0] for r in con.execute("SELECT id FROM inbox WHERE h=?", (M.db.h(uid),))}

            def drop(pg, iid):
                pg.click(f'#chatList [data-ci="{iid}"] [data-ca=del]')
                pg.wait_for_selector("#confirm.on")

            def gone(uid, iid):
                for _ in range(50):
                    if iid not in ids(uid):
                        return True
                    pg.wait_for_timeout(100)
                return False

            print("4. «Удалить» в «Из чата», обычный аккаунт, 360px")
            for lang, word in (("ru", "Удалить"), ("uk", "Видалити")):
                x = M.to_inbox(USER, {"k": "text", "v": "лишнее"})
                y = M.to_inbox(USER, {"k": "voice", "tg": "V" + lang, "kind": "voice", "dur": 3, "text": "голос"})
                z = M.to_inbox(USER, {"k": "text", "v": "нужное"})
                pg = page(init(USER, lang), lang)
                pg.wait_for_selector(f'#chatList [data-ci="{x}"]')
                b = pg.locator(f'#chatList [data-ci="{x}"] [data-ca=del]')
                box = b.bounding_box()
                ok(b.inner_text().strip() == word and box["x"] + box["width"] <= 360 and pg.evaluate("document.documentElement.scrollWidth") <= 360,
                   f"[{lang}] кнопка «{word}» помещается")
                pg.locator(f'#chatList [data-ci="{x}"]').scroll_into_view_if_needed()
                pg.screenshot(path=str(ROOT / f"tests/out/chat_delete_{lang}.png"))
                pick, att = pg.locator(f'#chatList [data-ci="{x}"] .chatPick'), f'#chatList [data-ci="{x}"] [data-ca=att]'
                seen = [pick.is_visible()]
                for _ in range(2):
                    pg.click(att)
                    seen.append(pick.is_visible())
                ok(seen == [False, True, False], f"[{lang}] выбор записи: скрыт → «Прикрепить к…» показывает → повторно прячет ({seen})")
                drop(pg, x)
                if lang == "uk":
                    ok("щоденник" in pg.inner_text("#cQ"), "[uk] вопрос переведён")
                pg.click("#cNo")
                pg.wait_for_timeout(300)
                ok(x in ids(USER) and b.is_visible(), f"[{lang}] отмена ничего не удаляет")
                if lang == "ru":
                    pg.route("**/api/inbox", lambda r: r.abort())
                    drop(pg, x)
                    pg.click("#cYes")
                    pg.wait_for_timeout(500)
                    ok(x in ids(USER) and b.is_visible(), "нет связи — сообщение остаётся на месте")
                    pg.unroute("**/api/inbox")
                for i in (x, y):
                    drop(pg, i)
                    pg.click("#cYes")
                    ok(gone(USER, i), f"[{lang}] удалено на сервере")
                pg.wait_for_timeout(300)
                ok(z in ids(USER) and pg.locator("#chatList [data-ci]").count() == 1, f"[{lang}] соседнее сообщение на месте")
                pg.reload()
                pg.wait_for_selector(f'#chatList [data-ci="{z}"]')
                ok(pg.locator("#chatList [data-ci]").count() == 1, f"[{lang}] после перезагрузки не вернулось")
                pg.context.close()
                st, _ = call(base, init(OTHER), "DELETE", "/api/inbox", {"ids": [z]})
                ok(z in ids(USER), f"чужое не удаляется (ответ {st})")
                clean()
            e = call(base, iu, "GET", "/api/state")[1]["entries"]
            ok(len(e) == 1 and not e[0].get("voice") and not e[0].get("note"), "записи удаление не задело")

            print("5. E2E")
            pg = page(ia, ss=True)
            pg.click("#e2eGo")
            pg.wait_for_selector("#e2eCode:not([hidden])")
            pg.fill("#e2eChk", pg.inner_text("#e2eV").replace("-", "").replace("\n", "").strip()[-4:])
            pg.click("#e2eSaved")
            pg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
            ok(M.db.is_e2e(ADMIN), "админ перешёл на E2E")
            pg.goto("about:blank")              # приложение закрыто: само входящие не разбирает
            side.submit(mode, True).result()

            v = M.to_inbox(ADMIN, {"k": "voice", "tg": "TG1", "kind": "voice", "dur": 3})
            vt = M.to_inbox(ADMIN, {"k": "voice_text", "tg": "TG1", "v": "парная", "dur": 3})
            k = M.to_inbox(ADMIN, {"k": "text", "v": "нужное"})
            late = M.to_inbox(ADMIN, {"k": "voice", "tg": "TG2", "kind": "voice", "dur": 3})
            pg.goto(base + "/")
            pg.wait_for_selector(f'#chatList [data-ci="{v}"]')
            ok(pg.locator("#chatList [data-ci]").count() == 3, "голосовая и её расшифровка — одна карточка")
            drop(pg, v)
            pg.click("#cYes")
            ok(gone(ADMIN, v) and ids(ADMIN) == {k, late}, "голосовая удалена вместе с парной расшифровкой")
            drop(pg, late)
            with pg.expect_request(lambda r: r.method == "DELETE" and r.url.endswith("/api/inbox")) as rq:
                pg.click("#cYes")
            ok(rq.value.post_data_json.get("drop") is True, "приложение говорит серверу, что будущая расшифровка тоже не нужна")
            ok(gone(ADMIN, late), "голосовая без расшифровки удалена")
            lt = M.to_inbox(ADMIN, {"k": "voice_text", "tg": "TG2", "v": "опоздала", "dur": 3})
            pg.evaluate("document.dispatchEvent(new Event('visibilitychange'))")   # приложение снова на экране → загрузка
            ok(gone(ADMIN, lt) and pg.locator("#chatList [data-ci]").count() == 1, "опоздавшая расшифровка удалённой голосовой не всплывает")
            ok(ids(ADMIN) == {k} and vt not in ids(ADMIN), "нужное сообщение на месте")
            ok(not errs, f"нет ошибок JS {errs}")
            br.close()

        print("6. Следы и удаление аккаунта")
        raw = b"".join(Path(db_path + s).read_bytes() for s in ("", "-wal") if os.path.exists(db_path + s))
        ok(SAID not in logs.getvalue() and TYPED not in logs.getvalue(), "текста теста нет в журнале")
        ok(TYPED.encode() not in raw, "текста теста нет в базе открыто")
        M.db.set_test(ADMIN, 1, 2)
        M.db.delete_user(ADMIN)
        ok(M.db.get_meta("test:" + M.db.h(ADMIN)) is None, "«Удалить всё» убирает и отметку режима")
    finally:
        srv.kill()
    print("\nИТОГ:", "Проблем не найдено ✅" if not fails else f"Проблем: {len(fails)}")
    for f in fails:
        print(" -", f)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
