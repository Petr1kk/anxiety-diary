"""Объявление в закрытый канал патчноутов (план выложен / начали этап).

На сервере:  sudo docker compose exec -T app python announce.py <файл.md или текст>
Проверка вида без отправки:  python announce.py --dry <файл.md или текст>
Формат — как в note.md: «## Заголовок», «- пункт», **жирный**, [текст](https://ссылка).
Шлёт только в канал из meta patch_chat. В вывод — только «ok» или тип ошибки.
"""
import asyncio
import os
import re
import sys
from pathlib import Path

LIMIT = 4000  # лимит Telegram 4096, с запасом
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def build(arg: str) -> str:
    from patchnote import _md  # тот же мини-markdown, что и в патчноутах
    try:
        p = Path(arg)
        src = p.read_text(encoding="utf-8") if p.is_file() else arg
    except OSError:
        src = arg
    text = _LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', _md(src))
    if len(text) > LIMIT:
        text = text[:LIMIT - 10].rsplit("\n", 1)[0] + "\n…"
    return text


async def main(arg: str) -> None:
    from aiogram import Bot
    from db import DB
    db = DB(os.environ.get("DB_PATH", "/data/diary.db"), os.environ.get("MASTER_KEY", ""))
    chat = db.get_meta("patch_chat")
    if not chat:
        print("error: канал не подключён")
        return
    bot = Bot(os.environ["BOT_TOKEN"])
    try:
        await bot.send_message(int(chat), build(arg), parse_mode="HTML", disable_web_page_preview=True)
        print("ok")
    except Exception as e:
        print("error:", type(e).__name__)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    args = sys.argv[1:]
    dry = bool(args) and args[0] == "--dry"
    if dry:
        args = args[1:]
    if not args:
        sys.exit("использование: announce.py [--dry] <файл.md или текст>")
    if dry:
        print(build(" ".join(args)))
    else:
        asyncio.run(main(" ".join(args)))
