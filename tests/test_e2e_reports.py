"""Этап 4 E2E: отчёты (картинка и таблица) собираются на клиенте, сервер записи не читает.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_e2e_reports.py
Нужны aiohttp и aiogram (браузер не нужен: сервер поднимается прямо в процессе).

Проверяет:
- E2E-пользователь (fmt=2): открытый текст записи сервер не принимает (409), в базе и в /api/state только шифротекст;
- /api/send/report пересылает в чат ровно те байты и имя, что прислал браузер, и только своему пользователю;
- /api/dl (кнопка «Сохранить на устройство» в Telegram 8.0+): файл живёт в памяти, отдаётся по случайной ссылке
  как вложение, не пишется на диск, исчезает по сроку, имя чистится, на пользователя не больше 3 файлов;
- без подписи Telegram /api/dl и /api/send/report «не существуют» (404).
Код выхода 1, если что-то не так.
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN  # noqa: E402

TMP = tempfile.mkdtemp(prefix="e2e-reports-")
ADMIN, OTHER = 4242, 5555
SECRET = "секрет-тест-ситуация"
os.environ.update({"BOT_TOKEN": TOKEN, "DB_PATH": os.path.join(TMP, "diary.db"), "ADMIN_IDS": str(ADMIN),
                   "MASTER_KEY": "k" * 64, "WEBAPP_URL": "https://example.test", "E2E_USERS": "admins"})

import aiohttp  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
import main  # noqa: E402
from auth import sign_init_data  # noqa: E402

fails = []


def ok(cond, what):
    print(("OK   " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


def hdr(uid):
    return {"X-Telegram-Init-Data": sign_init_data({"id": uid, "first_name": "U", "language_code": "ru"}, TOKEN)}


def form(data: bytes, name: str, ctype: str):
    fd = aiohttp.FormData()
    fd.add_field("file", data, filename=name, content_type=ctype)
    return fd


PNG = b"\x89PNG\r\n\x1a\n" + b"report-bytes-" * 500
CSV = "дата;тревога\n2026-12-18;5\n".encode("utf-8")
CIPHER = "AAAA" + "x" * 120  # «шифротекст» — серверу всё равно, что внутри


async def run():
    sent = []

    async def fake_send_document(chat_id, document, caption=None, **kw):
        sent.append((chat_id, document.filename, document.data, caption))

    main.bot.send_document = fake_send_document
    cl = TestClient(TestServer(main.make_app()))
    await cl.start_server()
    try:
        # --- переход админа в E2E (всё «зашифровано в браузере»)
        setup = {"wrapped_dek": CIPHER, "kdf": {"alg": "PBKDF2-SHA256", "iter": 200_000, "salt": "c2FsdA"},
                 "pubkey": CIPHER, "priv_enc": CIPHER, "reset": "a" * 64, "entries": []}
        r = await cl.post("/api/e2e/setup", json=setup, headers=hdr(ADMIN))
        ok(r.status == 200, f"E2E включён у админа ({r.status})")
        ok(main.db.is_e2e(ADMIN), "db.is_e2e(admin) = True")

        # --- открытый текст сервер не принимает, шифротекст хранит как есть
        r = await cl.put("/api/entries/e1", json={"ts": 1766000000000, "situation": SECRET, "anxiety": 5},
                         headers=hdr(ADMIN))
        ok(r.status == 409, f"E2E: запись открытым текстом отклонена ({r.status})")
        r = await cl.put("/api/entries/e2", json={"ts": 1766000000000, "blob": CIPHER}, headers=hdr(ADMIN))
        ok(r.status == 200, f"E2E: зашифрованная запись принята ({r.status})")
        r = await cl.get("/api/state", headers=hdr(ADMIN))
        st = await r.json()
        es = st.get("entries", [])
        ok(len(es) == 1 and es[0].get("blob") == CIPHER, "state отдаёт только blob")
        ok(SECRET not in await r.text(), "в state нет открытого текста")

        # --- отчёт в чат: сервер пересылает байты как есть, своему пользователю
        r = await cl.post("/api/send/report?caption=Отчёт", data=form(PNG, "dnevnik.png", "image/png"),
                          headers=hdr(ADMIN))
        ok(r.status == 200, f"/api/send/report: 200 ({r.status})")
        ok(len(sent) == 1 and sent[0][0] == ADMIN and sent[0][1] == "dnevnik.png" and sent[0][2] == PNG,
           "в чат ушли те же байты, тому же пользователю, с тем же именем")
        r = await cl.post("/api/send/report", data=form(CSV, "dnevnik.csv", "text/csv"), headers=hdr(ADMIN))
        ok(r.status == 200 and sent[-1][2] == CSV, "CSV тоже пересылается без изменений")
        r = await cl.post("/api/send/report", data=form(PNG, "x.png", "image/png"))
        ok(r.status == 404, f"/api/send/report без подписи: 404 ({r.status})")

        # --- «Сохранить на устройство»: временная ссылка
        before = set(os.listdir(TMP))
        r = await cl.post("/api/dl", data=form(PNG, "dnevnik-trevogi-2026.png", "image/png"), headers=hdr(ADMIN))
        ok(r.status == 200, f"/api/dl: 200 ({r.status})")
        j = await r.json()
        path = j.get("path", "")
        ok(path.startswith("/dl/") and path.endswith("/dnevnik-trevogi-2026.png"), f"ссылка вида /dl/<токен>/<имя>: {path}")
        r = await cl.get(path)  # без initData: Telegram скачивает по ссылке сам
        body = await r.read()
        ok(r.status == 200 and body == PNG, "по ссылке отдаются те же байты")
        ok(r.headers.get("Content-Type", "").startswith("image/png"), "Content-Type image/png")
        ok("attachment" in r.headers.get("Content-Disposition", ""), "Content-Disposition: attachment")
        ok(r.headers.get("Cache-Control") == "no-store", "Cache-Control: no-store")
        ok(set(os.listdir(TMP)) - before <= {"diary.db-wal", "diary.db-shm", "diary.db-journal"},
           "файл не записан на диск")
        dbfile = b"".join(Path(TMP, f).read_bytes() for f in os.listdir(TMP) if f.startswith("diary.db"))
        ok(b"report-bytes-" not in dbfile and SECRET.encode() not in dbfile, "в базе нет ни отчёта, ни открытого текста")

        r = await cl.post("/api/dl", data=form(CSV, "t.csv", "text/csv"), headers=hdr(ADMIN))
        p2 = (await r.json())["path"]
        r = await cl.get(p2)
        ok(r.status == 200 and r.headers.get("Content-Type", "").startswith("text/csv") and await r.read() == CSV,
           "CSV по ссылке: text/csv, те же байты")

        r = await cl.get("/dl/nonexistent-token-123/x.png")
        ok(r.status == 404, f"неизвестный токен: 404 ({r.status})")
        r = await cl.post("/api/dl", data=form(PNG, "x.png", "image/png"))
        ok(r.status == 404, f"/api/dl без подписи: 404 ({r.status})")

        # опасное имя
        r = await cl.post("/api/dl", data=form(PNG, '../../etc/pa"ss<w>d.exe', "image/png"), headers=hdr(OTHER))
        name = (await r.json()).get("name", "")
        ok(r.status == 200 and "/" not in name and ".." not in name and '"' not in name and name.endswith(".png"),
           f"имя очищено: {name!r}")

        # не больше 3 файлов на пользователя
        paths = []
        for i in range(5):
            r = await cl.post("/api/dl", data=form(PNG, f"f{i}.png", "image/png"), headers=hdr(OTHER))
            paths.append((await r.json())["path"])
        mine = [v for v in main.DL_FILES.values() if v[0] == OTHER]
        ok(len(mine) <= main.DL_PER_USER, f"у пользователя в памяти {len(mine)} файла(ов) (≤ {main.DL_PER_USER})")
        r = await cl.get(paths[0])
        ok(r.status == 404, "самый старый файл вытеснен")
        r = await cl.get(paths[-1])
        ok(r.status == 200, "последний файл доступен")

        # срок жизни
        main.dl_gc(now=__import__("time").time() + main.DL_TTL + 1)
        r = await cl.get(paths[-1])
        ok(r.status == 404, "после срока ссылка не работает")
        ok(not main.DL_FILES, "память очищена")
    finally:
        await cl.close()


asyncio.run(run())
print("\nИТОГ:", "всё ок" if not fails else f"{len(fails)} ошибок")
sys.exit(1 if fails else 0)
