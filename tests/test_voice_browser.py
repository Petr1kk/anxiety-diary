"""Голосовое и черновики в браузере на размере телефона.

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_voice_browser.py
Подменены: микрофон (фальшивое устройство Chromium, но MediaRecorder и IndexedDB настоящие), whisper и Telegram.WebApp.

Проверяет: запись → закрыли страницу → открыли → текст на месте один раз; обрыв посреди записи; перезапуск сервера;
текст попадает в свою запись; отказ; чужой аккаунт; «Удалить всё»; черновик правки, слияние и плашка на главной.
"""
import json
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

from test_voice_keep import ROOT, TEXT, calls, init, ok, fails, req, start_fake
from ui_check import free_port, tg_stub

IDB = """() => new Promise(r => {const q = indexedDB.open('ad_voice');
  q.onsuccess = () => {const d = q.result; if (!d.objectStoreNames.contains('v')) {d.close(); return r([0, 0])}
    const t = d.transaction(['v', 'c']), a = t.objectStore('v').count(), b = t.objectStore('c').count();
    t.oncomplete = () => {d.close(); r([a.result, b.result])}}; q.onerror = () => r([-1, -1])})"""


def main():
    folder = tempfile.mkdtemp()
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    srv = start_fake(port, folder, slow=3)
    A, B = 5001, 5002
    errs = []

    def put(uid, eid, ts=0, **kw):
        body = {"ts": ts or int(time.time() * 1000) - 7200_000, "level": 5, "note": "", "open": False, **kw}
        st, r = req(port, init(uid), "PUT", f"/api/entries/{eid}", json.dumps(body), "application/json")
        assert st == 200, (st, r)

    def ents(uid):
        r = req(port, init(uid), "GET", "/api/state")[1]
        return {e["id"]: e for e in r["entries"]}

    with sync_playwright() as pw:
        br = pw.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])

        def ctx_new():
            c = br.new_context(viewport={"width": 393, "height": 851}, is_mobile=True, has_touch=True, permissions=["microphone"])
            c.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
            c.add_init_script("try{localStorage.setItem('lang','ru')}catch(e){}")
            return c

        def page(c, uid):
            pg = c.new_page()
            pg.set_default_timeout(15000)
            pg.on("pageerror", lambda ex: errs.append(str(ex)))
            pg.add_init_script(tg_stub(init(uid), "dark"))
            pg.goto(base + "/")
            pg.wait_for_function("window.__app && __app.online")
            pg.wait_for_timeout(400)
            return pg

        def record(pg, sec=1.6, stop=True, st="#recBusy"):
            """нажать «Надиктовать» уже нажато — записать и остановить"""
            pg.wait_for_selector("#recM.on")
            pg.click("#recBtn")
            pg.wait_for_selector("#recBtn.on")
            pg.wait_for_timeout(int(sec * 1000))
            if stop:
                pg.click("#recDone")
                pg.wait_for_selector(st, state="visible")

        dictate = "document.querySelector('[data-dict]').click()"
        note = "document.getElementById('note').value"
        idle = "() => document.getElementById('recP').hidden || document.getElementById('recP').classList.contains('ok')"

        def until(f, sec=15):
            end = time.time() + sec
            while time.time() < end:
                if f():
                    return True
                time.sleep(0.4)
            return False

        c = ctx_new()
        print("Запись → закрыли → открыли")
        pg = page(c, A)
        pg.evaluate("go('rec')")
        pg.evaluate("const n=document.getElementById('note');n.value='уже набрано';n.dispatchEvent(new Event('input',{bubbles:true}))")
        pg.evaluate(dictate)
        record(pg)
        pg.click("#recNo")   # «Свернуть»
        pg.wait_for_selector("#recP", state="visible")
        geo = pg.evaluate("""() => {const p=recP.getBoundingClientRect(),c=clearB.getBoundingClientRect();
            return {pos:getComputedStyle(recP).position,par:recP.parentNode.id,above:p.bottom<=c.top+1}}""")
        ok(geo == {"pos": "static", "par": "recSlot", "above": True}, f"в форме плашка стоит над «очистить форму» ({geo})")
        ok(pg.evaluate(IDB)[1] > 0, "звук лежит на телефоне, пока идёт расшифровка")
        pg.evaluate("go('hist')")
        ok(pg.evaluate("recP.parentNode.id==='hdSlot' && recP.getBoundingClientRect().height<60"), "на другом экране — полоска под шапкой")
        until(lambda: calls(folder) == 1)
        pg.close()
        time.sleep(3.2)      # сервер закончил без телефона
        pg = page(c, A)
        pg.wait_for_function(f"{note}.includes({json.dumps(TEXT)})")
        v = pg.evaluate(note)
        ok(v.startswith("уже набрано\n") and v.count(TEXT) == 1, f"текст сам появился, набранное цело ({v!r})")
        ok(calls(folder) == 1, "расшифровка была одна")
        pg.wait_for_timeout(600)
        ok(pg.evaluate(IDB) == [0, 0], "звук с телефона удалён")
        pg.close()
        pg = page(c, A)
        pg.wait_for_timeout(1200)
        ok(pg.evaluate(note).count(TEXT) == 1, "после ещё одного открытия текст по-прежнему один раз")
        ok("Есть незаконченная запись" in pg.inner_text("#drB"), "на главной плашка «Есть незаконченная запись»")
        pg.screenshot(path=str(ROOT / "tests/out/voice_home.png"))
        pg.click("#drB button")
        ok(pg.evaluate("__app.cur") == "rec", "плашка открывает форму")

        print("Обрыв посреди записи")
        pg.evaluate(dictate)
        record(pg, 2.6, stop=False)
        pg.close()
        pg = page(c, A)
        pg.wait_for_function(f"{note}.split({json.dumps(TEXT)}).length===3")
        ok(calls(folder) == 2, "наговорённое до обрыва расшифровано")
        pg.wait_for_function(idle)
        pg.wait_for_timeout(2600)

        print("Отказ")
        n = calls(folder)
        pg.evaluate("go('rec')")
        pg.evaluate(dictate)
        record(pg, 1.3, stop=False)
        pg.click("#recNo")
        pg.wait_for_timeout(700)
        ok(pg.evaluate(IDB) == [0, 0] and calls(folder) == n, "«Отмена» во время записи удаляет звук, на сервер ничего не ушло")

        print("Сервер перезапустился")
        pg.evaluate(dictate)
        record(pg, 1.3)
        until(lambda: calls(folder) == n + 1)
        srv.kill()
        srv.wait()
        pg.click("#recNo")
        pg.route("**/api/**", lambda r: r.abort())
        pg.close()
        srv = start_fake(port, folder, slow=1)
        pg = page(c, A)
        pg.wait_for_function(f"{note}.split({json.dumps(TEXT)}).length===4")
        ok(calls(folder) == n + 2, "телефон прислал звук заново, текст добавлен один раз")
        pg.wait_for_function(idle)
        pg.wait_for_timeout(2600)

        print("Ошибка и «Повторить»")
        pg.route("**/api/transcribe*", lambda r: r.abort())
        pg.evaluate("go('rec')")
        pg.evaluate(dictate)
        record(pg, 1.3, st="#recRetry")
        pg.click("#recNo")
        ok(pg.is_visible("#recPR") and pg.evaluate("recP.parentNode.id") == "recSlot", "в форме видна ошибка и «Повторить»")
        pg.evaluate("go('home')")
        ok(pg.is_visible("#recPR") and pg.evaluate("recP.parentNode.id") == "hdSlot", "и под шапкой тоже")
        pg.screenshot(path=str(ROOT / "tests/out/voice_err.png"))
        pg.click("#recPX")
        ok(pg.is_visible("#recP") and pg.evaluate(IDB)[0] == 1, "один × запись не удаляет, просит подтвердить")
        pg.unroute("**/api/transcribe*")
        pg.click("#recPR")
        pg.wait_for_function(f"{note}.split({json.dumps(TEXT)}).length===5")
        ok(True, "«Повторить» под шапкой сработало")
        pg.wait_for_timeout(2600)
        pg.evaluate("go('rec')")
        pg.click("#clearB")
        ok(pg.evaluate(note) == "" and not pg.evaluate("localStorage.ad_draft") and pg.evaluate("drB.hidden"), "«очистить форму» убирает черновик и плашку")

        print("Текст идёт в свою запись")
        put(A, "e1", note="первая")
        put(A, "e2", note="вторая")
        put(A, "o1", open=True, log=[])
        pg.reload()
        pg.wait_for_function("window.__app && __app.online && __app.entries.length>=3")
        edit = "id => {go('hist');document.querySelector(`[data-id=\"${id}\"] [data-a=edit]`).click()}"
        pg.evaluate(edit, "e1")
        ok(pg.evaluate(note) == "первая", "правка e1 открыта")
        pg.evaluate(dictate)
        record(pg, 1.3)
        pg.click("#recNo")
        pg.evaluate(edit, "e2")
        until(lambda: TEXT in ents(A)["e1"].get("note", ""))
        x = ents(A)
        ok(x["e1"]["note"].startswith("первая\n") and x["e1"]["note"].count(TEXT) == 1, "открыта другая запись — текст ушёл в e1")
        ok(pg.evaluate(note) == "вторая" and x["e2"]["note"] == "вторая" and x["e1"]["level"] == 5, "e2 не тронута")
        pg.wait_for_timeout(2700)
        pg.evaluate("go('home')")
        pg.evaluate("__openEvent('o1')")
        pg.click('#evK [data-k="voice"]')
        record(pg, 1.3)
        pg.click("#recNo")
        ok(pg.evaluate("evt.contains(recP) && !recP.hidden"), "в окне события плашка внутри окна")
        pg.close()
        pg = page(c, A)
        until(lambda: any(TEXT in str(y) for y in ents(A)["o1"].get("log", [])))
        L = [y for y in ents(A)["o1"].get("log", []) if y.get("k") == "voice"]
        ok(len(L) == 1 and L[0]["v"] == TEXT, "голос события после закрытия — в журнале события, один раз")
        pg.wait_for_timeout(2700)

        print("Новую запись сохранили, пока шла расшифровка")
        old = set(ents(A))
        pg.evaluate("go('rec')")
        pg.evaluate("const n=document.getElementById('note');n.value='новая';n.dispatchEvent(new Event('input',{bubbles:true}))")
        pg.evaluate(dictate)
        record(pg, 1.3)
        pg.click("#recNo")
        pg.evaluate("document.getElementById('saveB').click()")
        until(lambda: any(TEXT in ents(A)[k].get("note", "") for k in set(ents(A)) - old))
        nw = [ents(A)[k] for k in set(ents(A)) - old]
        ok(len(nw) == 1 and nw[0]["note"].startswith("новая\n") and nw[0]["note"].count(TEXT) == 1, "текст дописан в сохранённую запись")
        ok(pg.evaluate(note) == "", "новая форма осталась пустой")
        pg.wait_for_timeout(2700)

        print("Черновик правки")
        typ = "t => {const n=document.getElementById('note');n.value=t;n.dispatchEvent(new Event('input',{bubbles:true}))}"
        pg.evaluate("go('rec')")
        pg.evaluate(typ, "черновик новой")
        pg.evaluate(edit, "e2")
        pg.evaluate(typ, "вторая, правлю")
        pg.wait_for_timeout(900)
        pg.close()
        pg = page(c, A)
        t = pg.inner_text("#drB")
        ok(pg.locator("#drB button").count() == 2 and "Новая запись" in t and "Правка записи от" in t, f"на главной обе плашки ({t!r})")
        ok(pg.evaluate(note) == "черновик новой", "в форме черновик новой записи, не правка")
        put(A, "e2", note="вторая", level=8, ts=ents(A)["e2"]["ts"])   # запись поменяли с другого телефона
        pg.reload()
        pg.wait_for_function("window.__app && __app.online && __app.entries.length>=3")
        pg.click('#drB [data-dr="e2"]')
        ok(pg.evaluate(note) == "вторая, правлю", "правка вернулась")
        pg.evaluate("document.getElementById('saveB').click()")
        until(lambda: ents(A)["e2"]["note"] == "вторая, правлю")
        e2 = ents(A)["e2"]
        ok(e2["note"] == "вторая, правлю" and e2["level"] == 8, f"свежая версия не затёрта: уровень 8 остался ({e2['level']})")
        pg.wait_for_timeout(500)
        ok(pg.evaluate(note) == "черновик новой" and not pg.evaluate("localStorage.ad_edits"), "после сохранения правки черновик новой на месте")
        pg.evaluate(edit, "e2")
        pg.evaluate(typ, "лишнее")
        pg.click("#clearB")
        ok(pg.evaluate(note) == "черновик новой" and pg.locator("#drB button").count() == 1, "«очистить форму» в правке отменяет только правку")
        pg.evaluate(edit, "e1")
        pg.wait_for_timeout(800)
        pg.evaluate("go('home')")
        ok(not pg.evaluate("localStorage.ad_edits"), "открыли правку и ничего не меняли — черновика нет")

        print("Чужой аккаунт и «Удалить всё»")
        pg.route("**/api/transcribe*", lambda r: r.abort())
        pg.evaluate("go('rec')")
        pg.evaluate(dictate)
        record(pg, 1.3, st="#recRetry")
        pg.close()
        n = calls(folder)
        pb = page(c, B)
        pb.wait_for_timeout(1500)
        ok(pb.evaluate("recP.hidden") and calls(folder) == n and pb.evaluate(IDB)[0] == 1, "другой аккаунт на этом телефоне чужой звук не видит и не отправляет")
        pb.close()
        pg = c.new_page()
        pg.on("pageerror", lambda ex: errs.append(str(ex)))
        pg.route("**/api/transcribe*", lambda r: r.abort())
        pg.route("**/api/dictation/*", lambda r: r.abort())
        pg.add_init_script(tg_stub(init(A), "dark"))
        pg.goto(base + "/")
        pg.wait_for_function("window.__app && __app.online")
        pg.evaluate(edit, "e1")
        pg.evaluate(typ, "правка перед удалением")
        pg.evaluate("go('set');document.getElementById('wipeB').click()")
        pg.evaluate("document.getElementById('wipeB').click()")
        pg.wait_for_timeout(1500)
        ok(pg.evaluate(IDB) == [0, 0], "«Удалить всё» убирает звук с телефона")
        ok(pg.evaluate("!localStorage.ad_draft && !localStorage.ad_edits && drB.hidden"), "и оба вида черновиков")
        ok(not errs, f"ошибок JS нет {errs[:3]}")
        br.close()
    srv.kill()
    print("\nИТОГ:", "ОК" if not fails else f"Проблем: {len(fails)}")
    for f in fails:
        print(" -", f)
    return 1 if fails else 0


if __name__ == "__main__":
    (ROOT / "tests/out").mkdir(exist_ok=True)
    sys.exit(main())
