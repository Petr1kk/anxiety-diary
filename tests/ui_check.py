"""Автопроверка интерфейса мини-аппа на разных телефонах.

Запуск (из корня репозитория):
    pip install aiogram aiohttp cryptography playwright
    python -m playwright install chromium
    python tests/ui_check.py            # все проверки
    python tests/ui_check.py --quick    # один телефон, одна тема

Что делает: поднимает приложение локально с временной базой и тестовым токеном,
открывает его как в Telegram (с заглушкой Telegram.WebApp) на нескольких экранах,
в светлой и тёмной теме, проходит все разделы, имитирует клавиатуру и поворот.

Проверяет:
- нет ошибок JavaScript;
- нет горизонтальной прокрутки;
- ничего не вылезает за правый край экрана;
- кнопки и поля не меньше 36 px (удобно попадать пальцем);
- при открытой клавиатуре поле ввода видно целиком и его ничего не перекрывает;
- после поворота экрана с клавиатурой поле снова видно.

Результат: tests/out/report.md и скриншоты в tests/out/. Код выхода 1, если есть проблемы.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "out"
TOKEN = "123456:TEST"
UID = 4242

DEVICES = [
    ("small-android", 360, 640),
    ("phone", 393, 851),
    ("large", 430, 932),
    ("landscape", 851, 393),
]
THEMES = ["dark", "light"]
SCREENS = ["home", "rec", "hist", "help", "psy", "set", "wheel", "state", "self", "wins", "sup", "grat"]
MIN_TAP = 36


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def start_server(port: int, db_dir: str) -> subprocess.Popen:
    env = {**os.environ, "BOT_TOKEN": TOKEN, "DB_PATH": str(Path(db_dir) / "t.db"), "PORT": str(port),
           "MASTER_KEY": "test-key-" + "x" * 40, "WEBAPP_URL": f"http://127.0.0.1:{port}",
           "NO_PROXY": "*", "no_proxy": "*"}
    code = ("import sys;sys.path.insert(0,'app');import main;from aiohttp import web;"
            f"web.run_app(main.make_app(),host='127.0.0.1',port={port},print=None)")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p
        except OSError:
            time.sleep(0.2)
    p.kill()
    raise SystemExit("Сервер не запустился:\n" + p.stdout.read().decode(errors="replace"))


def tg_stub(init_data: str, scheme: str) -> str:
    """Заглушка Telegram.WebApp: ведёт себя как настоящий клиент, запоминает состояние кнопок."""
    return """
(() => {
  const btn = (name) => { const b = {text:'', isVisible:false, isActive:true, _cb:[],
    setText(t){this.text=t;return this}, show(){this.isVisible=true;return this}, hide(){this.isVisible=false;return this},
    enable(){this.isActive=true;return this}, disable(){this.isActive=false;return this},
    showProgress(){return this}, hideProgress(){return this},
    setParams(p){Object.assign(this, p.text?{text:p.text}:{}, 'is_visible' in p?{isVisible:p.is_visible}:{}, 'is_active' in p?{isActive:p.is_active}:{});return this},
    onClick(f){this._cb.push(f);return this}, offClick(f){this._cb=this._cb.filter(x=>x!==f);return this},
    _press(){this._cb.forEach(f=>f())} }; return b; };
  window.Telegram = {WebApp: {
    initData: %s, colorScheme: %s, platform: 'android', version: '8.0',
    themeParams: %s,
    isVersionAtLeast(){return true}, ready(){}, expand(){}, close(){},
    onEvent(){}, offEvent(){}, openLink(){}, openTelegramLink(){},
    setHeaderColor(){}, setBackgroundColor(){}, setBottomBarColor(){},
    MainButton: btn('main'), SecondaryButton: btn('secondary'),
    BackButton: {isVisible:false,_cb:[],show(){this.isVisible=true},hide(){this.isVisible=false},
      onClick(f){this._cb.push(f)}, offClick(f){this._cb=this._cb.filter(x=>x!==f)}, _press(){this._cb.forEach(f=>f())}},
    HapticFeedback: {impactOccurred(){}, notificationOccurred(){}, selectionChanged(){}},
  }};
})();
""" % (json.dumps(init_data), json.dumps(scheme), json.dumps(
        {"bg_color": "#17212b", "text_color": "#f5f5f5", "hint_color": "#708499", "button_color": "#5288c1",
         "button_text_color": "#ffffff", "secondary_bg_color": "#232e3c"} if scheme == "dark" else
        {"bg_color": "#ffffff", "text_color": "#000000", "hint_color": "#999999", "button_color": "#2481cc",
         "button_text_color": "#ffffff", "secondary_bg_color": "#efeff3"}))


# --- проверки, выполняются в браузере
JS_LAYOUT = """
(minTap) => {
  const out = [];
  const W = innerWidth;
  if (document.documentElement.scrollWidth > W + 1) out.push(`горизонтальная прокрутка: ширина ${document.documentElement.scrollWidth} > ${W}`);
  const vis = el => { const s = getComputedStyle(el); if (s.visibility==='hidden'||s.display==='none') return false;
    const r = el.getBoundingClientRect(); return r.width>0 && r.height>0 && !el.closest('[hidden]'); };
  const name = el => (el.id ? '#'+el.id : el.tagName.toLowerCase()+(el.className&&typeof el.className==='string'?'.'+el.className.trim().split(/\\s+/)[0]:'')) +
    (el.textContent ? ' «'+el.textContent.trim().slice(0,24)+'»' : '');
  document.querySelectorAll('body *').forEach(el => {
    if (!vis(el)) return;
    const r = el.getBoundingClientRect();
    if (r.right > W + 2 && getComputedStyle(el).position !== 'fixed' && !el.closest('.scroll,pre,.seg,[data-scroll]'))
      out.push(`вылезает за край: ${name(el)} (right=${Math.round(r.right)})`);
  });
  document.querySelectorAll('button, a.link, [role=button], input:not([type=hidden]), select, textarea, summary').forEach(el => {
    if (!vis(el) || el.closest('nav.tabs svg')) return;
    const r = el.getBoundingClientRect();
    if (el.matches('#pad button, .bm *, [data-z], svg *')) return;
    if (r.height < minTap || r.width < minTap) out.push(`маленькая цель для пальца: ${name(el)} ${Math.round(r.width)}×${Math.round(r.height)}`);
  });
  return [...new Set(out)];
}
"""

JS_FIELD = """
(sel) => {
  const el = document.querySelector(sel); if (!el) return 'нет поля';
  const r = el.getBoundingClientRect(); const H = (window.visualViewport ? visualViewport.height : innerHeight);
  if (r.top < 0 || r.bottom > H) return `поле не видно целиком (top=${Math.round(r.top)}, bottom=${Math.round(r.bottom)}, экран=${Math.round(H)})`;
  const pts = [[r.left+12, r.top+8], [r.left+r.width/2, r.top+r.height/2], [r.right-12, r.bottom-8]];
  for (const [x,y] of pts) { const hit = document.elementFromPoint(x, y);
    if (hit && hit !== el && !el.contains(hit)) return `поле перекрыто: ${hit.id ? '#'+hit.id : hit.tagName.toLowerCase()+'.'+(hit.className||'')}`; }
  return '';
}
"""


def run(quick: bool) -> int:
    sys.path.insert(0, str(ROOT / "app"))
    from auth import sign_init_data
    from playwright.sync_api import sync_playwright

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    db_dir = tempfile.mkdtemp()
    port = free_port()
    srv = start_server(port, db_dir)
    url = f"http://127.0.0.1:{port}/"
    init = sign_init_data({"id": UID, "first_name": "Test", "language_code": "ru"}, TOKEN)
    problems: list[str] = []
    devices = DEVICES[1:2] if quick else DEVICES
    themes = THEMES[:1] if quick else THEMES
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            runs = [(d, t, "ru") for d in devices for t in themes] + [(devices[0], themes[0], "uk")]
            for (dev, w, h), theme, lang in runs:
                if True:
                    tag = f"{dev}-{theme}" + ("-uk" if lang == "uk" else "")
                    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=True, has_touch=True,
                                              device_scale_factor=2, color_scheme=theme)
                    ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                    ctx.add_init_script(tg_stub(init, theme))
                    ctx.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
                    pg = ctx.new_page()
                    errs: list[str] = []
                    pg.on("pageerror", lambda e: errs.append(str(e)))
                    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
                    pg.goto(url + ("uk" if lang == "uk" else ""))
                    pg.wait_for_timeout(900)
                    # закрыть знакомство, если показано
                    pg.evaluate("document.querySelectorAll('#onb.on,#onb[open]').forEach(x=>x.classList.remove('on'))")
                    for s in SCREENS:
                        btn = pg.locator(f"[data-go='{s}']").first
                        if not btn.count():
                            continue
                        pg.evaluate(f"(()=>{{const b=document.querySelector(\"[data-go='{s}']\");b&&b.click()}})()")
                        pg.wait_for_timeout(250)
                        if s == "rec":
                            pg.evaluate("document.querySelectorAll('.sec').forEach(d=>d.open=true)")
                            pg.wait_for_timeout(150)
                        for p in pg.evaluate(JS_LAYOUT, MIN_TAP):
                            problems.append(f"[{tag} · {s}] {p}")
                        if lang == "uk":
                            ru = pg.evaluate("""() => { const out = []; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                              while (w.nextNode()) { const n = w.currentNode, el = n.parentElement;
                                if (!el || !el.offsetParent || el.closest('textarea,#langM,.langc')) continue;
                                if (/[А-Яа-я]/.test(n.textContent)) out.push(n.textContent.trim().slice(0, 60)); }
                              return [...new Set(out)]; }""")
                            sys.path.insert(0, str(ROOT / "tools"))
                            from build_uk import RU_ONLY, RU_WORDS, WORD
                            ru = [t for t in ru if RU_ONLY.search(t) or any(w.lower() in RU_WORDS for w in WORD.findall(t))]
                            for t in ru:
                                problems.append(f"[{tag} · {s}] не переведено: «{t}»")
                        mb = pg.evaluate("Telegram.WebApp.MainButton.isVisible")
                        if mb != (s == "rec"):
                            problems.append(f"[{tag} · {s}] кнопка Telegram «Сохранить» {'видна' if mb else 'не видна'}, а должна {'быть видна' if s == 'rec' else 'быть скрыта'}")
                        bb = pg.evaluate("Telegram.WebApp.BackButton.isVisible")
                        if bb != (s != "home"):
                            problems.append(f"[{tag} · {s}] кнопка Telegram «Назад» {'видна' if bb else 'не видна'} — неверно")
                        pg.screenshot(path=str(OUT / f"{tag}-{s}.png"), full_page=True)
                    # сохранение через нативную кнопку Telegram и «Назад»
                    pg.evaluate("(()=>{const b=document.querySelector(\"[data-go='rec']\");b&&b.click()})()")
                    pg.wait_for_timeout(200)
                    pg.evaluate("document.querySelectorAll('.sec').forEach(d=>d.open=true)")
                    pg.fill("#sit", f"проверка {tag}")
                    pg.evaluate("Telegram.WebApp.MainButton._press()")
                    pg.wait_for_timeout(700)
                    pg.evaluate("document.querySelectorAll('#cheer.on,#cheerM.on').forEach(x=>x.classList.remove('on'))")
                    pg.evaluate("(()=>{const b=document.querySelector(\"[data-go='hist']\");b&&b.click()})()")
                    pg.wait_for_timeout(300)
                    if f"проверка {tag}" not in pg.inner_text("body"):
                        problems.append(f"[{tag}] запись через кнопку Telegram «Сохранить» не сохранилась")
                    pg.evaluate("Telegram.WebApp.BackButton._press()")
                    pg.wait_for_timeout(200)
                    if pg.evaluate("document.querySelector('.scr:not([hidden])').dataset.s") != "home":
                        problems.append(f"[{tag}] кнопка Telegram «Назад» не вернула на главную")
                    # клавиатура: каждое текстовое поле на экране записи
                    pg.evaluate("(()=>{const b=document.querySelector(\"[data-go='rec']\");b&&b.click()})()")
                    pg.wait_for_timeout(250)
                    pg.evaluate("document.querySelectorAll('.sec').forEach(d=>d.open=true)")
                    kb_h = int(h * (0.85 if w > h else 0.45))
                    fields = pg.evaluate("[...document.querySelectorAll('.scr[data-s=rec] textarea')].filter(t=>t.offsetParent).map(t=>'#'+t.id)")
                    for f in fields:
                        pg.set_viewport_size({"width": w, "height": h})
                        pg.wait_for_timeout(150)
                        pg.focus(f)
                        pg.wait_for_timeout(100)
                        pg.set_viewport_size({"width": w, "height": h - kb_h})
                        pg.wait_for_timeout(500)
                        r = pg.evaluate(JS_FIELD, f)
                        if r:
                            problems.append(f"[{tag} · клавиатура] {f}: {r}")
                        pg.evaluate("document.activeElement && document.activeElement.blur()")
                    if fields:
                        f = fields[0]
                        pg.set_viewport_size({"width": w, "height": h})
                        pg.wait_for_timeout(150)
                        pg.focus(f)
                        pg.set_viewport_size({"width": w, "height": h - kb_h})
                        pg.wait_for_timeout(400)
                        pg.screenshot(path=str(OUT / f"{tag}-keyboard.png"))
                        # поворот с открытой клавиатурой
                        pg.set_viewport_size({"width": h, "height": max(160, int(w * 0.35))})
                        pg.wait_for_timeout(1000)
                        r = pg.evaluate(JS_FIELD, f)
                        if r:
                            problems.append(f"[{tag} · поворот] {f}: {r}")
                        pg.screenshot(path=str(OUT / f"{tag}-rotated.png"))
                    for e in errs:
                        problems.append(f"[{tag}] ошибка JS: {e[:200]}")
                    ctx.close()
            browser.close()
    finally:
        srv.kill()
        shutil.rmtree(db_dir, ignore_errors=True)

    problems = list(dict.fromkeys(problems))
    report = ["# Автопроверка интерфейса", "",
              f"Экраны: {', '.join(d for d, *_ in devices)} · темы: {', '.join(themes)}", ""]
    report += [f"- {p}" for p in problems] or ["Проблем не найдено ✅"]
    report += ["", "Скриншоты — в этой же папке."]
    (OUT / "report.md").write_text("\n".join(report), encoding="utf-8")
    print("\n".join(report))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(run("--quick" in sys.argv))
