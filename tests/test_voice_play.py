"""Звук, надиктованный в приложении, хранится у записи и играет в дневнике.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_voice_play.py [api|web|e2e]
Без аргумента — все три части одновременно. Whisper подменён (см. test_voice_keep), микрофон — фальшивое устройство Chromium.

api: шифрование на диске, чужой доступ, повтор и обрыв загрузки, лимит, корзина, окончательное удаление, уборка,
     ссылка и «специалист» без звука, удаление аккаунта.
web: 360 px — надиктовал, связь пропала, закрыл, открыл, сохранил, ▶ (currentTime растёт), перемотка, один плеер,
     событие, правка, удаление звука, ошибки, русский и украинский, обе темы.
e2e: переход с обрывом перешифровки, на сервере только шифротекст, проигрывание, диктовка после перехода.
"""
import io
import json
import math
import os
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import free_port, tg_stub  # noqa: E402
from test_e2e import ok, fails, MK, ADMIN, SS_STUB, py_unwrap  # noqa: E402
from test_voice_keep import TEXT, init, req, start_fake  # noqa: E402

A, B = 7001, 7002
OUT = ROOT / "tests/out"
CT = "application/octet-stream"


def tone(sec=4, rate=8000):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i * .35))) for i in range(sec * rate)))
    return b.getvalue()


class Srv:
    def __init__(self, slow=0.5):
        self.dir, self.port = tempfile.mkdtemp(), free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.p = start_fake(self.port, self.dir, slow=slow)

    def files(self):
        return [f for f in Path(self.dir, "voice").rglob("*") if f.is_file()]

    def sql(self, q, *a):
        c = sqlite3.connect(Path(self.dir, "t.db"), timeout=10)
        try:
            r = c.execute(q, a).fetchall()
            c.commit()
            return r
        finally:
            c.close()

    def r(self, uid, method, path, body=None, ctype=None):
        if isinstance(body, dict):
            body, ctype = json.dumps(body), "application/json"
        return req(self.port, init(uid), method, path, body, ctype)

    def entry(self, uid, eid, **kw):
        st, r = self.r(uid, "PUT", f"/api/entries/{eid}", {"ts": int(time.time() * 1000) - 3600_000, "level": 5, "note": "текст " + eid, "open": False, **kw})
        assert st == 200, (st, r)

    def put(self, uid, vid, eid, data, mime="audio/webm", extra=""):
        return self.r(uid, "PUT", f"/api/audio/{vid}?eid={eid}&dur=4&at=1766400000000&mime={mime}&fmt=1{extra}", data, CT)

    def raw(self, uid, vid):
        rq = urllib.request.Request(f"{self.base}/api/audio/{vid}", headers={"X-Telegram-Init-Data": init(uid)})
        try:
            with urllib.request.urlopen(rq, timeout=10) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def audio(self, uid):
        return {x["id"]: x for x in self.r(uid, "GET", "/api/state")[1]["audio"]}


def part_api():
    os.environ["VOICE_USER_MB"] = "1"
    s = Srv()
    snd = b"ZVUK-MARKER-" * 5000
    try:
        s.entry(A, "e1")
        before = s.r(A, "GET", "/api/state")[1]["entries"]
        ok(s.put(A, "voice0001", "e1", snd)[0] == 200, "звук сохранён")
        ok(s.r(A, "GET", "/api/state")[1]["entries"] == before, "сама запись не изменилась")
        st, b, h = s.raw(A, "voice0001")
        ok(st == 200 and b == snd and h["Cache-Control"] == "no-store", "владелец получает тот же звук, без кэша")
        f = s.files()
        ok(len(f) == 1 and b"ZVUK-MARKER" not in f[0].read_bytes(), "на диске один файл, в нём шифротекст")
        db = b"".join(p.read_bytes() for p in Path(s.dir).glob("t.db*"))
        ok(b"ZVUK-MARKER" not in db and len(db) < 2_000_000, "в базе звука нет")
        ok(s.put(A, "voice0001", "e1", snd)[0] == 200 and len(s.files()) == 1, "повтор с тем же id — без второго файла")

        x, y = s.raw(B, "voice0001"), s.raw(B, "voice9999")
        ok(x[0] == y[0] == 404 and x[1] == y[1], "чужой и несуществующий id — одинаковый ответ 404")
        ok(s.r(B, "DELETE", "/api/audio/voice0001")[0] == 404 and s.raw(A, "voice0001")[0] == 200, "чужой удалить не может")
        ok(s.put(B, "voice0001", "e1", b"B" * 500)[0] == 200 and s.raw(A, "voice0001")[1] == snd, "тот же id у другого человека — отдельный звук")
        rq = urllib.request.Request(s.base + "/api/audio/voice0001")
        try:
            st = urllib.request.urlopen(rq, timeout=10).status
        except urllib.error.HTTPError as e:
            st = e.code
        ok(st == 404, f"без подписи Telegram — тоже 404 ({st})")

        ok(s.put(A, "bad", "e1", snd)[0] == 400 and s.put(A, "voice0002", "../x", snd)[0] == 400
           and s.put(A, "voice0002", "e1", snd, "text/html")[0] == 400 and s.put(A, "voice0002", "e1", b"x")[0] == 400, "мусор — 400")
        ok(s.put(A, "voice0002", "e1", b"\x02" + snd, extra="&re=1")[0] == 404, "перешифровка удалённого звука его не воскрешает")
        st, r = s.r(A, "PUT", "/api/audio/voice0002?eid=e1&mime=audio/webm&fmt=2", b"\x02" + snd, CT)
        ok(st == 409 and r["error"] == "format", "шифротекст телефона до перехода не принимается")

        c = socket.create_connection(("127.0.0.1", s.port))   # обрыв посреди загрузки
        c.sendall((f"PUT /api/audio/voice0002?eid=e1&mime=audio/webm&fmt=1 HTTP/1.1\r\nHost: x\r\nX-Telegram-Init-Data: {init(A)}\r\n"
                   f"Content-Type: {CT}\r\nContent-Length: {len(snd)}\r\n\r\n").encode() + snd[:9000])
        time.sleep(.5)
        c.close()
        time.sleep(.5)
        ok("voice0002" not in s.audio(A) and len(s.files()) == 2, "обрыв загрузки: ни строки, ни файла")
        ok(s.put(A, "voice0002", "e1", snd)[0] == 200 and s.raw(A, "voice0002")[1] == snd, "повтор после обрыва проходит")

        st, r = s.put(A, "voice0003", "e1", b"z" * 1_000_000)
        ok(st == 413 and r == {"error": "full", "max_mb": 1} and len(s.files()) == 3, "общий лимит: понятный отказ, лишнего файла нет")
        s.entry(A, "e1", note="дописал")
        ok(len(s.audio(A)) == 2, "запись сохраняется и при полном месте; повторное сохранение звук не трогает")
        st, r = s.put(A, "voice0003", "e1", b"z" * (15 * 1024 * 1024 + 100))
        ok(st == 413 and r["error"] == "too_big", "файл больше 15 МБ — отказ")

        r = s.r(A, "POST", "/api/shares", {"days": 30, "expires_days": 30, "print": True})[1]
        page = urllib.request.urlopen(r["url"], timeout=10).read().decode()
        ok("дописал" in page and "voice0001" not in page and "audio/" not in page, "по ссылке специалисту: запись есть, о звуке ни слова")

        s.r(A, "DELETE", "/api/entries/e1")
        ok(s.raw(A, "voice0001")[0] == 200, "запись в корзине — звук цел")
        s.r(A, "POST", "/api/trash/e1/restore")
        ok({x["eid"] for x in s.audio(A).values()} == {"e1"} and s.raw(A, "voice0002")[1] == snd, "восстановили — звук на месте")
        ok(s.r(A, "DELETE", "/api/audio/voice0002")[0] == 200 and s.raw(A, "voice0002")[0] == 404 and len(s.files()) == 2, "«Удалить звук» стирает и файл")
        ok(any(e["id"] == "e1" and e["note"] == "дописал" for e in s.r(A, "GET", "/api/state")[1]["entries"]), "текст при этом остаётся")
        s.r(A, "DELETE", "/api/entries/e1"), s.r(A, "DELETE", "/api/trash/e1")
        ok(not s.audio(A) and s.raw(A, "voice0001")[0] == 404 and len(s.files()) == 1, "удалили запись навсегда — звука нет ни в базе, ни на диске")

        # уборка: прямо методами базы, на той же папке
        from db import DB
        for e in ("live", "tr", "old"):
            s.entry(A, e)
        for i, e in enumerate(("live", "tr", "old", "draftnew", "draftold", "draftkept")):
            assert s.put(A, f"clean{i:04}", e, b"q" * 5000)[0] == 200
        s.r(A, "DELETE", "/api/entries/tr"), s.r(A, "DELETE", "/api/entries/old")
        s.sql("UPDATE voice SET seen=seen-40*86400 WHERE id LIKE 'clean%' AND eid!='draftnew'")
        ok(s.r(A, "POST", "/api/audio-keep/draftkept")[1]["n"] == 1, "телефон продлил звук живого черновика")
        ok(s.r(B, "POST", "/api/audio-keep/draftold")[1]["n"] == 0, "чужой черновик продлить нельзя")
        d = DB(str(Path(s.dir, "t.db")), MK)
        orphan = Path(s.dir, "voice", "ab", "ab" + "0" * 30)
        orphan.parent.mkdir(exist_ok=True)
        orphan.write_bytes(b"1" * 99)
        os.utime(orphan, (time.time() - 3 * 86400,) * 2)
        n = d.voice_clean()
        left = {x["eid"] for x in s.audio(A).values()}
        ok(n == 1 and left == {"live", "tr", "old", "draftnew", "draftkept"}, f"уборка стёрла только брошенный черновик ({n}, {sorted(left)})")
        ok(not orphan.exists() and orphan.with_suffix(".orph").exists(), "файл без строки сначала помечен, а не стёрт")
        os.utime(orphan.with_suffix(".orph"), (time.time() - 40 * 86400,) * 2)
        d.voice_clean()
        ok(not orphan.with_suffix(".orph").exists() and len(s.files()) == 6, "через месяц стёрт, остальные файлы целы")
        s.sql("UPDATE entries SET deleted_at=deleted_at-31*86400 WHERE id='old'")
        d.purge_trash()
        ok({x["eid"] for x in s.audio(A).values()} == {"live", "tr", "draftnew", "draftkept"} and len(s.files()) == 5, "автоочистка корзины уносит и звук")
        s.r(A, "DELETE", "/api/me")
        ok(len(s.files()) == 1 and s.sql("SELECT COUNT(*) FROM voice")[0][0] == 1, "«Удалить всё»: своего звука нет, чужой цел")
        log = Path(s.dir, "log.txt").read_text("utf-8", "replace")
        ok("Traceback" not in log, "в журнале сервера нет ошибок" + log[-600:] * ("Traceback" in log))
    finally:
        s.p.kill()


CT_JS = "window.AU&&AU.src?AU.currentTime:0"
# сам звук приложения — чтобы видеть currentTime; больше одного Audio приложение заводить не должно
AUDIO_SPY = "(()=>{const O=window.Audio;window.AUN=0;window.Audio=function(){AUN++;return window.AU=new O()}})()"
OPEN_NOTE = "document.querySelector('details.sec[data-k=note]').open=true"
GROW = "(async()=>{const a=AU.currentTime;await new Promise(r=>setTimeout(r,900));return[a,AU.currentTime,AU.paused]})()"


class Web:
    def __init__(self, s):
        from playwright.sync_api import sync_playwright
        self.s, self.errs, self.pw = s, [], sync_playwright().start()
        self.br = self.pw.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])

    def ctx(self, lang="ru"):
        c = self.br.new_context(viewport={"width": 360, "height": 800}, is_mobile=True, has_touch=True, permissions=["microphone"])
        c.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
        c.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
        return c

    def page(self, c, uid, theme="dark", wait=True, ss=False):
        pg = c.new_page()
        pg.set_default_timeout(15000)
        pg.on("pageerror", lambda ex: self.errs.append(str(ex)))
        pg.add_init_script(tg_stub(init(uid), theme))
        pg.add_init_script(AUDIO_SPY)
        if ss:
            pg.add_init_script(SS_STUB)
        pg.goto(self.s.base + "/")
        if wait:
            pg.wait_for_function("window.__app && __app.online")
            pg.wait_for_timeout(300)
        return pg

    def record(self, pg, sec):
        pg.wait_for_selector("#recM.on")
        pg.click("#recBtn")
        pg.wait_for_selector("#recBtn.on")
        pg.wait_for_timeout(int(sec * 1000))
        pg.click("#recDone")
        pg.wait_for_selector("#recBusy", state="visible")
        pg.click("#recNo")

    def until(self, pg, f, what, sec=15):
        end = time.time() + sec
        while not f():
            assert time.time() < end, "не дождались: " + what
            pg.wait_for_timeout(250)

    def close(self):
        self.br.close()
        self.pw.stop()


DICT = "document.querySelector('[data-dict]').click()"
IDB_N = """() => new Promise(r=>{const q=indexedDB.open('ad_voice');q.onsuccess=()=>{const d=q.result,t=d.transaction(['v','c']),
  a=t.objectStore('v').count(),b=t.objectStore('c').count();t.oncomplete=()=>{d.close();r(a.result+b.result)}}})"""


def part_web():
    s = Srv()
    w = Web(s)
    try:
        s.entry(A, "old1")
        s.entry(A, "open1", open=True, log=[])
        c = w.ctx()
        pg = w.page(c, A)
        print("Надиктовал без связи со складом звука → закрыл → открыл")
        pg.route("**/api/audio/**", lambda r: r.abort())
        pg.evaluate("go('rec')")
        pg.evaluate(DICT)
        w.record(pg, 5.3)
        pg.wait_for_function(f"document.getElementById('note').value.includes({json.dumps(TEXT)})")
        pg.evaluate(OPEN_NOTE)
        pg.wait_for_selector("#vList .aud")
        ok("сохраняется" in pg.inner_text("#vList .aud"), "звук виден в форме сразу, с пометкой «сохраняется…»")
        ok(not s.audio(A) and pg.evaluate(IDB_N) > 0, "на сервер не ушёл — лежит на телефоне")
        pg.click("#vList [data-ap]")
        pg.wait_for_function(CT_JS + ">0.4")
        ok(True, "и уже играет с телефона")
        pg.close()
        pg = w.page(c, A)
        w.until(pg, lambda: s.audio(A) and pg.evaluate(IDB_N) == 0, "догрузка")
        ok(len(s.audio(A)) == 1 and pg.evaluate(IDB_N) == 0, "после открытия догрузился сам, местная копия удалена")
        pg.evaluate("go('rec')")
        pg.evaluate(OPEN_NOTE)
        ok("сохраняется" not in pg.inner_text("#vList .aud"), "пометка пропала")
        pg.evaluate("document.getElementById('saveB').click()")
        pg.wait_for_function("__app.entries.length>=3 && !document.querySelector('#vList .aud')")
        rec = [e for e in s.r(A, "GET", "/api/state")[1]["entries"] if TEXT in e.get("note", "")]
        ok(len(rec) == 1 and list(s.audio(A).values())[0]["eid"] == rec[0]["id"], "сохранили — звук привязан к этой записи")
        eid = rec[0]["id"]

        print("Плеер в дневнике")
        pg.close()
        pg = w.page(c, A)
        pg.evaluate("go('hist')")
        art = f'[data-id="{eid}"]'
        pg.evaluate("q=>{const a=document.querySelector(q);a.querySelector('.aud').scrollIntoView({block:'center'})}", art)
        pg.click(art + " [data-ap]")
        pg.wait_for_function(CT_JS + ">0.2")
        a, b, paused = pg.evaluate(GROW)
        ok(b > a + .4 and not paused, f"звук играет: {a:.2f} → {b:.2f} с")
        ok(pg.get_attribute(art + " [data-ap]", "aria-label") == "Пауза", "кнопка стала паузой")
        ok(pg.evaluate("q=>{const a=document.querySelector(q),r=a.querySelector('.aud').getBoundingClientRect(),b=a.querySelector('.badge').getBoundingClientRect(),n=a.querySelector('.amid .note');return r.width>250&&r.top>=b.bottom&&n.getBoundingClientRect().height<24}", art), "плеер во всю ширину карточки, подпись в одну строку")
        OUT.mkdir(exist_ok=True)
        pg.screenshot(path=str(OUT / "voice_play.png"))
        pg.click(art + " [data-ap]")
        a, b, paused = pg.evaluate(GROW)
        ok(paused and a == b, "пауза останавливает")
        pg.evaluate("q=>{const r=document.querySelector(q+' .aud input');r.value=3;r.dispatchEvent(new Event('input',{bubbles:true}));r.dispatchEvent(new Event('change',{bubbles:true}))}", art)
        pg.wait_for_timeout(1900)
        t = pg.evaluate(CT_JS)
        ok(2.7 <= t <= 3.4, f"перемотка на 3-ю секунду ({t:.2f})")
        pg.click(art + " [data-ap]")
        a, b, paused = pg.evaluate(GROW)
        ok(b > a >= 2.7, f"играет с этого места ({a:.2f} → {b:.2f})")
        ok(pg.evaluate("document.documentElement.scrollWidth<=360"), "вёрстка не шире 360")

        print("Правка старой записи и событие")
        pg.evaluate("document.querySelector('[data-id=old1] [data-a=edit]').click()")
        pg.evaluate(DICT)
        w.record(pg, 2.2)
        w.until(pg, lambda: any(x["eid"] == "old1" for x in s.audio(A).values()), "звук правки")
        ok(pg.locator("#vList .aud").count() == 1, "звук виден в форме правки")
        pg.evaluate("document.getElementById('clearB').click()")
        pg.wait_for_timeout(300)
        ok(pg.locator("#vList .aud").count() == 0, "в форме новой записи чужого звука нет")
        pg.wait_for_timeout(2600)
        pg.evaluate("go('home')")
        pg.evaluate("__openEvent('open1')")
        pg.click('#evK [data-k="voice"]')
        w.record(pg, 2.2)
        w.until(pg, lambda: any(x["eid"] == "open1" for x in s.audio(A).values()), "звук события")
        pg.wait_for_selector("#evAud .aud")
        ok(True, "звук события — в его окне")

        print("Один плеер и удаление")
        pg.click("#evAud [data-ap]")
        pg.wait_for_function(CT_JS + ">0.1")
        mid = [x["id"] for x in s.audio(A).values() if x["eid"] == "open1"][0]
        on = pg.evaluate("[...new Set([...document.querySelectorAll('[data-aud]')].filter(d=>d.querySelector('[data-ap]').textContent==='❚❚').map(d=>d.dataset.aud))]")
        ok(on == [mid] and pg.evaluate("AUN") == 1, "играет только он, плеер один на всё приложение")
        pg.click("#evAud [data-ad]")
        ok(pg.inner_text("#cQ") == "Удалить звук? Текст останется.", "спрашивает подтверждение")
        ok(pg.evaluate("(()=>{const r=cYes.getBoundingClientRect();return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===cYes})()"), "окно подтверждения поверх события")
        pg.click("#cNo")
        ok(len(s.audio(A)) == 3, "«Отмена» ничего не удаляет")
        pg.click("#evAud [data-ad]")
        pg.click("#cYes")
        pg.wait_for_function("!document.querySelector('#evAud .aud')")
        o = [e for e in s.r(A, "GET", "/api/state")[1]["entries"] if e["id"] == "open1"][0]
        ok(len(s.audio(A)) == 2 and TEXT in str(o["log"]), "звук удалён, текст события остался")

        print("Понятные ошибки")
        s.put(A, "badsound01", "old1", b"not a sound at all " * 50)
        gone = [x for x in s.audio(A).values() if x["eid"] == "old1" and x["id"] != "badsound01"][0]["id"]
        pg.close()
        pg = w.page(c, A)
        pg.evaluate("go('hist')")
        pg.click('[data-aud="badsound01"] [data-ap]')
        pg.wait_for_function("document.querySelector('[data-aud=badsound01] .aerr').textContent")
        ok("не умеет играть" in pg.inner_text('[data-aud="badsound01"] .aerr'), "непонятный формат — сообщение, а не тишина")
        s.r(A, "DELETE", "/api/audio/" + gone)
        pg.click(f'[data-aud="{gone}"] [data-ap]')
        pg.wait_for_function("id=>document.querySelector(`[data-aud='${id}'] .aerr`).textContent", arg=gone)
        ok("уже удалили" in pg.inner_text(f'[data-aud="{gone}"] .aerr'), "звук удалили с другого устройства — сообщение")
        c.close()

        print("Украинский, светлая тема Telegram, зимнее оформление")
        c = w.ctx("uk")
        c.add_init_script("try{localStorage.setItem('ad_skin','winter')}catch(e){}")
        pg = w.page(c, A, "light")
        pg.evaluate("go('hist')")
        pg.evaluate("q=>{const a=document.querySelector(q);a.querySelector('.aud').scrollIntoView({block:'center'})}", art)
        t = pg.inner_text(art + " .audl")
        ok("Звук диктування" in t and pg.get_attribute(art + " [data-ap]", "aria-label") == "Слухати", "подписи на украинском")
        ok(pg.evaluate("document.documentElement.scrollWidth<=360"), "вёрстка не шире 360")
        pg.screenshot(path=str(OUT / "voice_play_winter_uk.png"))
        c.close()
        ok(not w.errs, f"ошибок JS нет {w.errs[:3]}")
    finally:
        w.close()
        s.p.kill()


def part_e2e():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    s = Srv()
    w = Web(s)
    snd = tone()
    try:
        s.entry(ADMIN, "e1"), s.entry(ADMIN, "e2")
        for v, e in (("before001", "e1"), ("before002", "e2")):
            assert s.put(ADMIN, v, e, snd, "audio/wav")[0] == 200
        s.r(ADMIN, "DELETE", "/api/entries/e2")   # e2 — в корзине
        c = w.ctx()
        pg = w.page(c, ADMIN, ss=True)
        n = []

        def cut(r):   # первый звук перешифруется, на втором связь пропадает
            if r.request.method == "PUT":
                n.append(1)
                if len(n) > 1:
                    return r.abort()
            r.continue_()
        pg.route("**/api/audio/**", cut)
        pg.click("#e2eGo")
        pg.wait_for_selector("#e2eCode:not([hidden])")
        code = pg.inner_text("#e2eV").replace("-", "").replace("\n", "").strip()
        pg.fill("#e2eChk", code[-4:])
        pg.click("#e2eSaved")
        pg.wait_for_function("!document.querySelector('#e2eM.on')", timeout=60000)
        pg.wait_for_timeout(1200)
        fm = sorted(x["fmt"] for x in s.audio(ADMIN).values())
        ok(fm == [1, 2] and len(s.files()) == 2, f"обрыв посреди перешифровки: оба звука целы ({fm})")
        pg.close()
        pg = w.page(c, ADMIN, ss=True)
        w.until(pg, lambda: all(x["fmt"] == 2 for x in s.audio(ADMIN).values()), "дошифровка", 30)
        ok(all(x["fmt"] == 2 for x in s.audio(ADMIN).values()) and len(s.files()) == 2, "открыл снова — дошифровал всё, и звук записи из корзины")
        u = s.sql("SELECT wrapped_dek, kdf FROM users WHERE e2e=1")[0]
        dek = py_unwrap(code, u[0], json.loads(u[1]))
        for v in ("before001", "before002"):
            st, b, h = s.raw(ADMIN, v)
            ok(b[0] == 2 and snd[44:400] not in b and h["X-Audio-Fmt"] == "2", f"{v}: сервер отдаёт только шифротекст")
            ok(AESGCM(dek).decrypt(b[1:13], b[13:], f"ad2|voice|{v}".encode()) == snd, f"{v}: ключом телефона открывается без потерь")
        x, y = s.raw(ADMIN, "before001")[1], s.raw(ADMIN, "before002")[1]
        try:
            AESGCM(dek).decrypt(x[1:13], x[13:], b"ad2|voice|before002")
            swapped = True
        except Exception:
            swapped = False
        ok(not swapped and x[1:13] != y[1:13], "подменить один звук другим нельзя, nonce разные")
        ok(s.put(ADMIN, "plain0001", "e1", snd)[0] == 409, "открытый звук от перешедшего не принимается")

        pg.evaluate("go('hist')")
        pg.click("[data-id=e1] [data-ap]")
        pg.wait_for_function(CT_JS + ">0.2")
        a, b, _ = pg.evaluate(GROW)
        ok(b > a + .4, f"старый звук играет после перехода ({a:.2f} → {b:.2f})")
        pg.evaluate("go('rec')")
        pg.evaluate(DICT)
        w.record(pg, 3.2)
        w.until(pg, lambda: len(s.audio(ADMIN)) == 3, "новая диктовка")
        pg.evaluate("document.getElementById('saveB').click()")
        pg.wait_for_function("!document.querySelector('#vList .aud')")
        v = [i for i in s.audio(ADMIN) if not i.startswith("before")][0]
        m = s.audio(ADMIN)[v]
        d = AESGCM(dek).decrypt(s.raw(ADMIN, v)[1][1:13], s.raw(ADMIN, v)[1][13:], f"ad2|voice|{v}".encode())
        ok(m["fmt"] == 2 and d[:4] == b"\x1aE\xdf\xa3", "новая диктовка ушла шифротекстом, внутри — webm")
        pg.evaluate("go('hist')")
        q = f"[data-id='{m['eid']}']"
        pg.click(q + " [data-ap]")
        pg.wait_for_function(CT_JS + ">0.2")
        a, b, _ = pg.evaluate(GROW)
        ok(b > a + .4, f"и играет ({a:.2f} → {b:.2f})")
        ok(all(b"\x1aE\xdf\xa3" not in f.read_bytes()[:64] and snd[44:400] not in f.read_bytes() for f in s.files()), "на диске сервера открытого звука нет")
        ok(not w.errs, f"ошибок JS нет {w.errs[:3]}")
    finally:
        w.close()
        s.p.kill()


PARTS = {"api": part_api, "web": part_web, "e2e": part_e2e}

if __name__ == "__main__":
    if len(sys.argv) > 1:
        PARTS[sys.argv[1]]()
        print("\nИТОГ:", "ОК" if not fails else f"Проблем: {len(fails)}: {fails}")
        sys.exit(1 if fails else 0)
    ps = [(k, subprocess.Popen([sys.executable, __file__, k], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)) for k in PARTS]
    bad = 0
    for k, p in ps:
        out = p.communicate()[0].decode("utf-8", "replace")
        print(f"=== {k}\n{out}")
        bad |= p.returncode != 0
    sys.exit(bad)
