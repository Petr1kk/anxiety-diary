"""Приглашение психолога через бота (вместо открытой ссылки /s/<token>).

Часть A — функции базы: принять, отказаться, повтор, своё приглашение, чужой аккаунт,
истечение, закрытие, старые ссылки.
Часть B — API: создание приглашения, печатная ссылка, страница психолога, закрытие, 410.

Запуск: PYTHONIOENCODING=utf-8 python tests/test_psy_invite.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from test_e2e import ADMIN, MK, call, fails, ok  # noqa: E402
from ui_check import TOKEN, free_port  # noqa: E402

OWNER, PSY, OTHER = ADMIN, 7001, 7002


def part_a():
    from db import DB
    print("A. Функции базы")
    db = DB(str(Path(tempfile.mkdtemp()) / "a.db"), MK)
    db.ensure_user(OWNER)
    far = int(time.time()) + 30 * 86400

    sid = db.add_share(OWNER, "tok-accept", 30, far, invite="code-accept")
    ok(db.find_psy_invite("code-accept") is not None, "приглашение находится по коду")
    ok(db.find_psy_invite("wrong") is None, "неверный код не находится")
    ok(db.accept_psy_invite("code-accept", OWNER, "Я") is None, "своё приглашение принять нельзя")
    ok(db.accept_psy_invite("code-accept", PSY, "Анна") is not None, "психолог принял")
    ok(db.accept_psy_invite("code-accept", OTHER, "Боб") is None, "повтор после принятия — нельзя")
    row = [r for r in db.list_shares(OWNER) if r["id"] == sid][0]
    ok(row["state"] == "accepted" and row["viewer_name"] == "Анна", "в списке: принято, имя психолога")
    ok(db.psy_share(sid, PSY) is not None, "принявший видит доступ")
    ok(db.psy_share(sid, OTHER) is None, "чужой аккаунт не видит доступ")
    ok(db.share_viewer_chat(OWNER, sid) == PSY, "известен Telegram психолога для уведомления")
    ok(db.psy_shares_of(PSY) == [sid], "у психолога один доступ")
    db.delete_share(OWNER, sid)
    ok(db.psy_share(sid, PSY) is None, "после закрытия доступ пропал сразу")

    sid2 = db.add_share(OWNER, "tok-decline", 30, far, invite="code-decline")
    ok(db.decline_psy_invite("code-decline") is not None, "психолог отказался")
    ok(db.accept_psy_invite("code-decline", PSY, "Анна") is None, "после отказа принять нельзя")
    row = [r for r in db.list_shares(OWNER) if r["id"] == sid2][0]
    ok(row["state"] == "declined", "в списке: отказ")

    db.add_share(OWNER, "tok-old", 30, far, invite="code-old")
    db.conn.execute("UPDATE shares SET inv_exp=? WHERE state='pending'", (int(time.time()) - 10,))
    db.conn.commit()
    ok(db.find_psy_invite("code-old") is None, "истёкшее приглашение не находится")
    ok(db.accept_psy_invite("code-old", PSY, "Анна") is None, "истёкшее приглашение принять нельзя")

    db.add_share(OWNER, "tok-legacy", 30, far)
    db.conn.execute("UPDATE shares SET legacy=1, state=NULL WHERE token IS NOT NULL AND inv IS NULL "
                    "AND state IS NULL")
    db.conn.commit()
    ok(db.is_legacy_share("tok-legacy"), "старая ссылка помечена legacy")
    ok(db.open_share("tok-legacy") is None, "старая ссылка не открывается")


def part_b():
    import subprocess
    import socket
    from auth import sign_init_data
    from db import DB
    print("B. API")
    tmp = tempfile.mkdtemp()
    db_path = str(Path(tmp) / "b.db")
    port = free_port()
    env = {**os.environ, "BOT_TOKEN": TOKEN, "DB_PATH": db_path, "PORT": str(port), "MASTER_KEY": MK,
           "WEBAPP_URL": f"http://127.0.0.1:{port}", "ADMIN_IDS": str(ADMIN), "NO_PROXY": "*", "no_proxy": "*"}
    env.pop("E2E_USERS", None)
    code = ("import sys;sys.path.insert(0,'app');import main;main.BOT_USERNAME='testbot';from aiohttp import web;"
            f"web.run_app(main.make_app(),host='127.0.0.1',port={port},print=None)")
    srv = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.2)
    base = f"http://127.0.0.1:{port}"
    io = sign_init_data({"id": OWNER, "first_name": "O", "language_code": "ru"}, TOKEN)
    ip = sign_init_data({"id": PSY, "first_name": "P", "language_code": "ru"}, TOKEN)
    ix = sign_init_data({"id": OTHER, "first_name": "X", "language_code": "ru"}, TOKEN)
    try:
        call(base, io, "GET", "/api/state")
        st, js = call(base, io, "POST", "/api/shares", {"days": 30, "expires_days": 30})
        inv = (js or {}).get("invite", "") if isinstance(js, dict) else ""
        ok(st == 200 and inv.startswith("https://t.me/testbot?start=psy_"), "создано приглашение в бота")
        ok("url" not in (js or {}), "открытой ссылки в ответе нет")
        sid, pcode = js["id"], inv.split("psy_", 1)[1]
        st, js = call(base, io, "POST", "/api/shares", {"days": 7, "expires_days": 1, "print": True})
        ok(st == 200 and "/s/" in js.get("url", ""), "печатная ссылка для PDF создаётся")
        st, js = call(base, io, "GET", "/api/state")
        ids = [r["id"] for r in js.get("shares", [])]
        ok(ids == [sid], "в списке только приглашение, печатной ссылки нет")

        st, _ = call(base, ip, "GET", f"/api/psy/{sid}")
        ok(st == 404, "до принятия психолог ничего не видит")
        db = DB(db_path, MK)  # то, что делает бот по кнопке «Принять»
        ok(db.accept_psy_invite(pcode, PSY, "Анна") is not None, "принято (как кнопкой в боте)")
        st, js = call(base, ip, "GET", f"/api/psy/{sid}")
        ok(st == 200 and js.get("id") == sid, "принявший открывает дневник")
        st, _ = call(base, ix, "GET", f"/api/psy/{sid}")
        ok(st == 404, "чужой аккаунт получает 404")
        st, _ = call(base, ix, "PUT", f"/api/psy/{sid}/pub", {"pub": "x" * 60})
        ok(st == 404, "чужой не может подставить свой ключ")
        st, _ = call(base, io, "POST", f"/api/shares/{sid}/send")
        ok(st == 410, "старая отправка ссылки отключена (410)")
        st, _ = call(base, io, "DELETE", f"/api/shares/{sid}")
        ok(st == 200, "владелец закрыл доступ")
        st, _ = call(base, ip, "GET", f"/api/psy/{sid}")
        ok(st == 404, "после закрытия психолог ничего не видит")

        db.add_share(OWNER, "legacy-token-123", 30, None)
        db.conn.execute("UPDATE shares SET legacy=1 WHERE inv IS NULL AND state IS NULL AND expires IS NULL")
        db.conn.commit()
        st, js = call(base, "", "GET", "/api/s/legacy-token-123")
        ok(st == 410 and isinstance(js, dict) and js.get("error") == "legacy" and "приглашение" in js.get("text", ""),
           "старая ссылка: 410 и понятный текст")
    finally:
        srv.kill()


def main() -> int:
    part_a()
    part_b()
    print("ИТОГ:", "OK" if not fails else f"ОШИБКИ ({len(fails)}): " + "; ".join(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
