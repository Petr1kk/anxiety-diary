"""Патчноуты в закрытый канал разработчика.

Сервер при обновлении (tools/patchnote.py) кладёт /data/patchnote/patchnote.json и картинки.
Бот после перезапуска шлёт это в канал один раз (номер версии запоминается в meta).
Канал подключается сам, когда разработчик (ADMIN_IDS) добавляет бота админом,
или командой /patchnotes в самом канале.
"""
import html
import json
import logging
from pathlib import Path

from aiogram.types import FSInputFile, InputMediaPhoto

log = logging.getLogger("patchnote")


def _md(text: str) -> str:
    """Простая разметка note.md → HTML Telegram."""
    out = []
    for line in text.splitlines():
        s = html.escape(line.rstrip())
        if s.startswith("## ") or s.startswith("# "):
            s = "<b>" + s.lstrip("# ").strip() + "</b>"
        elif s.startswith("- "):
            s = "• " + s[2:]
        s = _bold(s)
        out.append(s)
    return "\n".join(out).strip()


def _bold(s: str) -> str:
    parts = s.split("**")
    if len(parts) % 2 == 0:
        return s
    return "".join(f"<b>{p}</b>" if i % 2 else p for i, p in enumerate(parts))


def build_text(d: dict, stats: dict | None) -> str:
    ver = f"{d['old']} → {d['new']}" if d.get("old") else d["new"]
    t = [f"🛠 <b>Обновление дневника</b> · {html.escape(d['date'])}", f"Версия <code>{html.escape(ver)}</code>", ""]
    if d.get("notes"):
        t += [_md(n) + "\n" for n in d["notes"]]
    else:
        t.append("<b>Что изменилось</b>")
        for c in d["commits"]:
            t.append("• " + html.escape(c["subject"]))
            t += ["   – " + html.escape(p) for p in c["points"][:8]]
        t.append("")
    t.append("📊 <b>Статистика обновления</b>")
    t.append(f"Коммитов: {len(d['commits'])} · файлов: {d['files']} · строк: +{d['ins']} / −{d['dels']}")
    for a in d["areas"]:
        t.append(f"• {html.escape(a['name'])}: {a['files']} ф., +{a['ins']} / −{a['dels']}")
    if d.get("images"):
        t.append(f"Картинок до/после: {len(d['images'])} (ниже)")
    t.append("Сервер перезапущен и работает ✅")
    if stats:
        t += ["", "👥 <b>Дневник сейчас</b>",
              f"Пользователей: {stats['users']} · активных за 7 дней: {stats['wau']}",
              f"Записей всего: {stats['entries_total']} · сегодня: {stats['entries']}"]
    text = "\n".join(t)
    if len(text) > 4000:  # лимит Telegram 4096
        text = text[:3990].rsplit("\n", 1)[0] + "\n…"
    return text


async def send(bot, db, folder: Path, stats_fn=None, force: bool = False) -> str:
    """Шлёт патчноут, если он новый. Возвращает, что сделано (для ответа админу)."""
    chat = db.get_meta("patch_chat")
    f = folder / "patchnote.json"
    if not chat:
        return "канал не подключён"
    if not f.exists():
        return "патчноута нет"
    d = json.loads(f.read_text(encoding="utf-8"))
    if not force and db.get_meta("patch_last") == d["new"]:
        return "уже отправлен"
    stats = None
    try:
        stats = stats_fn() if stats_fn else None
    except Exception:
        log.warning("patchnote stats failed")
    await bot.send_message(int(chat), build_text(d, stats), parse_mode="HTML", disable_web_page_preview=True)
    imgs = [i for i in d.get("images", []) if (folder / i["file"]).exists()]
    for k in range(0, len(imgs), 10):
        group = [InputMediaPhoto(media=FSInputFile(folder / i["file"]), caption=i["caption"][:1000] or None)
                 for i in imgs[k:k + 10]]
        if len(group) == 1:
            await bot.send_photo(int(chat), group[0].media, caption=group[0].caption)
        else:
            await bot.send_media_group(int(chat), group)
    db.set_meta("patch_last", d["new"])
    return f"отправлен ({d['new']})"
