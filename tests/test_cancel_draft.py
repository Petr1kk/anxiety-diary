"""Удаление незаконченной записи из блока «В процессе» (DELETE /api/entries/{id}?open=1).

Запуск (из корня репозитория):   PYTHONIOENCODING=utf-8 python tests/test_cancel_draft.py
Нужно то же, что для tests/ui_check.py (aiohttp, aiogram, playwright + chromium).

API: чужую запись удалить нельзя; завершённую через ?open=1 — нельзя; свою незаконченную — можно, и её больше нет.
Браузер (360×800, RU и UK): маленькая кнопка «Удалить» у карточки, большие кнопки не изменились,
подтверждение с нужным текстом, после «Удалить» карточка исчезает без перезагрузки и запись удалена на сервере.
Код выхода 1, если что-то не так.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from ui_check import TOKEN, free_port, tg_stub  # noqa: E402
from test_e2e import ok, fails, start, call  # noqa: E402
from auth import sign_init_data  # noqa: E402

A, B = 5555, 6666
Q = {"ru": ("Удалить", "Удалить незаконченную запись? Всё, что в ней написано, не сохранится."),
     "uk": ("Видалити", "Видалити незавершений запис? Усе, що в ньому написано, не збережеться.")}


def init(uid, lang="ru"):
    return sign_init_data({"id": uid, "first_name": "U", "language_code": lang}, TOKEN)


def ids(base, ini):
    _, s = call(base, ini, "GET", "/api/state")
    return {e["id"]: e for e in s.get("entries", [])}


def put(base, ini, eid, open_=True):
    now = int(time.time() * 1000)
    st, _ = call(base, ini, "PUT", f"/api/entries/{eid}",
                 {"ts": now - 600000, "sit": ["ситуация " + eid], "level": 6, "open": open_})
    return st


def main():
    port = free_port()
    db = os.path.join(tempfile.mkdtemp(), "t.db")
    p = start(port, db)
    base = f"http://127.0.0.1:{port}"
    ia, ib = init(A), init(B)
    try:
        print("API")
        call(base, ia, "PUT", "/api/settings", {"trash_days": 0})  # старый текст «…не сохранится»
        ok(put(base, ia, "d1") == 200 and put(base, ia, "d2", open_=False) == 200, "записи созданы")
        ok("d1" in ids(base, ia) and ids(base, ia)["d1"].get("open"), "d1 — незаконченная")
        st, _ = call(base, ib, "DELETE", "/api/entries/d1?open=1")
        ok(st == 404 and "d1" in ids(base, ia), "чужую незаконченную удалить нельзя (404, запись цела)")
        st, _ = call(base, ib, "DELETE", "/api/entries/d1")
        ok("d1" in ids(base, ia), "чужую нельзя и без ?open=1")
        st, _ = call(base, ia, "DELETE", "/api/entries/d2?open=1")
        ok(st == 404 and "d2" in ids(base, ia), "завершённую через ?open=1 удалить нельзя")
        st, _ = call(base, ia, "DELETE", "/api/entries/d1?open=1")
        ok(st == 200 and "d1" not in ids(base, ia), "свою незаконченную удалили — её больше нет")
        st, _ = call(base, ia, "DELETE", "/api/entries/d2")
        ok(st == 200 and "d2" not in ids(base, ia), "обычное удаление из истории работает как раньше")

        print("Браузер 360×800")
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            for lang in ("ru", "uk"):
                ini = init(A, lang)
                ok(put(base, ini, "o" + lang) == 200 and put(base, ini, "k" + lang) == 200, f"[{lang}] две незаконченные")
                ctx = br.new_context(viewport={"width": 360, "height": 800}, is_mobile=True, has_touch=True)
                ctx.route("https://telegram.org/**", lambda r: r.fulfill(body="", content_type="text/javascript"))
                ctx.add_init_script(tg_stub(ini, "dark"))
                ctx.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto(base + ("/uk" if lang == "uk" else "/"))
                card = f'#openList .op[data-id="o{lang}"]'
                pg.wait_for_selector(card + " .opdel", state="visible", timeout=10000)
                d = pg.eval_on_selector(card, """c=>{const r=x=>x.getBoundingClientRect();
                  const del=c.querySelector('.opdel'),a=[...c.querySelectorAll('.act button')];
                  return {del:[r(del).width,r(del).height,del.textContent.trim()],act:a.map(b=>[r(b).width,r(b).height,r(b).top]),
                          right:r(del).right<=r(c).right+0.5}}""")
                word, q = Q[lang]
                ok(d["del"][2] == word, f"[{lang}] кнопка «{word}» есть")
                ok(d["del"][1] < min(h for _, h, _ in d["act"]) and d["del"][0] < min(w for w, _, _ in d["act"]),
                   f"[{lang}] «{word}» меньше больших кнопок ({d['del'][0]:.0f}×{d['del'][1]:.0f})")
                ok(len(d["act"]) == 2 and all(w > 120 and h >= 40 for w, h, _ in d["act"]) and abs(d["act"][0][2] - d["act"][1][2]) < 1
                   and d["right"], f"[{lang}] две большие кнопки в ряд, как были: {[(round(w), round(h)) for w, h, _ in d['act']]}")
                pg.click(card + " .opdel")
                ok(pg.eval_on_selector("#confirm", "e=>e.classList.contains('on')") and pg.inner_text("#cQ").strip() == q,
                   f"[{lang}] спрашивает подтверждение с нужным текстом")
                pg.click("#cNo")
                ok(pg.locator(card).count() == 1 and "o" + lang in ids(base, ini), f"[{lang}] «Отмена» — запись осталась")
                pg.click(card + " .opdel")
                pg.click("#cYes")
                pg.wait_for_selector(card, state="detached", timeout=5000)
                ok(pg.locator(card).count() == 0, f"[{lang}] карточка исчезла без перезагрузки")
                ok("o" + lang not in ids(base, ini) and "k" + lang in ids(base, ini), f"[{lang}] на сервере удалена только она")
                ok(not errs, f"[{lang}] без ошибок на странице {errs[:2]}")
                ctx.close()
            br.close()
    finally:
        p.kill()
    print("ИТОГ:", "OK" if not fails else f"{len(fails)} ошибок")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
