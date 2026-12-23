"""Голосовое из мини-аппа не теряется: сервер расшифровывает без соединения и держит текст до подтверждения.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_voice_keep.py
Whisper подменён: «расшифровка» идёт заданное время и возвращает известный текст, вызовы считаются в файле.

Проверяет: обрыв соединения во время расшифровки; тот же id — без второй расшифровки; чужой пользователь;
удаление после подтверждения; срок жизни; перезапуск сервера; пределы; «Удалить всё»; старый запрос без id;
E2E — ни текста, ни звука на диске, в базе и в журнале.
Код выхода 1, если что-то не так.
"""
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port  # noqa: E402
from test_e2e import ok, fails, MK, ADMIN  # noqa: E402
from auth import sign_init_data  # noqa: E402

TEXT = "СЕКРЕТНЫЙ-ТЕКСТ-ДИКТОВКИ"
AUDIO = b"AUDIO-MARKER-" * 300


def init(uid, lang="ru"):
    return sign_init_data({"id": uid, "first_name": "U", "language_code": lang}, TOKEN)


def start_fake(port, folder, slow=1.0, ttl=None):
    """Сервер с подменённым whisper. Журнал — folder/log.txt, счётчик расшифровок — folder/calls.txt"""
    env = {**os.environ, "BOT_TOKEN": TOKEN, "DB_PATH": os.path.join(folder, "t.db"), "PORT": str(port), "MASTER_KEY": MK,
           "WEBAPP_URL": f"http://127.0.0.1:{port}", "ADMIN_IDS": str(ADMIN), "NO_PROXY": "*", "no_proxy": "*",
           "FAKE_CALLS": os.path.join(folder, "calls.txt"), "FAKE_SLOW": str(slow), "FAKE_TEXT": TEXT,
           "PYTHONIOENCODING": "utf-8"}
    env.pop("E2E_USERS", None)
    code = f"""
import sys,os,asyncio;sys.path.insert(0,'app')
import main;from aiohttp import web
main.BOT_USERNAME='testbot'
async def fake(data,lang='ru'):
    open(os.environ['FAKE_CALLS'],'a').write('x')
    await asyncio.sleep(float(os.environ['FAKE_SLOW']))
    return '' if data.startswith(b'BAD') else os.environ['FAKE_TEXT']
main.transcribe.transcribe=fake
main.transcribe.enabled=lambda:True
{f'main.VOICE_TTL={ttl}' if ttl is not None else ''}
web.run_app(main.make_app(),host='127.0.0.1',port={port},print=None)
"""
    log = open(os.path.join(folder, "log.txt"), "ab")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(80):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p
        except OSError:
            time.sleep(0.2)
    p.kill()
    raise SystemExit("Сервер не запустился:\n" + Path(folder, "log.txt").read_text("utf-8", "replace")[-2000:])


def calls(folder):
    f = Path(folder, "calls.txt")
    return len(f.read_text()) if f.exists() else 0


def req(port, ini, method, path, body=None, ctype=None, timeout=20):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    h = {"X-Telegram-Init-Data": ini}
    if ctype:
        h["Content-Type"] = ctype
    c.request(method, path, body, h)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        return r.status, json.loads(raw)
    except ValueError:
        return r.status, raw.decode("utf-8", "replace")


def form(data):
    b = "bnd7x"
    return (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="v.webm"\r\n'
            f"Content-Type: audio/webm\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode(), f"multipart/form-data; boundary={b}"


def send(port, ini, cid=None, data=AUDIO, **kw):
    body, ct = form(data)
    return req(port, ini, "POST", "/api/transcribe" + (f"?id={cid}" if cid else ""), body, ct, **kw)


def wait(port, ini, cid, sec=15):
    end = time.time() + sec
    while time.time() < end:
        st, r = req(port, ini, "GET", f"/api/dictation/{cid}")
        if st != 200 or r["state"] != "busy":
            return st, r
        time.sleep(0.15)
    return 0, {}


def main():
    folder = tempfile.mkdtemp()
    port = free_port()
    p = start_fake(port, folder)
    a, b, e = init(5001), init(5002), init(5003)
    try:
        # обрыв соединения: отправили звук и сразу закрыли сокет, ответа не читали
        body, ct = form(AUDIO)
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("POST", "/api/transcribe?id=voice-aaaa1", body, {"X-Telegram-Init-Data": a, "Content-Type": ct})
        time.sleep(0.3)
        c.close()
        st, r = send(port, a, "voice-aaaa1")
        ok(st == 200 and r["state"] == "busy", "повтор во время расшифровки присоединяется к той же")
        st, r = req(port, b, "GET", "/api/dictation/voice-aaaa1")
        ok(st == 404, "чужой пользователь не видит диктовку")
        req(port, b, "DELETE", "/api/dictation/voice-aaaa1")
        st, r = wait(port, a, "voice-aaaa1")
        ok(st == 200 and r["state"] == "done" and r["text"] == TEXT, "после обрыва соединения текст готов, чужое удаление не сработало")
        st, r = send(port, a, "voice-aaaa1")
        ok(r.get("text") == TEXT and calls(folder) == 1, "тот же id не запускает вторую расшифровку")
        st, r = req(port, b, "GET", "/api/dictation/voice-aaaa1")
        ok(st == 404 and TEXT not in str(r), "готовый текст чужому не отдаётся")
        st, r = req(port, "", "GET", "/api/dictation/voice-aaaa1")
        ok(st == 404 and TEXT not in str(r), "без подписи Telegram готовый текст не отдаётся")
        ok(req(port, a, "DELETE", "/api/dictation/voice-aaaa1")[0] == 200
           and req(port, a, "GET", "/api/dictation/voice-aaaa1")[0] == 404, "после подтверждения текст удалён")

        # неудача и повтор; плохой id; большой файл; без id
        send(port, a, "voice-bad01", b"BAD")
        ok(wait(port, a, "voice-bad01")[1].get("state") == "fail", "нераспознанное — fail")
        n = calls(folder)
        send(port, a, "voice-bad01")
        ok(wait(port, a, "voice-bad01")[1].get("text") == TEXT and calls(folder) == n + 1, "после fail тот же id можно повторить")
        ok(send(port, a, "../x")[0] == 400, "плохой id — 400")
        ok(send(port, a, "voice-big01", b"0" * (15 * 1024 * 1024 + 1))[0] == 413, "больше 15 МБ — 413")
        st, r = send(port, a)
        ok(st == 200 and r["text"] == TEXT, "старая страница без id получает текст в ответе")

        # пределы
        sts = [send(port, b, f"voice-lim{i}")[0] for i in range(4)]
        ok(sts == [200, 200, 200, 429], f"не больше 3 ждущих на человека: {sts}")
        ok(send(port, a, "voice-other1")[0] == 200, "очередь одного не мешает другому")

        # «Удалить всё» забывает диктовки
        n = calls(folder)
        ok(req(port, b, "DELETE", "/api/me")[0] == 200 and req(port, b, "GET", "/api/dictation/voice-lim0")[0] == 404,
           "«Удалить всё» стирает диктовки")
        ok(wait(port, a, "voice-other1")[1].get("text") == TEXT, "чужая диктовка после этого готова")
        ok(calls(folder) - n <= 2, "отменённые из очереди не расшифровывались")

        # E2E: в журнале и на диске нет ни текста, ни звука
        import sqlite3
        cn = sqlite3.connect(os.path.join(folder, "t.db"))
        print("  таблицы:", len(cn.execute("select name from sqlite_master").fetchall()))
        cn.close()
        send(port, e, "voice-e2e01")
        ok(wait(port, e, "voice-e2e01")[1].get("text") == TEXT, "текст для проверки диска готов и ждёт в памяти")
        leaks = []
        for f in Path(folder).rglob("*"):
            if f.is_file():
                raw = f.read_bytes()
                if TEXT.encode() in raw or b"AUDIO-MARKER" in raw or TEXT.encode("cp1251") in raw:
                    leaks.append(f.name)
        ok(not leaks, f"нет открытого текста и звука в базе и журнале: {leaks}")

        # перезапуск сервера: результата нет → телефон присылает звук заново
        p.kill(); p.wait()
        p = start_fake(port, folder, slow=0.2, ttl=1)
        ok(req(port, e, "GET", "/api/dictation/voice-e2e01")[0] == 404, "после перезапуска — 404")
        ok(send(port, e, "voice-e2e01")[0] == 200 and wait(port, e, "voice-e2e01")[1].get("text") == TEXT,
           "повторная отправка после перезапуска даёт текст")
        time.sleep(1.3)
        ok(req(port, e, "GET", "/api/dictation/voice-e2e01")[0] == 404, "по истечении срока текст удалён")
    finally:
        p.kill(); p.wait()
    print("\nИТОГ:", "ОК" if not fails else f"{len(fails)} ошибок: {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
