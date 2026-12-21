"""Скриншоты ТЕКУЩЕГО мини-аппа на демо-данных (временная база, живая БД не трогается).

Запуск из корня репозитория:  python design/tools/shoot_current.py
Результат: design/shots/current/*.png (390×844, как телефон).
"""
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
import ui_check as U  # noqa: E402  (берём старт сервера и заглушку Telegram из готовой проверки)

OUT = ROOT / "design" / "shots" / "current"
OUT.mkdir(parents=True, exist_ok=True)
W, H = 390, 844
DAY = 86400_000


def demo(now_ms: int) -> list[tuple[str, dict]]:
    """Демо-записи: похожи на то, что заполняет реальный пользователь (без реальных данных)."""
    out = []
    data = [
        (0.1, 6, "anx", ["На работе"], "Совещание перенесли, начальник позвал «поговорить»", ["Сжатие в груди", "Ком в горле"],
         ["Меня уволят"], ["Дыхание 4-7-8"], True),
        (1.2, 4, "anx", ["Дома"], "Не мог уснуть, прокручивал разговор", ["Напряжение в плечах"], ["Я всё испортил"],
         ["Прогулка"], False),
        (2.4, 7, "fear", ["В транспорте"], "Метро застряло между станциями", ["Сердцебиение"], ["Сейчас станет плохо"],
         ["5-4-3-2-1", "Написал другу"], False),
        (3.3, 3, "sad", [], "Отменилась встреча с подругой", [], ["Никому я не нужна"], ["Посмотрела фильм"], False),
        (4.5, 5, "anx", ["На работе"], "Дедлайн по отчёту", ["Потеют ладони"], ["Не успею"], ["Разбил задачу на шаги"], False),
        (6.2, 2, "calm", [], "Спокойный вечер, читал книгу", [], [], ["Тёплый чай"], False),
        (8.0, 8, "anx", ["Врач"], "Ждал результаты анализов", ["Тошнота", "Дрожь"], ["Что-то серьёзное"],
         ["Позвонил маме"], False),
        (10.1, 4, "irr", [], "Шумные соседи", ["Напряжение в челюсти"], [], ["Наушники"], False),
    ]
    for i, (d, lvl, emo, sitq, sit, body, th, hlp, op) in enumerate(data):
        ts = int(now_ms - d * DAY)
        rec = {"level": lvl, "emo": emo, "scales": [], "trig": [], "needs": [], "needOk": None, "voice": [],
               "bodyMap": ["chest"] if body else [], "sitQ": sitq, "sit": sit, "body": body, "bodyT": "",
               "thQ": th, "th": "", "help": hlp, "helpT": "", "noteQ": [], "note": "", "ts": ts, "open": op}
        if not op:
            rec.update(endTs=ts + 40 * 60_000, levelEnd=max(0, lvl - 3))
        out.append((f"e{i}demo", rec))
    for i, v in enumerate([4, 3, 4, 2, 3, 4, 5, 3, 4, 4, 2, 3]):
        out.append((f"m{i}demo", {"kind": "mood", "v": v, "ts": int(now_ms - i * 0.6 * DAY)}))
    for i, t in enumerate(["Утренний кофе на балконе", "Коллега помог с отчётом", "Солнце после недели дождей"]):
        out.append((f"g{i}demo", {"kind": "grat", "t": t, "ts": int(now_ms - i * DAY)}))
    for i, t in enumerate(["Сходил к врачу, хотя было страшно", "Сказала «нет» на лишнюю задачу"]):
        out.append((f"w{i}demo", {"kind": "win", "t": t, "ts": int(now_ms - (i * 2 + 1) * DAY)}))
    out.append(("wheel-demo", {"kind": "wheel", "v": [6, 4, 7, 5, 3, 6, 8, 5], "ts": int(now_ms - DAY)}))
    return out


def main() -> None:
    from auth import sign_init_data
    from playwright.sync_api import sync_playwright

    db_dir = tempfile.mkdtemp()
    port = U.free_port()
    srv = U.start_server(port, db_dir)
    url = f"http://127.0.0.1:{port}/"
    init = sign_init_data({"id": U.UID, "first_name": "Аня", "language_code": "ru"}, U.TOKEN)
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            share_url = None
            for theme, skin in [("dark", ""), ("light", ""), ("dark", "winter")]:
                tag = skin or theme
                ctx = br.new_context(viewport={"width": W, "height": H}, is_mobile=True, has_touch=True,
                                     device_scale_factor=2, color_scheme=theme)
                ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                ctx.add_init_script(U.tg_stub(init, theme))
                ctx.add_init_script("try{localStorage.setItem('lang','ru');localStorage.setItem('ad_onb','1');"
                                    f"localStorage.setItem('ad_skin','{skin}')}}catch(e){{}}")
                pg = ctx.new_page()
                errs: list[str] = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto(url)
                pg.wait_for_timeout(900)
                if theme == "dark" and not skin:  # засеять один раз
                    now = int(time.time() * 1000)
                    for eid, rec in demo(now):
                        pg.evaluate("([i,r,t])=>fetch('/api/entries/'+i,{method:'PUT',headers:{'X-Telegram-Init-Data':t,'Content-Type':'application/json'},body:JSON.stringify(r)}).then(x=>x.status)", [eid, rec, init])
                    r = pg.evaluate("(t)=>fetch('/api/shares',{method:'POST',headers:{'X-Telegram-Init-Data':t,'Content-Type':'application/json'},body:JSON.stringify({days:30,print:true})}).then(x=>x.json())", init)
                    share_url = r.get("url")
                    pg.reload()
                    pg.wait_for_timeout(1200)
                pg.evaluate("document.querySelectorAll('#onb.on').forEach(x=>x.classList.remove('on'))")

                def snap(name: str, full: bool = False) -> None:
                    pg.wait_for_timeout(450)
                    pg.screenshot(path=str(OUT / f"{tag}-{name}.png"), full_page=full)

                snap("home")
                pg.evaluate("window.scrollTo(0,99999)")
                snap("home-bottom")
                pg.evaluate("window.scrollTo(0,0)")
                pg.evaluate("document.getElementById('menuB').click()")
                snap("menu")
                pg.evaluate("document.getElementById('sideX')&&document.getElementById('sideX').click()")
                for s in ["rec", "hist", "state", "set", "psy", "help", "wins", "grat", "wheel", "sup"]:
                    pg.evaluate(f"(()=>{{const b=document.querySelector(\"[data-go='{s}']\");b&&b.click();scrollTo(0,0)}})()")
                    snap(s)
                if errs:
                    print(tag, "JS errors:", errs[:3])
                ctx.close()
            if share_url:  # экран «ссылка для психолога» (печатная, fmt=1)
                ctx = br.new_context(viewport={"width": W, "height": H}, is_mobile=True, device_scale_factor=2)
                pg = ctx.new_page()
                pg.goto(share_url.replace(share_url.split("/s/")[0], f"http://127.0.0.1:{port}"))
                pg.wait_for_timeout(1500)
                pg.screenshot(path=str(OUT / "share-s.png"))
                pg.screenshot(path=str(OUT / "share-s-full.png"), full_page=True)
                ctx.close()
            br.close()
    finally:
        srv.kill()
    print("ok", len(list(OUT.glob("*.png"))), "png")


if __name__ == "__main__":
    main()
