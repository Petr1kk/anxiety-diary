"""Проверка макетов «Поговорить потом»: ширина 360 и 390, темы, русский и украинский.
Запуск из корня репозитория: python design/tools/check_talk.py [папка для скриншотов]"""
import functools, http.server, socketserver, sys, threading
from pathlib import Path
from playwright.sync_api import sync_playwright

DESIGN = Path(__file__).resolve().parents[1]
APP = [("home", ""), ("empty", "talk=empty"), ("hist", "go=hist"), ("win", "sheet=talk"), ("win0", "sheet=talk&talk=empty"),
       ("add", "sheet=talk&add=1"), ("draft", "sheet=talk&draft=1"), ("edit", "sheet=talk&edit=t2"), ("from", "sheet=talk&from=e0"), ("dup", "sheet=talk&from=e1")]
PSY = [("tab", "tab=talk"), ("tab0", "tab=talk&talk=empty"), ("list", "")]
DAYS = ("psy-a", "psy-b", "psy-c", "psy-d")  # сводка специалиста: рамки по дням, телефон и компьютер
FRAMES = """()=>{const f=[...document.querySelectorAll('.dayf,tbody')].filter(e=>e.getBoundingClientRect().height>0),o=[];
 if(document.documentElement.scrollWidth>innerWidth)o.push('прокрутка вбок');if(f.length<4)o.push('рамок '+f.length);
 f.forEach(e=>{const c=e.tagName==='TBODY'&&innerWidth>860?e.rows[0].cells[0]:e,s=getComputedStyle(c);if(s.borderTopWidth!=='2px'||parseFloat(s.borderTopLeftRadius)<14)o.push('нет рамки дня')});return o}"""
BAD = """()=>{const o=[],W=innerWidth,T='.talkc,.tkgo,.talk.open button,.talk.open textarea,[role=tab]';
 if(document.documentElement.scrollWidth>W)o.push('прокрутка вбок '+document.documentElement.scrollWidth);
 document.querySelectorAll(T).forEach(e=>{const r=e.getBoundingClientRect();if(!r.width)return;
  if(r.height<43.5)o.push('низко '+Math.round(r.height)+' '+e.textContent.slice(0,20));
  if(r.left<-1||r.right>W+1)o.push('за край '+e.textContent.slice(0,20));
  if(e.scrollWidth>e.clientWidth+1)o.push('текст не влез '+e.textContent.slice(0,20))});
 if(document.documentElement.lang==='uk')document.querySelectorAll('.talkc,.tkgo,.talk,.tabs,.tks,.tk0,.tkh').forEach(e=>{if(/[ыэъё]/i.test(e.textContent))o.push('не переведено '+e.textContent.slice(0,40))});
 return o}"""


class Q(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(Q, directory=str(DESIGN)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/variants"
    n, bad = 0, []
    with sync_playwright() as p:
        br = p.chromium.launch()
        for w, h in ((360, 740), (390, 844)):
            ctx = br.new_context(viewport={"width": w, "height": h}, device_scale_factor=1, reduced_motion="reduce", color_scheme="dark")
            pg = ctx.new_page(); errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            jobs = [(v, k, q, "") for v in ("v1", "v2", "v3", "v7") for k, q in APP] + [("v5", "hist", "", "")]
            jobs += [(v, k, q, th) for v in ("psy-a", "psy-d") for k, q in PSY for th in ("light", "dark")]
            for v, k, q, th in jobs:
                for lang in ("ru",) if v == "v5" else ("ru", "uk"):
                    pg.goto(f"{base}/{v}/index.html?{q}&lang={lang}" + (f"&theme={th}" if th else ""))
                    pg.wait_for_timeout(60 if th else 1000)
                    r = pg.evaluate(BAD) + errs; errs.clear(); n += 1
                    if r:
                        bad.append((v, k, lang, th, w, sorted(set(r))[:4]))
                    if out:
                        pg.screenshot(path=str(out / f"{v}-{k}{'-' + th if th else ''}-{lang}-{w}.png"))
            # живой сценарий: записать тему из карточки, счётчик и метка меняются, «Обсудили» возвращает счётчик
            pg.goto(f"{base}/v1/index.html"); pg.wait_for_timeout(900)
            c = lambda: pg.inner_text(".talkc small")
            a = c(); pg.click("#openEnt .tkgo"); assert pg.is_visible(".tkf"); pg.click(".talk .save"); b = c()
            assert not pg.is_visible(".tkf") and pg.is_visible(".tkadd")  # поле закрылось, снова кнопка
            on = pg.locator("#openEnt .tkgo.on").count(); pg.click(".tki .ok"); d = c()
            pg.click(".tkadd"); pg.fill("#tkT", "Черновик"); pg.keyboard.press("Escape"); pg.wait_for_timeout(300); pg.click(".talkc")
            assert pg.inner_text(".tkadd") == "Продолжить новую тему" and pg.is_visible(".tkhas")
            pg.click(".tkadd"); assert pg.input_value("#tkT") == "Черновик"; pg.click(".tkb .no"); assert pg.inner_text(".tkadd") == "Записать тему"
            pg.click(".tki >> nth=0 >> [data-talk=edit]"); assert pg.locator(".tki.ed #tkT").count() == 1
            pg.fill("#tkT", "Новый текст"); pg.click(".tki.ed .save"); assert pg.inner_text(".tki >> nth=0 >> p") == "Новый текст"
            pg.keyboard.press("Escape"); pg.wait_for_timeout(100); shut = pg.locator(".talk.open").count() == 0
            print(w, "сценарий:", a, "→", b, "→", d, "| метка в карточке", on, "| Escape закрыл", shut)
            ctx.close()
        for w, h in ((360, 740), (390, 844), (1280, 900), (1440, 900)):
            for th in ("light", "dark"):
                ctx = br.new_context(viewport={"width": w, "height": h}); pg = ctx.new_page(); errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                for v in DAYS:
                    pg.goto(f"{base}/{v}/index.html?theme={th}"); pg.wait_for_timeout(60); n += 1
                    r = pg.evaluate(FRAMES) + errs; errs.clear()
                    if r:
                        bad.append((v, "дни", "ru", th, w, sorted(set(r))[:4]))
                    if out:
                        pg.screenshot(path=str(out / f"{v}-days-{th}-{w}.png"))
                ctx.close()
        br.close()
    srv.shutdown()
    print("экранов", n, "замечаний", len(bad))
    for x in bad:
        print(" ", x)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
