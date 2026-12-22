"""Старые копии данных после перехода на E2E (этап 1, docs/E2E_PLAN.md).

При переходе сервер не стирает старые записи (зашифрованные MASTER_KEY), а кладёт их в таблицу e2e_backup.
Эта команда — для владельца сервера. Печатает только количества и даты, без ID и содержимого.

    cd /opt/anxiety-diary
    sudo docker compose exec -T app python e2e_backup.py status
    sudo docker compose exec -T app python e2e_backup.py purge --yes            # удалить все копии
    sudo docker compose exec -T app python e2e_backup.py purge --yes --user N   # только N-го из списка status
    sudo docker compose exec -T app python e2e_backup.py restore --yes --user N # аварийный откат на старый формат

purge — только после того, как владелец подтвердил, что записи на новом формате открываются.
"""
import os
import sys
import time

from db import DB


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("status", "purge", "restore"):
        print(__doc__)
        return 2
    db = DB(os.environ.get("DB_PATH", "/data/diary.db"), os.environ.get("MASTER_KEY", ""))
    rows = db.backup_status()
    if argv[0] == "status":
        if not rows:
            print("копий нет")
        for i, r in enumerate(rows, 1):
            since = time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["since"])) if r["since"] else "?"
            print(f"{i}. записей в копии: {r['entries']}, сохранено: {since} UTC, сейчас E2E: {'да' if r['e2e'] else 'нет'}")
        return 0
    if "--yes" not in argv:
        print("Нужен флаг --yes")
        return 2
    user = None
    if "--user" in argv:
        try:
            user = rows[int(argv[argv.index("--user") + 1]) - 1]["h"]
        except (IndexError, ValueError):
            print("Нет такого номера, см. status")
            return 2
    if argv[0] == "purge":
        print(f"удалено строк копии: {db.backup_purge(user)}")
        return 0
    if not user:
        print("Для restore нужен --user N")
        return 2
    print(f"возвращено записей в старый формат: {db.backup_restore(user)}")
    n = db.conn.execute("SELECT COUNT(*) FROM voice WHERE h=? AND fmt=2", (user,)).fetchone()[0]
    if n:
        print(f"звук {n} диктовок остаётся на сервере, но зашифрован ключом телефона: в старом формате он не проиграется")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
