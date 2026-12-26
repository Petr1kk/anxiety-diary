"""Дневник тревоги: Telegram-бот + мини-апп в одном процессе.

- aiohttp раздаёт мини-апп (static/index.html) и API /api/...
- aiogram принимает сообщения бота (голосовые, текст, команды)
- фоновая задача шлёт напоминания
"""
import asyncio
import html
import json
import secrets
import logging
import os
import random
import re
import time
import uuid
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import (ClientDecodeError, TelegramAPIError, TelegramBadRequest, TelegramForbiddenError,
                                TelegramMigrateToChat, TelegramNetworkError, TelegramNotFound, TelegramRetryAfter)
from aiogram.filters import Command, CommandStart
from aiogram.types import (ErrorEvent, BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           ChatMemberUpdated, MenuButtonWebApp, Message, WebAppInfo)
from aiohttp import ClientConnectorError, ConnectionTimeoutError, web

from auth import validate_init_data
from db import DB, VOICE_USER_MAX, VoiceFull
import transcribe
import uk_bot
import patchnote
import errlog
import ratelimit
from aiogram.client.session.middlewares.base import BaseRequestMiddleware

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("diary")
logging.getLogger("aiogram").setLevel(logging.WARNING)  # не пишем в логи, кто и что присылал
logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

BOT_TOKEN = os.environ["BOT_TOKEN"]
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").rstrip("/")
ALLOWED = {int(x) for x in os.environ.get("ALLOWED_USERS", "").replace(" ", "").split(",") if x}
ADMINS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x}
STATS_HOUR = int(os.environ.get("STATS_HOUR", "12"))
DB_PATH = os.environ.get("DB_PATH", "/data/diary.db")
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Kyiv"))
REMIND_HOUR = int(os.environ.get("REMIND_HOUR", "21"))
NUDGE_AFTER_MIN = int(os.environ.get("NUDGE_AFTER_MIN", "120"))
INBOX_NUDGE_H = int(os.environ.get("INBOX_NUDGE_H", "6"))  # E2E: входящие из бота ждут открытия дневника
PORT = int(os.environ.get("PORT", "8080"))
STATIC = Path(__file__).parent / "static"
MAX_BODY = 512 * 1024
errlog.setup(Path(DB_PATH).parent / "logs")   # data/logs/errors.log — переживает пересоздание контейнера
# Кому предлагать переход на шифрование на устройстве (E2E): admins — только ADMIN_IDS, all — всем, off — никому.
# Кто уже перешёл, остаётся на E2E при любом значении.
E2E_USERS = os.environ.get("E2E_USERS", "admins").strip().lower()
E2E_MAX_BODY = 16 * 1024 * 1024
BLOB_MAX = 400_000

class UkMiddleware(BaseRequestMiddleware):
    """Все исходящие сообщения бота — на языке получателя (если он выбрал украинский)."""
    async def __call__(self, make_request, bot_, method):
        try:
            chat = getattr(method, "chat_id", None)
            if isinstance(chat, int) and db.get_lang(chat) == "uk":
                for f in ("text", "caption"):
                    if isinstance(getattr(method, f, None), str):
                        setattr(method, f, uk_bot.tr(getattr(method, f)))
                kb = getattr(method, "reply_markup", None)
                for row in getattr(kb, "inline_keyboard", None) or []:
                    for b in row:
                        b.text = uk_bot.tr(b.text)
                        if b.url and b.url.endswith("/help"):
                            b.url += "?lang=uk"
        except Exception:
            log.warning("uk translate failed")
        return await make_request(bot_, method)


db = DB(DB_PATH, os.environ.get("MASTER_KEY", ""))
bot = Bot(BOT_TOKEN)
bot.session.middleware(UkMiddleware())
dp = Dispatcher()


BOT_USERNAME = ""

TRUST_RULES = (
    "Как поступать, если тебя попросят код:\n"
    "1. Никогда не отправляй код в ответ на сообщение в чате — даже если пишут с аккаунта этого человека. "
    "Телефон могли украсть.\n"
    "2. Сначала убедись, что это действительно он: позвони голосом или встреться лично. "
    "Можно договориться о контрольном вопросе, ответ на который знаете только вы двое.\n"
    "3. Только после этого продиктуй код (лучше голосом).\n"
    "4. Храни это сообщение. Если код поменяется, бот пришлёт новый, старый перестанет работать."
)


def uk_kb(kb):
    """Перевести подписи кнопок (для первого приветствия, когда язык ещё не сохранён)."""
    for row in getattr(kb, "inline_keyboard", None) or []:
        for b in row:
            b.text = uk_bot.tr(b.text)
    return kb


def help_url() -> str:
    return f"{WEBAPP_URL}/help" if WEBAPP_URL else ""


def allowed(uid: int) -> bool:
    return not ALLOWED or uid in ALLOWED


def e2e_allowed(uid: int) -> bool:
    return E2E_USERS == "all" or (E2E_USERS == "admins" and uid in ADMINS)


def open_kb(text: str = "Открыть дневник") -> InlineKeyboardMarkup | None:
    if not WEBAPP_URL:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, web_app=WebAppInfo(url=WEBAPP_URL))]])


def touch(uid: int) -> None:
    """Отмечаем, что человек сегодня пользовался ботом (для статистики)."""
    db.mark_active(uid, datetime.now(TZ).strftime("%Y-%m-%d"))


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id() -> str:
    return "e" + uuid.uuid4().hex[:12]


def short(s: str, n: int = 40) -> str:
    s = (s or "").strip().replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------- бот

@dp.message(CommandStart(deep_link=True, magic=F.args.startswith("trust_")))
async def cmd_start_trust(m: Message):
    token = m.text.split(maxsplit=1)[1][len("trust_"):][:64]
    inv = db.find_invite(token)
    if not inv:
        return await m.answer("Приглашение недействительно или устарело. Попроси прислать новое.")
    if inv["uid"] == m.from_user.id:
        return await m.answer("Это приглашение нужно отправить другому человеку, а не себе 🙂")
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Согласиться", callback_data="trust_ok:" + token),
        InlineKeyboardButton(text="Отказаться", callback_data="trust_no:" + token)]])
    await m.answer(
        "Тебя просят стать доверенным человеком для личного дневника.\n\n"
        "Что это значит: ты будешь хранить код восстановления. Если владелец забудет PIN-код, "
        "он попросит у тебя этот код. Сами записи тебе не приходят и недоступны.\n\n" + TRUST_RULES,
        reply_markup=kb)


@dp.callback_query(F.data.startswith("trust_"))
async def cb_trust(c: CallbackQuery):
    action, token = c.data.split(":", 1)
    inv = db.find_invite(token)
    if not inv:
        await c.message.edit_text("Приглашение недействительно или устарело.")
        return await c.answer()
    if action == "trust_no":
        await c.message.edit_text("Ты отказался(ась). Ничего не сохранено.")
        try:
            await bot.send_message(inv["uid"], "Человек отказался быть доверенным. Можно пригласить кого-то другого.")
        except Exception:
            pass
        return await c.answer()
    name = (c.from_user.first_name or "Без имени")[:64]
    db.set_trusted(inv["uid"], c.from_user.id, name)
    code = db.recovery_code(inv["uid"])
    await c.message.edit_text("Готово, ты доверенный человек. Код восстановления — в следующем сообщении." if code else
                              "Готово, ты доверенный человек. Код восстановления пришлёт сам владелец дневника — "
                              "бот его не знает и не хранит.")
    if code:
        await bot.send_message(c.from_user.id, f"🔐 Код восстановления: <code>{code}</code>\n\n" + TRUST_RULES,
                               parse_mode="HTML")
    try:
        await bot.send_message(inv["uid"], f"✅ {name} теперь твой доверенный человек и хранит копию кода восстановления.")
    except Exception:
        pass
    await c.answer()


async def notify_trusted(uid: int, text: str) -> None:
    t = db.get_trusted(uid)
    if t:
        try:
            await bot.send_message(t["chat"], text, parse_mode="HTML")
        except Exception:
            log.warning("trusted notify failed")


PSY_EXPLAIN = (
    "Тебя приглашают посмотреть личный дневник — обычно так делают для специалиста.\n\n"
    "Что это значит: если согласишься, записи владельца можно будет читать только из этого "
    "Telegram-аккаунта, через кнопку бота. Переслать доступ другому человеку нельзя. "
    "Владелец может закрыть доступ в любой момент — бот тебе об этом сообщит.")


@dp.message(CommandStart(deep_link=True, magic=F.args.startswith("psy_")))
async def cmd_start_psy(m: Message):
    code = m.text.split(maxsplit=1)[1][len("psy_"):][:64]
    inv = db.find_psy_invite(code)
    if not inv:
        return await m.answer("Приглашение недействительно или устарело. Попроси владельца дневника прислать новое.")
    if inv["uid"] == m.from_user.id:
        return await m.answer("Это приглашение нужно отправить специалисту, а не открывать самому 🙂")
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Принять", callback_data="psyok:" + code),
        InlineKeyboardButton(text="Отказаться", callback_data="psyno:" + code)]])
    await m.answer(PSY_EXPLAIN, reply_markup=kb)


def psy_open_kb(short_id: str) -> InlineKeyboardMarkup | None:
    if not WEBAPP_URL:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Открыть дневник", web_app=WebAppInfo(url=f"{WEBAPP_URL}/p/{short_id}"))]])


@dp.callback_query(F.data.startswith("psyok:") | F.data.startswith("psyno:"))
async def cb_psy(c: CallbackQuery):
    action, code = c.data.split(":", 1)
    inv = db.find_psy_invite(code)
    if not inv:
        await c.message.edit_text("Приглашение недействительно или устарело.")
        return await c.answer()
    if inv["uid"] == c.from_user.id:
        await c.message.edit_text("Своё приглашение принять нельзя — его нужно отправить специалисту.")
        return await c.answer()
    if action == "psyno":
        db.decline_psy_invite(code)
        await c.message.edit_text("Ты отказался(ась). Доступа к дневнику нет.")
        try:
            await bot.send_message(inv["uid"], "Специалист отказался от доступа к дневнику. Можно создать новое приглашение.")
        except Exception:
            pass
        return await c.answer()
    name = (c.from_user.first_name or "Без имени")[:64]
    got = db.accept_psy_invite(code, c.from_user.id, name)
    if not got:
        await c.message.edit_text("Приглашение недействительно или устарело.")
        return await c.answer()
    await c.message.edit_text("Готово, доступ открыт. Дневник открывается кнопкой ниже — только из этого аккаунта.",
                              reply_markup=psy_open_kb(got["id"]))
    try:
        await bot.send_message(inv["uid"], f"✅ {name} принял(а) доступ к дневнику.")
    except Exception:
        pass
    await c.answer()


@dp.message(CommandStart())
async def cmd_start(m: Message):
    if not allowed(m.from_user.id):
        return await m.answer("Это личный дневник, доступ закрыт.")
    db.ensure_user(m.from_user.id)
    touch(m.from_user.id)
    text = ("Привет! Это твой дневник.\n\n"
            "• Открой дневник кнопкой ниже или через кнопку меню слева от поля ввода.\n"
            "• Голосовую или текст можно отправить сюда — бот спросит, к какой записи их добавить.\n"
            "• /reminders — включить или выключить напоминания.\n"
            "• /help — как всё устроено и политика конфиденциальности.")
    kb = open_kb()
    # язык ещё не выбран, но Telegram на украинском — первое приветствие сразу по-украински
    if db.get_lang(m.from_user.id) is None and (m.from_user.language_code or "").startswith("uk"):
        text, kb = uk_bot.tr(text), uk_kb(kb)
    await m.answer(text, reply_markup=kb)


@dp.message(Command("resetpin"))
async def cmd_resetpin(m: Message):
    await m.answer(
        "Сбросить PIN можно только кодом восстановления — так никто, у кого в руках твой телефон, "
        "не откроет и не удалит записи.\n\n"
        "Открой дневник → на экране PIN нажми «Забыл PIN» → введи код.\n"
        "Нет кода? Попроси его у доверенного человека — голосом или лично.\n"
        "Нет ни кода, ни доверенного — записи остаются закрытыми, но никуда не деваются.",
        reply_markup=open_kb())


@dp.message(Command("help", "privacy"))
async def cmd_help(m: Message):
    url = help_url()
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Как всё устроено", url=url)]]) if url else None
    await m.answer("Как работает дневник, PIN, код восстановления, доверенный человек, доступ для специалиста "
                   "и что происходит с данными — всё на одной странице.", reply_markup=kb)


@dp.message(Command("stats"))
async def cmd_stats(m: Message):
    if m.from_user.id not in ADMINS:
        return
    await m.answer(stats_text(datetime.now(TZ), today=True))


def stats_text(now: datetime, today: bool = False) -> str:
    """Сводка за сегодня (для /stats) или за вчера (ежедневная рассылка)."""
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if not today:
        day0 -= timedelta(days=1)
    day1 = day0 + timedelta(days=1)
    s = db.stats(day0.strftime("%Y-%m-%d"), (day0 - timedelta(days=6)).strftime("%Y-%m-%d"),
                 int(day0.timestamp() * 1000), int(day1.timestamp() * 1000), ADMINS)
    title = "Сегодня" if today else "Вчера"
    return (f"📊 Статистика · {title}, {day0.strftime('%d.%m')}\n\n"
            f"Пользователей всего: {s['users']}\n"
            f"Новых: {s['new']}\n"
            f"Активных за день: {s['dau']}\n"
            f"Активных за 7 дней: {s['wau']}\n"
            f"Записей за день: {s['entries']}\n"
            f"Записей всего: {s['entries_total']} (в процессе: {s['open']})\n"
            f"{errors_line(day0.timestamp(), day1.timestamp())}")


def errors_line(t0: float, t1: float) -> str:
    try:
        c = errlog.counts(t0, t1)
    except Exception:
        log.exception("error counts failed")
        return "Ошибок за сутки: не удалось посчитать"
    return (f"Ошибок за сутки: {c['server'] + c['client'] + c['proxy']} "
            f"(сервер {c['server']} / приложение {c['client']} / 502 {c['proxy']})")


# ---------------------------------------------------------------- патчноуты в канал

PATCH_DIR = Path(DB_PATH).parent / "patchnote"


def patch_stats() -> dict:
    now = datetime.now(TZ)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return db.stats(day0.strftime("%Y-%m-%d"), (day0 - timedelta(days=6)).strftime("%Y-%m-%d"),
                    int(day0.timestamp() * 1000), int((day0 + timedelta(days=1)).timestamp() * 1000), ADMINS)


async def patch_send(force: bool = False) -> str:
    try:
        return await patchnote.send(bot, db, PATCH_DIR, patch_stats, force)
    except Exception as e:
        log.warning("patchnote failed: %s", e)
        return "ошибка отправки: " + type(e).__name__


async def patch_connect(chat_id: int) -> None:
    db.set_meta("patch_chat", str(chat_id))
    db.set_meta("patch_last", "")
    try:
        await bot.send_message(chat_id, "✅ Канал подключён. Сюда будут приходить патчноуты после каждого обновления.")
    except Exception:
        log.warning("patch channel hello failed")
    await patch_send()


@dp.my_chat_member()
async def on_my_member(u: ChatMemberUpdated):
    """Разработчик добавил бота админом в канал — подключаем его для патчноутов."""
    if (u.chat.type == "channel" and u.from_user and u.from_user.id in ADMINS
            and u.new_chat_member.status == "administrator"):
        await patch_connect(u.chat.id)


@dp.channel_post()
async def on_patch_cmd(m: Message):
    """Подключить канал: команда /patchnotes или, пока канал не подключён, любое сообщение в нём
    (только если разработчик — админ этого канала)."""
    is_cmd = (m.text or "").startswith("/patchnotes")
    if not is_cmd and db.get_meta("patch_chat"):
        return
    if not db.get_meta("patch_chat"):
        db.set_meta("patch_candidate", str(m.chat.id))  # чтобы подключить вручную с сервера
    try:
        admins = {a.user.id for a in await bot.get_chat_administrators(m.chat.id)}
    except Exception as e:
        log.warning("patch channel: не получил админов канала: %s", type(e).__name__)
        return
    if not admins & ADMINS:
        log.warning("patch channel: среди админов канала нет никого из ADMIN_IDS "
                    "(админов %d, ADMIN_IDS %d, ALLOWED %d)", len(admins), len(ADMINS), len(ALLOWED))
        return
    if is_cmd:
        try:
            await m.delete()
        except Exception:
            pass
    await patch_connect(m.chat.id)


@dp.message(Command("patchnote"))
async def cmd_patchnote(m: Message):
    """Разработчику: отправить последний патчноут в канал ещё раз."""
    if m.from_user.id not in ADMINS:
        return
    await m.answer("Патчноут: " + await patch_send(force=True))


async def patch_on_start() -> None:
    await asyncio.sleep(5)
    res = await patch_send()
    if res == "канал не подключён" and (PATCH_DIR / "patchnote.json").exists() \
            and db.get_meta("patch_hint2") != "1":
        for a in ADMINS:
            try:
                await bot.send_message(a, "🛠 Патчноут готов, но канал ещё не подключён.\n"
                                          "Напиши в своём канале (где бот админ) команду /patchnotes — "
                                          "бот подключит канал и пришлёт туда сводку.")
                db.set_meta("patch_hint2", "1")
            except Exception as e:
                log.warning("patch hint failed (разработчик нажал Start в боте?): %s", type(e).__name__)


@dp.message(Command("reminders"))
async def cmd_reminders(m: Message):
    if not allowed(m.from_user.id):
        return
    db.ensure_user(m.from_user.id)
    on = not bool(db.get_user(m.from_user.id)["reminders"])
    db.set_reminders(m.from_user.id, on)
    await m.answer("Напоминания включены 🔔" if on else "Напоминания выключены 🔕")


# Тестовый режим (только ADMINS): голосовые и текст из чата разбираются, но никуда не сохраняются.
# Окно [начало, конец) лежит в базе и сверяется с временем отправки сообщения (m.date), поэтому перезапуск бота
# режим не сбрасывает, а сообщение, дошедшее с опозданием, остаётся тестовым.
TEST_MIN = 30
TEST_MARK = "🧪 Тест, в дневник не сохранено"


def in_test(m: Message) -> bool:
    return m.from_user.id in ADMINS and db.in_test(m.from_user.id, int(m.date.timestamp()))


@dp.message(Command("test"))
async def cmd_test(m: Message):
    """Служебная, в список команд не входит. Остальным — тишина, как на любую неизвестную команду."""
    uid = m.from_user.id
    if uid not in ADMINS or not allowed(uid):
        return
    sent = int(m.date.timestamp())
    if in_test(m):
        db.set_test_end(uid, sent)
        return await m.answer("Тестовый режим выключен. Голосовые и текст снова сохраняются в дневник.")
    end = max(sent, int(time.time())) + TEST_MIN * 60
    db.set_test(uid, sent, end)
    await m.answer(f"🧪 Тестовый режим включён до {hhmm(end * 1000)}.\n"
                   "Голосовые и текст, которые ты пришлёшь сюда, в дневник не попадут.\n"
                   "Выключить раньше: /test. Потом всё снова будет сохраняться.")


E2E_SAVED = "Сохранил под замок. Куда добавить?"
PLAIN_SAVED = "Сохранил. Куда добавить?"
E2E_NO_LOCK = "Не получилось сохранить: открой дневник и попробуй ещё раз."
BIND_LATER = "Ждёт в дневнике, в блоке «Из чата» — там выберешь запись."
LOCK_SUFFIX = " Появится, когда откроешь дневник."


def to_inbox(uid: int, obj: dict) -> str | None:
    """Входящее из чата → ждёт, пока пользователь выберет запись (кнопкой в чате или в дневнике).
    E2E: запечатано «замком» пользователя, сервер видит только id и время.
    Обычный аккаунт: зашифровано ключом сервера, как записи."""
    touch(uid)
    o = {**obj, "t": now_ms()}
    return db.inbox_put(uid, o) if db.is_e2e(uid) else db.inbox_put_plain(uid, o)


def today_start_ms() -> int:
    return int(datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


def hhmm(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, TZ).strftime("%H:%M")


def bind_kb(uid: int, iid: str) -> InlineKeyboardMarkup:
    """Кнопки «куда добавить»: до 3 сегодняшних незавершённых записей (только время — текст не раскрываем)."""
    rows = [[InlineKeyboardButton(text=f"К записи {hhmm(e['ts'])} (в процессе)", callback_data=f"vb:{iid}:{e['id']}")]
            for e in db.open_since(uid, today_start_ms(), 3)]
    rows.append([InlineKeyboardButton(text="Новая запись", callback_data=f"vb:{iid}:new")])
    rows.append([InlineKeyboardButton(text="Решу в дневнике", callback_data=f"vb:{iid}:later")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def apply_inbox(uid: int, iid: str, target: str) -> dict | None:
    """Обычный аккаунт: влить входящее в выбранную запись (target = id записи или "new"). Возвращает {id, ts, created}."""
    item = db.inbox_get(uid, iid)
    if not item or not item["enc"]:
        return None
    o = item["data"] or {}
    created = target == "new"
    if created:
        eid, e = new_id(), {"ts": o.get("t") or now_ms(), "open": True, "level": None}
    else:
        e = db.get_entry(uid, target)
        if not e:
            return None
        eid = e.pop("id")
    if o.get("k") == "voice":
        v = {"tg": o.get("tg"), "kind": o.get("kind") or "voice", "dur": o.get("dur") or 0, "chat": 1}
        if o.get("text"):
            v["text"] = o["text"]
            e["log"] = [*(x for x in e.get("log", []) if isinstance(x, dict)),
                        {"t": o.get("tt") or now_ms(), "k": "voice", "v": o["text"], "dur": v["dur"]}]
            if created and not e.get("sit"):
                e["sit"] = short(o["text"], 120)
        e["voice"] = [*(x for x in e.get("voice", []) if isinstance(x, dict)), v]
    else:
        key = "sit" if created else "note"
        e[key] = ", ".join(x for x in [e.get(key, ""), o.get("v", "")] if x)
    db.put_entry(uid, eid, e)
    db.inbox_delete(uid, [iid])
    return {"id": eid, "ts": e.get("ts") or now_ms(), "created": created}


def bind_inbox(uid: int, iid: str, target: str) -> dict:
    """Общая логика выбора (кнопка в чате и /api/inbox/attach). target: id записи / "new" / "" (решу в дневнике)."""
    if target not in ("", "new") and not db.entry_meta(uid, target):
        return {"ok": False}
    if db.is_e2e(uid):  # сервер не открывает входящее — только помечает, куда его влить приложению
        return {"ok": db.inbox_set_target(uid, iid, target), "e2e": True}
    if not target:
        return {"ok": db.inbox_set_target(uid, iid, "")}
    r = apply_inbox(uid, iid, target)
    return {"ok": bool(r), **(r or {})}


@dp.message(F.voice | F.audio | F.video_note)
async def on_voice(m: Message):
    if not allowed(m.from_user.id):
        return
    uid = m.from_user.id
    media = m.voice or m.audio or m.video_note
    kind = "voice" if m.voice else "audio" if m.audio else "video_note"
    dur = int(getattr(media, "duration", 0) or 0)
    if in_test(m):   # решается здесь один раз: дальше режим уже не перепроверяется
        if transcribe.enabled():
            chat_voice(voice_to_text(m, "", media.file_id, dur, test=True))
        else:
            await m.reply(f"{TEST_MARK}.\nРасшифровка голосовых выключена.")
        return
    e2e = db.is_e2e(uid)
    iid = to_inbox(uid, {"k": "voice", "tg": media.file_id, "kind": kind, "dur": dur})
    if not iid:
        await m.reply(E2E_NO_LOCK)
        return
    await m.reply(E2E_SAVED if e2e else PLAIN_SAVED, reply_markup=bind_kb(uid, iid))
    if transcribe.enabled():
        if e2e:
            CHAT_JOBS[(uid, iid)] = {"text": None, "drop": False, "exp": 0.0}
        chat_voice(voice_to_text(m, iid, media.file_id, dur))


# Голосовые из чата. Модель считает по одной, поэтому от одного человека в общую очередь идёт одна голосовая за раз:
# пачка от одного не задерживает остальных, а звук скачивается, только когда дошла очередь.
CHAT_TASKS: set[asyncio.Task] = set()      # ссылки: без них сборщик мусора может убрать ждущую задачу
CHAT_TURN: dict[int, asyncio.Lock] = {}    # uid -> очередь человека
# E2E: (uid, id голосовой) -> {text: id её расшифровки, drop: голосовую удалили, exp}. Только id и только в памяти:
# содержимое сервер не видит, а текст удалённой голосовой не должен прийти в дневник отдельным сообщением.
CHAT_JOBS: dict[tuple[int, str], dict] = {}


def chat_voice(work) -> None:
    t = asyncio.create_task(work)
    CHAT_TASKS.add(t)
    t.add_done_callback(CHAT_TASKS.discard)


def chat_drop(uid: int, ids: list[str]) -> list[str]:
    """Человек удалил голосовые. Вернёт id их расшифровок, если те уже во входящих; ещё не готовые не сохраним."""
    now = time.time()
    for k in [k for k, j in CHAT_JOBS.items() if j["exp"] and j["exp"] < now]:
        del CHAT_JOBS[k]
    out = []
    for job in filter(None, (CHAT_JOBS.get((uid, i)) for i in ids)):
        job["drop"] = True
        if job["text"]:
            out.append(job["text"])
    return out


async def chat_hear(m: Message, file_id: str) -> str:
    uid = m.from_user.id
    turn = CHAT_TURN.setdefault(uid, asyncio.Lock())
    try:
        async with turn:
            f = await bot.get_file(file_id)
            buf = await bot.download_file(f.file_path)
            return await transcribe.transcribe(buf.read(), db.get_lang(uid) or "ru")
    except Exception:
        log.exception("voice download failed")
        return ""
    finally:
        if not turn.locked() and not getattr(turn, "_waiters", None):
            CHAT_TURN.pop(uid, None)


VOICE_GONE = "Голосовой в дневнике уже нет, поэтому текст туда не попал."


async def voice_to_text(m: Message, iid: str, file_id: str, dur: int, test: bool = False) -> None:
    """Скачивает голосовую, расшифровывает на сервере и дописывает текст к ней.
    E2E: звук и текст только в памяти; текст сразу запечатывается во входящие (приложение само прикрепит рядом с голосовой).
    Обычный аккаунт: если голосовая ещё ждёт выбора — текст ложится к ней во входящие, иначе — в запись, куда её прикрепили.
    test — только показать текст, ничего не сохраняя."""
    uid = m.from_user.id
    status = None
    try:
        status = await m.answer("🎤 Расшифровываю голосовое… Обычно это минута-две, длинное — дольше.")
    except Exception as e:  # не дошло сообщение о ходе — расшифровать всё равно надо
        log.warning("voice status not sent: %s", type(e).__name__)

    async def say(t: str) -> None:
        await (status.edit_text(t) if status else m.answer(t))

    text = await chat_hear(m, file_id)
    if test:
        await say(f"{TEST_MARK}.\n" + (f"{transcribe.label(dur)}:\n«{text[:3500]}»" if text
                                       else "Не получилось расшифровать голосовое."))
        return
    if not text:
        CHAT_JOBS.pop((uid, iid), None)
        await say("Не получилось расшифровать голосовое — сама голосовая сохранена.")
        return
    shown = f"{transcribe.label(dur)}:\n«{text[:3500]}»\n\n"
    if db.is_e2e(uid):  # именно сейчас: пока ждали, человек мог включить шифрование или удалить аккаунт
        job = CHAT_JOBS.get((uid, iid), {})
        if job.get("drop"):
            del CHAT_JOBS[(uid, iid)]
            await say(shown + VOICE_GONE)
            return
        saved = to_inbox(uid, {"k": "voice_text", "tg": file_id, "v": text, "dur": dur})
        del text
        job.update(text=saved, exp=time.time() + VOICE_TTL)
        await say(shown + ("Текст сохранил под замок, он будет рядом с голосовой." if saved else E2E_NO_LOCK))
        return
    CHAT_JOBS.pop((uid, iid), None)
    item, kept = db.inbox_get(uid, iid), True
    if item and item["enc"]:
        db.inbox_update_plain(uid, iid, {**(item["data"] or {}), "text": text, "tt": now_ms()})
    else:
        for e in db.list_entries(uid):
            vs = [v for v in e.get("voice", []) if isinstance(v, dict) and v.get("tg") == file_id]
            if not vs:
                continue
            eid = e.pop("id")
            for v in vs:
                v["text"] = text
            e["log"] = [*(x for x in e.get("log", []) if isinstance(x, dict)), {"t": now_ms(), "k": "voice", "v": text, "dur": dur}]
            if not e.get("sit"):
                e["sit"] = short(text, 120)
            db.put_entry(uid, eid, e)
            break
        else:
            kept = False
    await say(shown + ("Текст будет рядом с голосовой." if kept else VOICE_GONE))


@dp.message(F.text & ~F.text.startswith("/"))
async def on_text(m: Message):
    if not allowed(m.from_user.id):
        return
    if in_test(m):
        await m.reply(TEST_MARK)
        return
    uid = m.from_user.id
    iid = to_inbox(uid, {"k": "text", "v": m.text.strip()[:4000]})
    if not iid:
        await m.reply(E2E_NO_LOCK)
        return
    await m.reply(E2E_SAVED if db.is_e2e(uid) else PLAIN_SAVED, reply_markup=bind_kb(uid, iid))


@dp.callback_query(F.data.startswith("vb:"))
async def cb_bind(c: CallbackQuery):
    uid = c.from_user.id
    _, iid, target = (c.data.split(":", 2) + ["", ""])[:3]
    target = "" if target == "later" else target
    meta = db.entry_meta(uid, target) if target not in ("", "new") else None
    r = bind_inbox(uid, iid, target)
    if not r["ok"]:
        await c.message.edit_text("Не нашёл это сообщение или запись — открой дневник, оно ждёт в блоке «Из чата».",
                                  reply_markup=open_kb())
        return await c.answer()
    if not target:
        text = BIND_LATER
    elif target == "new":
        text = "Добавлено в новую запись «в процессе»."
    else:
        text = f"Добавлено к записи {hhmm(meta['ts'])}."
    if r.get("e2e") and target:
        text += LOCK_SUFFIX
    await c.message.edit_text(text, reply_markup=open_kb())
    await c.answer()


@dp.errors()
async def on_bot_error(event: ErrorEvent):
    """Падение обработчика бота → errors.log: только команда/тип события, без текста и ID."""
    u = event.update
    if u.message:
        t = u.message.text or ""
        what = t.split()[0].split("@")[0][:32] if t.startswith("/") else f"message:{u.message.content_type}"
    elif u.callback_query:
        what = "callback:" + (u.callback_query.data or "").split(":")[0][:20]
    else:
        what = u.event_type
    log.error("bot %s: %s", what, type(event.exception).__name__, exc_info=event.exception)
    return True


# ---------------------------------------------------------------- API

# Разблокировка PIN-кодом: токен сессии живёт в памяти 15 минут с последнего действия.
SESSIONS: dict[str, tuple[str, float]] = {}
SESSION_IDLE = 15 * 60
PIN_FREE = {"/api/state", "/api/pin/unlock", "/api/pin/recover", "/api/lang"}


def session_ok(request) -> bool:
    tok = request.headers.get("X-Pin-Token", "")
    s = SESSIONS.get(tok)
    if not s or s[0] != db.h(request["uid"]) or s[1] < time.time():
        return False
    SESSIONS[tok] = (s[0], time.time() + SESSION_IDLE)
    return True


def drop_sessions(h: str) -> None:
    for k in [k for k, v in SESSIONS.items() if v[0] == h]:
        SESSIONS.pop(k, None)


def route_name(request: web.Request) -> str:
    """Шаблон пути без данных: /api/entries/{id}, /s/{token}."""
    try:
        return request.match_info.route.resource.canonical
    except Exception:
        return errlog.scrub(request.path)


@web.middleware
async def errors_mw(request: web.Request, handler):
    """Необработанное исключение в обработчике → errors.log (метод и шаблон пути) и ответ 500."""
    try:
        return await handler(request)
    except (web.HTTPException, asyncio.CancelledError):
        raise
    except Exception as e:
        log.error("web %s %s: %s", request.method, route_name(request), type(e).__name__, exc_info=True)
        if request.path.startswith("/api/"):
            return web.json_response({"error": "server"}, status=500)
        return web.Response(text="Ошибка сервера. Попробуй ещё раз.", status=500)


# Ошибки JavaScript из мини-приложения: без авторизации, с лимитами размера и частоты.
CLIENTLOG_MAX = 4096
CLIENTLOG_RATE: dict[str, list[float]] = {}   # ключ — IP, только в памяти, в журнал не пишется
CLIENTLOG_FIELDS = {"msg": 300, "src": 120, "ver": 20, "plat": 20, "tgv": 10, "scr": 20, "kind": 12}


def clientlog_allowed(key: str) -> bool:
    now = time.time()
    if len(CLIENTLOG_RATE) > 5000:
        CLIENTLOG_RATE.clear()
    for k, per, lim in ((key, 600, 20), ("*", 3600, 300)):
        q = [t for t in CLIENTLOG_RATE.get(k, []) if t > now - per]
        if len(q) >= lim:
            CLIENTLOG_RATE[k] = q
            return False
        CLIENTLOG_RATE[k] = q + [now]
    return True


async def api_clientlog(request):
    if request.content_length is None or request.content_length > CLIENTLOG_MAX:
        return web.Response(status=413)
    ip = ratelimit.client_ip(request)  # XFF — только от Caddy, иначе адрес подделывается
    if not clientlog_allowed(ip):
        return web.Response(status=429)
    try:
        d = json.loads(await request.text())
    except Exception:
        return web.Response(status=400)
    if not isinstance(d, dict):
        return web.Response(status=400)
    errlog.client_error({k: str(d.get(k) or "")[:n] for k, n in CLIENTLOG_FIELDS.items()} | {"srv": GIT_COMMIT})
    return web.Response(status=204)


@web.middleware
async def auth_mw(request: web.Request, handler):
    if not request.path.startswith("/api/") or request.path == "/api/clientlog" or request.path.startswith("/api/s/"):
        return await handler(request)  # /api/s/{token} — страница психолога, без Telegram
    user = validate_init_data(request.headers.get("X-Telegram-Init-Data", ""), BOT_TOKEN)
    if not user:  # без подписи Telegram API для посторонних «не существует»
        raise web.HTTPNotFound()
    if request.path.startswith("/api/psy/"):  # психолог: только подпись Telegram, без PIN и белого списка
        request["uid"] = user["id"]
        request["locked"] = False
        return await handler(request)
    if not allowed(user["id"]):
        return web.json_response({"error": "forbidden"}, status=403)
    request["uid"] = user["id"]
    db.ensure_user(user["id"])
    touch(user["id"])
    request["locked"] = db.has_pin(user["id"]) and not session_ok(request)
    if request["locked"] and request.path not in PIN_FREE:
        return web.json_response({"error": "locked"}, status=423)
    return await handler(request)


async def read_json(request: web.Request, max_body: int = MAX_BODY):
    if request.content_length and request.content_length > max_body:
        raise web.HTTPRequestEntityTooLarge(max_size=max_body, actual_size=request.content_length)
    try:
        return await request.json()
    except json.JSONDecodeError:
        raise web.HTTPBadRequest(text="bad json")


def clean_entry(d: dict) -> dict:
    if not isinstance(d, dict):
        raise web.HTTPBadRequest(text="entry must be object")
    if len(json.dumps(d, ensure_ascii=False)) > 100_000:
        raise web.HTTPRequestEntityTooLarge(max_size=100_000, actual_size=0)
    return d


def valid_id(eid: str) -> str:
    if not eid or len(eid) > 64 or not all(c.isalnum() or c in "-_" for c in eid):
        raise web.HTTPBadRequest(text="bad id")
    return eid


def share_view(x: dict) -> dict:
    x = dict(x)
    tok = x.pop("token", None)
    if x.get("kind") == "link" and tok and WEBAPP_URL:  # ссылка для браузера: владельцу нужна, чтобы скопировать снова
        x["url"] = f"{WEBAPP_URL}/s/{tok}"
    return x


async def api_state(request):
    uid = request["uid"]
    if request["locked"]:
        return web.json_response({"locked": True})
    u = db.get_user(uid)
    st = {"entries": db.list_entries(uid), "quick": db.get_quick(uid),
          "reminders": bool(u["reminders"]), "pin": bool(u["pin"]), "retain": u["retain"],
          "trash_days": u["trash_days"], "trash": db.trash_count(uid),
          "trusted": (db.get_trusted(uid) or {}).get("name"),
          "invite": bool(u["invite"] and (u["invite_exp"] or 0) > time.time()),
          "shares": [share_view(x) for x in db.list_shares(uid)], "audio": db.voice_list(uid)}
    if u["e2e"]:
        # записи — шифротекст клиента; legacy — то, что бот успел записать по-старому (клиент перешифрует)
        st.update(db.e2e_keys(uid), e2e=True, legacy=st["entries"], entries=db.list_blobs(uid), inbox=db.inbox_list(uid))
    elif e2e_allowed(uid):
        st["e2e_offer"] = True
    if not u["e2e"]:
        inbox = db.inbox_list(uid)  # необработанное из чата (ждёт выбора записи)
        if inbox:
            st["inbox"] = inbox
    return web.json_response(st)


def _blob(v, n: int = BLOB_MAX) -> str:
    if not isinstance(v, str) or not v or len(v) > n:
        raise web.HTTPBadRequest(text="bad blob")
    return v


def _reset(v) -> str:
    if not isinstance(v, str) or len(v) != 64 or any(c not in "0123456789abcdef" for c in v.lower()):
        raise web.HTTPBadRequest(text="bad reset")
    return v.lower()


def _kdf(v) -> dict:
    if (not isinstance(v, dict) or v.get("alg") != "PBKDF2-SHA256" or not isinstance(v.get("iter"), int)
            or not 100_000 <= v["iter"] <= 10_000_000):
        raise web.HTTPBadRequest(text="bad kdf")
    return {"alg": v["alg"], "iter": v["iter"], "salt": _blob(v.get("salt"), 100)}


def _blob_entry(e) -> dict:
    if not isinstance(e, dict) or not isinstance(e.get("ts"), int):
        raise web.HTTPBadRequest(text="bad entry")
    return {"id": valid_id(str(e.get("id", ""))), "ts": e["ts"], "open": bool(e.get("open")), "blob": _blob(e.get("blob"))}


async def api_e2e_setup(request):
    """Переход на шифрование на устройстве: всё уже зашифровано в браузере, сервер только сохраняет."""
    uid = request["uid"]
    if not e2e_allowed(uid):
        raise web.HTTPForbidden(text="e2e off")
    body = await read_json(request, E2E_MAX_BODY)
    keys = {"wrapped_dek": _blob(body.get("wrapped_dek"), 1000), "kdf": _kdf(body.get("kdf")),
            "pubkey": _blob(body.get("pubkey"), 300), "priv_enc": _blob(body.get("priv_enc"), 2000)}
    quick = _blob(body["quick"]) if body.get("quick") is not None else None
    entries = [_blob_entry(e) for e in (body.get("entries") or [])[:20000]]
    try:
        n = db.e2e_setup(uid, keys, _reset(body.get("reset")), quick, entries)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=409)
    log.info("e2e setup done (%d entries)", n)
    return web.json_response({"ok": True, "entries": n})


async def api_e2e_rewrap(request):
    """«Сменить код»: новая обёртка ключа. Старый код перестаёт работать."""
    uid = request["uid"]
    if not db.is_e2e(uid):
        raise web.HTTPConflict(text="not e2e")
    body = await read_json(request)
    db.e2e_rewrap(uid, _blob(body.get("wrapped_dek"), 1000), _kdf(body.get("kdf")), _reset(body.get("reset")))
    return web.json_response({"ok": True})


async def api_inbox_delete(request):
    """Приложение влило входящие в записи (уже перешифрованы ключом пользователя) — удалить запечатанные.
    drop — человек сам удалил сообщение: расшифровка этой голосовой, готовая или будущая, тоже не нужна."""
    body = await read_json(request)
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or len(ids) > 500 or not all(isinstance(i, str) and 0 < len(i) <= 40 for i in ids):
        raise web.HTTPBadRequest(text="bad ids")
    extra = chat_drop(request["uid"], ids) if body.get("drop") is True else []
    return web.json_response({"ok": True, "deleted": db.inbox_delete(request["uid"], ids + extra)})


async def api_inbox_attach(request):
    """«Прикрепить к…» в блоке «Из чата»: target = id записи / "new" / "" (оставить в блоке)."""
    body = await read_json(request)
    iid = body.get("id") if isinstance(body, dict) else None
    target = body.get("target", "") if isinstance(body, dict) else None
    if not (isinstance(iid, str) and 0 < len(iid) <= 40 and isinstance(target, str) and len(target) <= 40):
        raise web.HTTPBadRequest(text="bad id")
    r = bind_inbox(request["uid"], iid, target)
    if not r["ok"]:
        raise web.HTTPNotFound(text="not found")
    return web.json_response(r)


async def api_pin_unlock(request):
    body = await read_json(request)
    ok, wait = db.check_pin(request["uid"], str(body.get("pin", ""))[:12])
    if not ok:
        return web.json_response({"error": "wrong", "wait": wait}, status=403)
    tok = secrets.token_urlsafe(24)
    SESSIONS[tok] = (db.h(request["uid"]), time.time() + SESSION_IDLE)
    return web.json_response({"token": tok})


async def api_pin_set(request):
    uid = request["uid"]
    pin = str((await read_json(request)).get("pin", ""))
    if not (pin.isdigit() and 4 <= len(pin) <= 8):
        raise web.HTTPBadRequest(text="PIN: 4–8 цифр")
    code = db.set_pin(uid, pin)
    drop_sessions(db.h(uid))
    tok = secrets.token_urlsafe(24)
    SESSIONS[tok] = (db.h(uid), time.time() + SESSION_IDLE)
    if code is None:  # E2E: код восстановления не зависит от PIN
        return web.json_response({"ok": True, "token": tok})
    await notify_trusted(uid, f"🔐 Код восстановления обновился. Новый код: <code>{code}</code>\n"
                              "Старый больше не работает.\n\n" + TRUST_RULES)
    return web.json_response({"ok": True, "token": tok, "code": code})


async def api_pin_delete(request):
    uid = request["uid"]
    db.set_pin(uid, None)
    drop_sessions(db.h(uid))
    if db.is_e2e(uid):  # код восстановления нужен и без PIN — доверенный остаётся
        return web.json_response({"ok": True})
    await notify_trusted(uid, "PIN-код в дневнике выключен — код восстановления больше не нужен, его можно удалить. "
                              "Ты больше не доверенный человек.")
    db.clear_trusted(uid)
    return web.json_response({"ok": True})


async def api_pin_recover(request):
    uid = request["uid"]
    body = await read_json(request)
    e2e = db.is_e2e(uid)
    if e2e:  # E2E: приходит не код, а reset = HKDF(код); из него код не восстановить
        reset = str(body.get("reset", ""))[:64]
        ok, wait = db.check_reset(uid, reset) if len(reset) == 64 else (False, 0)
    else:
        ok, wait = db.check_recovery(uid, str(body.get("code", ""))[:40])
    if not ok:
        return web.json_response({"error": "wrong", "wait": wait}, status=403)
    db.set_pin(uid, None)
    drop_sessions(db.h(uid))
    if e2e:
        await notify_trusted(uid, "ℹ️ PIN-код в дневнике сбросили кодом восстановления.")
        try:
            await bot.send_message(uid, "🔓 PIN-код сброшен кодом восстановления. Если это был не ты — "
                                        "срочно поставь новый PIN в настройках дневника.")
        except Exception:
            pass
        return web.json_response({"ok": True})
    await notify_trusted(uid, "ℹ️ PIN-код в дневнике сбросили кодом восстановления. Если тебе позвонят и попросят код — "
                              "старый уже не работает, новый придёт, когда PIN поставят снова.")
    db.clear_trusted(uid)
    try:
        await bot.send_message(uid, "🔓 PIN-код сброшен кодом восстановления. Если это был не ты — "
                                    "срочно поставь новый PIN в настройках дневника.")
    except Exception:
        pass
    return web.json_response({"ok": True})


async def api_delete_me(request):
    uid = request["uid"]
    await notify_trusted(uid, "Владелец удалил свой дневник. Сохранённый код восстановления больше не нужен.")
    db.delete_user(uid)
    voice_drop(uid)
    drop_sessions(db.h(uid))
    return web.json_response({"ok": True})


async def api_trust_invite(request):
    uid = request["uid"]
    if not db.has_pin(uid) and not db.is_e2e(uid):
        raise web.HTTPBadRequest(text="Сначала включи PIN")
    if not BOT_USERNAME:
        raise web.HTTPServiceUnavailable(text="bot username unknown")
    tok = secrets.token_urlsafe(18)
    db.create_invite(uid, tok)
    return web.json_response({"ok": True, "link": f"https://t.me/{BOT_USERNAME}?start=trust_{tok}"})


async def api_trust_delete(request):
    uid = request["uid"]
    await notify_trusted(uid, "Тебя убрали из доверенных людей для дневника. Сохранённый код можно удалить.")
    db.clear_trusted(uid)
    return web.json_response({"ok": True})


async def api_share_create(request):
    if not WEBAPP_URL:
        raise web.HTTPServiceUnavailable(text="WEBAPP_URL не задан")
    e2e = db.is_e2e(request["uid"])  # этап 3: снимок шифрует клиент ключом из #фрагмента ссылки
    body = await read_json(request, SHARE_MAX_BODY if e2e else MAX_BODY)
    days = int(body.get("days", 30))
    exp_days = int(body.get("expires_days", 30))
    if days not in (7, 14, 30, 90, 0) or exp_days not in (1, 7, 30, 90, 0):
        raise web.HTTPBadRequest(text="bad period")
    if body.get("print"):  # PDF владельца: ссылка на сутки, без приглашения и без списка доступов
        tok = secrets.token_urlsafe(24)
        expires = int(time.time()) + 86400
        if e2e:
            sid = db.add_share(request["uid"], tok, days, expires, fmt=2, key_enc=share_blob(body.get("key_enc")),
                               blob=share_blob(body.get("blob")))
        else:
            sid = db.add_share(request["uid"], tok, days, expires)
        return web.json_response({"ok": True, "id": sid, "fmt": 2 if e2e else 1, "url": f"{WEBAPP_URL}/s/{tok}"})
    if len(db.list_shares(request["uid"])) >= 10:
        raise web.HTTPBadRequest(text="too many links")
    if body.get("link"):  # ссылка для браузера: только чтение, без Telegram, ключ расшифровки во #фрагменте
        if not e2e:  # без шифрования на устройстве снимок пришлось бы собирать серверу — так не делаем
            return web.json_response({"error": "e2e required"}, status=409)
        if exp_days not in LINK_DAYS:
            raise web.HTTPBadRequest(text="bad period")
        tok = secrets.token_urlsafe(32)  # 256 бит случайности — перебором не найти
        expires = int(time.time()) + exp_days * 86400
        sid = db.add_share(request["uid"], tok, days, expires, fmt=2, key_enc=share_blob(body.get("key_enc")),
                           blob=share_blob(body.get("blob")), kind="link")
        return web.json_response({"ok": True, "id": sid, "fmt": 2, "kind": "link", "expires": expires,
                                  "url": f"{WEBAPP_URL}/s/{tok}"})
    if not BOT_USERNAME:
        raise web.HTTPServiceUnavailable(text="bot username unknown")
    tok = secrets.token_urlsafe(24)  # внутренний id; открыть по нему ничего нельзя — только приглашение в бота
    code = secrets.token_urlsafe(16)
    expires = int(time.time()) + exp_days * 86400 if exp_days else None
    if e2e:
        blob, key_enc = share_blob(body.get("blob")), share_blob(body.get("key_enc"))
        sid = db.add_share(request["uid"], tok, days, expires, fmt=2, key_enc=key_enc, blob=blob, invite=code)
    else:
        sid = db.add_share(request["uid"], tok, days, expires, invite=code)
    invite = f"https://t.me/{BOT_USERNAME}?start=psy_{code}"
    period = f"последние {days} дней" if days else "все записи"
    try:
        await bot.send_message(request["uid"], f"Приглашение для специалиста ({period}). Перешли это сообщение специалисту — "
                               f"он(а) откроет бота и примет доступ. Приглашение одноразовое и действует 3 дня.\n{invite}",
                               disable_web_page_preview=True)
    except Exception:
        pass
    return web.json_response({"ok": True, "id": sid, "fmt": 2 if e2e else 1, "invite": invite})


SHARE_MAX_BODY = 4 * 1024 * 1024
LINK_DAYS = (1, 7, 30)  # срок жизни ссылки для браузера на выбор
SHARE_NOTIFY_MIN = int(os.environ.get("SHARE_NOTIFY_MIN", "30"))  # «👀 Ссылку открыли» — не чаще раза в N минут
TOKEN_OK = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def share_token(request) -> str | None:
    """Токен из адреса: base64url до 64 знаков. Мусор отсекаем до запроса к базе."""
    t = request.match_info.get("token", "")
    return t if 0 < len(t) <= 64 and all(c in TOKEN_OK for c in t) else None


def share_blob(v) -> str | None:
    """Блоб/ключ ссылки этапа 3: только {"v":2,"n","c"} строкой, сервер его не читает."""
    if v is None:
        return None
    try:
        d = json.loads(v) if isinstance(v, str) else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or d.get("v") != 2 or not isinstance(d.get("n"), str) or not isinstance(d.get("c"), str):
        raise web.HTTPBadRequest(text="bad blob")
    return v


async def api_share_update(request):
    """Этап 3: клиент пересобрал снимок для ссылки (после открытия приложения и после сохранения)."""
    body = await read_json(request, SHARE_MAX_BODY)
    blob = share_blob(body.get("blob")) if isinstance(body, dict) else None
    if not blob:
        raise web.HTTPBadRequest(text="blob required")
    if not db.set_share_blob(request["uid"], request.match_info["id"][:16], blob, share_blob(body.get("key_enc"))):
        raise web.HTTPNotFound()
    return web.json_response({"ok": True})


# Заголовок User-Agent присылает посторонний: сам он в сообщение не попадает, только слова из этих списков.
# Порядок важен: Edge, Opera и другие тоже называют себя Chrome, а Chrome называет себя Safari.
UA_SYSTEMS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("CrOS", "ChromeOS"),
              ("Macintosh", "Mac"), ("Linux", "Linux"))
UA_BROWSERS = ((r"Edg(?:e|A|iOS)?/", "Edge"), (r"OPR/|Opera|OPiOS/|OPT/", "Opera"), (r"YaBrowser/", "Yandex Browser"),
               (r"SamsungBrowser/", "Samsung Internet"), (r"Firefox/|FxiOS/", "Firefox"), (r"Chrome/|CriOS/", "Chrome"),
               (r"Version/\S+ (?:Mobile/\S+ )?Safari/", "Safari"))


def ua_device(ua: str) -> str:
    """Грубо: «Chrome на Windows». Нигде не хранится и в журнал не пишется."""
    ua = (ua or "")[:512]
    system = next((name for mark, name in UA_SYSTEMS if mark in ua), "")
    browser = next((name for rx, name in UA_BROWSERS if re.search(rx, ua)), "")
    if browser and system:
        return f"{browser} на {system}"
    if system:
        return f"браузер на {system}"
    return browser or "неизвестное устройство"


def link_opened_text(ua: str, now: datetime | None = None) -> str:
    """Уведомление об открытии ссылки. Своего пояса у пользователя на сервере нет, поэтому пояс подписан."""
    now = now.astimezone(TZ) if now else datetime.now(TZ)
    if TZ.key in ("Europe/Kyiv", "Europe/Kiev"):
        zone = "по киевскому времени"
    else:
        off = now.strftime("%z")
        zone = f"(UTC{off[:3]}:{off[3:]})"
    return (f"👀 Ссылку открыли (ссылка для браузера) в {now:%H:%M} {zone}.\n"
            f"Устройство: {ua_device(ua)}.\n"
            "Если это был ты, всё в порядке. Закрыть доступ можно в приложении: Ещё → Доступ для специалиста.")


async def api_share_public(request):
    """Этап 3: данные для share.html — зашифрованный снимок. Ключ в #фрагменте, сюда не приходит."""
    headers = SHARE_HEADERS
    tok = share_token(request)
    st = db.share_status(tok) if tok else None
    if st == "legacy":
        return web.json_response({"error": "legacy", "text": LEGACY_TEXT}, status=410, headers=headers)
    if st in ("expired", "revoked"):
        return web.json_response({"error": st}, status=410, headers=headers)
    s = db.open_share(tok) if st == "live" else None
    if not s or s.get("fmt") != 2:
        return web.json_response({"error": "not found"}, status=404, headers=headers)
    if s.get("kind") == "link":
        if db.link_notify_due(s["id"], SHARE_NOTIFY_MIN * 60):
            try:
                await bot.send_message(s["uid"], link_opened_text(request.headers.get("User-Agent", "")))
            except Exception:
                pass
    elif s["first_view"]:
        try:
            await bot.send_message(s["uid"], "👀 Ссылку для специалиста только что открыли впервые.")
        except Exception:
            pass
    return web.json_response({"id": s["id"], "days": s["days"], "expires": s["expires"], "blob": s["blob"],
                              "lang": db.get_lang(s["uid"]) or "ru"}, headers=headers)


async def api_share_delete(request):
    sid = request.match_info["id"][:16]
    chat = db.share_viewer_chat(request["uid"], sid)
    db.delete_share(request["uid"], sid)
    if chat:
        try:
            await bot.send_message(chat, "Доступ к дневнику закрыт владельцем.")
        except Exception:
            pass
    return web.json_response({"ok": True})


async def api_share_send(request):
    """Старые ссылки бот больше не пересылает: сервер хранит только хеш приглашения, переслать его повторно нельзя."""
    raise web.HTTPGone(text="invite is single-use: create a new one")


LEGACY_TEXT = "Эта ссылка устарела. Попросите у владельца дневника новое приглашение через бота."
PSY_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer"}
# страница /s/ и /api/s/: те же PSY_HEADERS + запрет встраивания и внешних скриптов (share.html всё грузит со своего сайта)
SHARE_HEADERS = PSY_HEADERS | {
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
                               "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'"}
GONE_TEXT = {"expired": "Срок действия ссылки истёк. Попросите у владельца дневника новую.",
             "revoked": "Владелец дневника закрыл доступ по этой ссылке."}


async def psy_page(request):
    return web.FileResponse(STATIC / "psy.html", headers=PSY_HEADERS)


async def api_psy_get(request):
    """Психолог открывает дневник из бота: доступ только тому Telegram-аккаунту, что принял приглашение."""
    s = db.psy_share(request.match_info["id"][:16], request["uid"])
    if not s:
        return web.json_response({"error": "not found"}, status=404, headers=PSY_HEADERS)
    if s["first_view"]:
        try:
            await bot.send_message(s["uid"], "👀 Специалист впервые открыл дневник.")
        except Exception:
            pass
    out = {"id": s["id"], "days": s["days"], "expires": s["expires"], "fmt": s["fmt"],
           "lang": db.get_lang(s["uid"]) or "ru"}
    if s["fmt"] == 2:
        out.update(blob=s["blob"], viewer_pub=s["viewer_pub"], psy_key=s["psy_key"])
    else:
        out["html"] = render_share_html(s)
    return web.json_response(out, headers=PSY_HEADERS)


async def api_psy_pub(request):
    """Устройство психолога присылает свой публичный ключ — владелец запечатает им ключ снимка (сервер ключ не видит)."""
    body = await read_json(request, 4096)
    pub = body.get("pub") if isinstance(body, dict) else None
    if not isinstance(pub, str) or not 40 <= len(pub) <= 200:
        raise web.HTTPBadRequest(text="bad pub")
    if not db.set_viewer_pub(request.match_info["id"][:16], request["uid"], pub):
        raise web.HTTPNotFound()
    return web.json_response({"ok": True})


async def api_share_psykey(request):
    """Владелец запечатал ключ снимка публичным ключом психолога."""
    body = await read_json(request, 8192)
    if not isinstance(body, dict) or not isinstance(body.get("pub"), str):
        raise web.HTTPBadRequest(text="bad body")
    sealed = body.get("sealed")
    try:
        d = json.loads(sealed) if isinstance(sealed, str) and len(sealed) < 4096 else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or d.get("v") != 2 or not all(isinstance(d.get(k), str) for k in ("e", "n", "c")):
        raise web.HTTPBadRequest(text="bad sealed")
    if not db.set_psy_key(request["uid"], request.match_info["id"][:16], sealed, body["pub"]):
        raise web.HTTPConflict(text="viewer key changed")
    return web.json_response({"ok": True})


async def api_put_entry(request):
    uid, eid, body = request["uid"], valid_id(request.match_info["id"]), await read_json(request)
    has_blob = isinstance(body, dict) and "blob" in body
    if db.is_e2e(uid) != has_blob:
        return web.json_response({"error": "format"}, status=409)  # старый формат у E2E (или наоборот)
    if has_blob:
        e = _blob_entry({**body, "id": eid})
        db.put_blob(uid, eid, e["ts"], e["open"], e["blob"])
    else:
        db.put_entry(uid, eid, clean_entry(body))
    return web.json_response({"ok": True})


async def api_delete_entry(request):
    # ?open=1 — отмена незаконченной записи: удаляется, только если она своя и ещё «в процессе»
    only_open = request.query.get("open") == "1"
    if not db.delete_entry(request["uid"], valid_id(request.match_info["id"]), only_open=only_open) and only_open:
        return web.json_response({"error": "not_open"}, status=404)
    return web.json_response({"ok": True})


# --- корзина: всё только по h(uid) — чужую запись не видно, не вернуть и не стереть
async def api_trash_list(request):
    uid = request["uid"]
    return web.json_response({"days": db.get_trash_days(uid), "items": db.trash_list(uid)})


async def api_trash_restore(request):
    if not db.trash_restore(request["uid"], valid_id(request.match_info["id"])):
        return web.json_response({"error": "not_found"}, status=404)
    return web.json_response({"ok": True})


async def api_trash_delete(request):
    if not db.trash_delete(request["uid"], valid_id(request.match_info["id"])):
        return web.json_response({"error": "not_found"}, status=404)
    return web.json_response({"ok": True})


async def api_trash_clear(request):
    return web.json_response({"ok": True, "n": db.trash_clear(request["uid"])})


async def api_put_quick(request):
    q = await read_json(request)
    if not isinstance(q, dict):
        raise web.HTTPBadRequest(text="quick must be object")
    if db.is_e2e(request["uid"]) != ("blob" in q):
        return web.json_response({"error": "format"}, status=409)
    if "blob" in q:
        db.set_quick_blob(request["uid"], _blob(q["blob"]))
        return web.json_response({"ok": True})
    db.set_quick(request["uid"], q)
    return web.json_response({"ok": True})


async def api_settings(request):
    body = await read_json(request)
    if "reminders" in body:
        db.set_reminders(request["uid"], bool(body["reminders"]))
    if "retain" in body:
        days = int(body["retain"])
        if days not in (0, 30, 90, 365):
            raise web.HTTPBadRequest(text="bad retain")
        db.set_retain(request["uid"], days)
    if "trash_days" in body:
        days = int(body["trash_days"])
        if days not in (0, 7, 30, 90):
            raise web.HTTPBadRequest(text="bad trash_days")
        db.set_trash_days(request["uid"], days)
    return web.json_response({"ok": True})


async def api_import(request):
    """Перенос из старой (веб) версии: JSON с entries и quick."""
    uid = request["uid"]
    if db.is_e2e(uid):  # импорт делает сам браузер (шифрует и шлёт обычными PUT)
        return web.json_response({"error": "format"}, status=409)
    body = await read_json(request)
    n = 0
    for e in body.get("entries", [])[:5000]:
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id") or new_id())
        try:
            valid_id(eid)
        except web.HTTPBadRequest:
            eid = new_id()
        e = {k: v for k, v in e.items() if k not in ("id", "saved")}
        e["voice"] = [v for v in e.get("voice", []) if isinstance(v, dict)]  # старые аудио не переносятся
        db.put_entry(uid, eid, clean_entry(e))
        n += 1
    if isinstance(body.get("quick"), dict) and not db.get_quick(uid):
        db.set_quick(uid, body["quick"])
    return web.json_response({"ok": True, "imported": n})


async def api_send_report(request):
    """Мини-апп присылает PNG отчёта, бот отправляет его в чат."""
    uid = request["uid"]
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "file":
        raise web.HTTPBadRequest(text="no file")
    data = await field.read(decode=False)
    if len(data) > 15 * 1024 * 1024:
        raise web.HTTPRequestEntityTooLarge(max_size=15 * 1024 * 1024, actual_size=len(data))
    name = field.filename or "report.png"
    caption = request.query.get("caption", "Дневник")[:200]
    # отправляем файлом, а не фото: так Telegram не пережимает и текст отчёта остаётся чётким
    await bot.send_document(uid, BufferedInputFile(data, name), caption=caption)
    return web.json_response({"ok": True})


# ---- «Сохранить на устройство»: Telegram.WebApp.downloadFile умеет качать только по https-ссылке,
# поэтому готовый файл (собран в браузере) кладём в память на пару минут. Сервер его не читает,
# на диск не пишет; ссылка случайная, живёт DL_TTL секунд.
DL_TTL = 300
DL_MAX_FILE = 15 * 1024 * 1024
DL_MAX_TOTAL = 60 * 1024 * 1024
DL_PER_USER = 3
DL_FILES: dict[str, tuple[int, float, str, str, bytes]] = {}  # tok -> (uid, expires, name, ctype, data)
DL_TYPES = {"png": "image/png", "csv": "text/csv; charset=utf-8"}


def dl_gc(now: float | None = None) -> None:
    now = now or time.time()
    for t in [t for t, v in DL_FILES.items() if v[1] < now]:
        DL_FILES.pop(t, None)


def dl_safe_name(name: str) -> str:
    base = "".join(c for c in (name or "") if c.isalnum() or c in "-_.")
    while ".." in base:
        base = base.replace("..", ".")
    base = base[:80].strip(".") or "report.png"
    return base if base.rsplit(".", 1)[-1].lower() in DL_TYPES else base + ".png"


async def api_dl_put(request):
    uid = request["uid"]
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "file":
        raise web.HTTPBadRequest(text="no file")
    data = await field.read(decode=False)
    if len(data) > DL_MAX_FILE:
        raise web.HTTPRequestEntityTooLarge(max_size=DL_MAX_FILE, actual_size=len(data))
    name = dl_safe_name(field.filename or "")
    dl_gc()
    mine = sorted((v[1], t) for t, v in DL_FILES.items() if v[0] == uid)
    for _, t in mine[:max(0, len(mine) - DL_PER_USER + 1)]:
        DL_FILES.pop(t, None)
    while DL_FILES and sum(len(v[4]) for v in DL_FILES.values()) + len(data) > DL_MAX_TOTAL:
        DL_FILES.pop(min(DL_FILES, key=lambda t: DL_FILES[t][1]), None)
    tok = secrets.token_urlsafe(24)
    DL_FILES[tok] = (uid, time.time() + DL_TTL, name, DL_TYPES[name.rsplit(".", 1)[-1].lower()], data)
    return web.json_response({"ok": True, "path": f"/dl/{tok}/{name}", "name": name, "ttl": DL_TTL})


async def dl_get(request):
    dl_gc()
    v = DL_FILES.get(request.match_info["token"])
    if not v:
        raise web.HTTPNotFound()
    _, _, name, ctype, data = v
    return web.Response(body=data, headers={
        "Content-Type": ctype, "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


async def api_send_voice(request):
    uid = request["uid"]
    if db.is_e2e(uid):  # сервер не читает запись: file_id и время присылает приложение
        body = await read_json(request)
        v = {"tg": str(body.get("tg", ""))[:300], "kind": body.get("kind")}
        entry = {"ts": body["ts"] if isinstance(body.get("ts"), int) else now_ms()}
    else:
        entry = db.get_entry(uid, valid_id(request.match_info["id"]))
        try:
            v = (entry or {}).get("voice", [])[int(request.match_info["idx"])]
        except (IndexError, ValueError):
            raise web.HTTPNotFound()
    if not isinstance(v, dict) or not v.get("tg"):
        raise web.HTTPNotFound()
    when = datetime.fromtimestamp(entry["ts"] / 1000, TZ).strftime("%d.%m %H:%M")
    caption = f"Голосовая к записи {when}"
    kind = v.get("kind")
    if kind == "audio":
        await bot.send_audio(uid, v["tg"], caption=caption)
    elif kind == "video_note":
        await bot.send_video_note(uid, v["tg"])
    else:
        await bot.send_voice(uid, v["tg"], caption=caption)
    return web.json_response({"ok": True})


def fmt_dt(ms: int) -> str:
    d = datetime.fromtimestamp(ms / 1000, TZ)
    months = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
    return f"{d.day} {months[d.month - 1]}, {d:%H:%M}"


def fmt_dur(ms: int) -> str:
    m = max(0, round(ms / 60000))
    return "меньше минуты" if m < 1 else f"{m} мин" if m < 60 else f"{m // 60} ч" + (f" {m % 60} мин" if m % 60 else "")


UA_RU = {"Серцебиття": "Сердцебиение", "Дихання": "Дыхание", "Прогулянка": "Прогулка", "Музика": "Музыка"}


def val(e: dict, a: str, b: str) -> str:
    items = [UA_RU.get(x, x) for x in (e.get(a) or []) if isinstance(x, str)]
    return ", ".join([*items, *([e[b]] if e.get(b) else [])])


DAY_BG = {1: ("Нормально", "hsl(140 55% 40%)"), 2: ("Есть фоновая тревога", "hsl(38 85% 46%)"),
          3: ("Тяжело, тревога весь день", "hsl(8 70% 46%)")}
BODY_ZONES = {"head": "голова", "throat": "горло", "neck": "шея / затылок", "shoulders": "плечи", "chest": "грудь",
              "upperback": "верх спины", "stomach": "живот", "lowerback": "поясница", "arms": "руки", "hands": "кисти",
              "legs": "ноги"}


def body_val(e: dict) -> str:
    zones = ", ".join(BODY_ZONES[z] for z in (e.get("bodyMap") or []) if isinstance(z, str) and z in BODY_ZONES)
    return " — ".join(x for x in (zones, val(e, "body", "bodyT")) if x)


def level_color(l) -> str:
    if l is None:
        return "#9aa79f"
    return f"hsl({round(140 - l * 13)} {55 + l * 2}% {44 if l > 6 else 40}%)"


LOG_LBL = {"voice": "🎤 Расшифровка голосового", "level": "Уровень", "sit": "Ситуация", "body": "Тело", "th": "Мысли", "help": "Что помогло", "note": "Комментарий"}


MONTHS_FULL = ["Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь",
               "Ноябрь", "Декабрь"]
BG_SHORT = {1: "Нормально", 2: "Есть тревога", 3: "Тяжело весь день"}


def day_key(e: dict) -> str:
    if e.get("kind") == "day" and e.get("day"):
        return str(e["day"])
    return datetime.fromtimestamp(e.get("ts", 0) / 1000, TZ).strftime("%Y-%m-%d")


def _load_lists() -> dict:
    try:
        t = (STATIC / "lists.js").read_text(encoding="utf-8")
        return json.loads(t[t.index("{"):t.rindex("}") + 1])
    except Exception:
        log.warning("lists.js not loaded")
        return {"emo": [], "trig": [], "need": [], "ok": {}}


LISTS = _load_lists()


def list_name(kind: str, pid, lang: str = "ru") -> str:
    """Название пункта из lists.js: "r3" → текст; "x:свой" → свой текст."""
    if not isinstance(pid, str):
        return ""
    if pid.startswith("x:"):
        return pid[2:]
    li = 1 if lang == "uk" else 0
    for c in LISTS.get(kind, []):
        if pid[:1] == c.get("id") and pid[1:].isdigit() and int(pid[1:]) < len(c.get("items", [])):
            return c["items"][int(pid[1:])][li]
    return ""


def emo_name(eid, lang: str = "ru") -> str:
    for x in LISTS.get("emo", []):
        if x.get("id") == eid:
            return x.get("uk" if lang == "uk" else "ru", "")
    return ""


def entry_cells(e: dict, esc, lang: str = "ru") -> str:
    """Строка таблицы как в листке психолога. Слова пользователя — в ячейках class="u" (их не переводим)."""
    if e.get("kind") == "day":
        b = DAY_BG.get(e.get("bg")) or ("Фон не отмечен", "#9aa79f")
        notes = e.get("notes") if isinstance(e.get("notes"), list) else (
            [{"t": e.get("ts"), "x": e["note"]}] if e.get("note") else [])
        items = []
        for n in notes:
            if not isinstance(n, dict):
                continue
            tm = datetime.fromtimestamp((n.get("t") or e.get("ts", 0)) / 1000, TZ).strftime("%H:%M")
            lab = BG_SHORT.get(n.get("bg"), "")
            items.append(f'<span class="t">{tm}</span> {esc(lab)}' + (f': <span class="u">{esc(str(n.get("x")))}</span>' if n.get("x") else ""))
        y, mo, d = (day_key(e).split("-") + ["", "", ""])[:3]
        return (f'<tr class="dayrow"><td class="dt">{esc(f"{d}.{mo}")}</td><td colspan="9"><span class="bgdot" style="background:{b[1]}"></span>'
                f'<b>Фон дня:</b> {esc(b[0])}' + ("<br>" + "<br>".join(items) if items else "") + "</td></tr>")
    dt = datetime.fromtimestamp(e.get("ts", 0) / 1000, TZ)
    when = f'{dt:%d.%m}<br><span class="t">{dt:%H:%M}</span>'
    if e.get("open"):
        when += '<br><span class="t">в процессе</span>'
    elif e.get("endTs"):
        when += f'<br><span class="t">длилось {fmt_dur(e["endTs"] - e["ts"])}</span>'
    l0, l1 = e.get("level"), e.get("levelEnd")
    lvl = (f"{'–' if l0 is None else l0}→{l1}" if l1 is not None else ("–" if l0 is None else str(l0)))
    lc = level_color(l1 if l1 is not None else l0) if (l0 is not None or l1 is not None) else "transparent"
    note = [esc(val(e, "noteQ", "note"))] if val(e, "noteQ", "note") else []
    if e.get("summary"):
        note.append(f'<b class="k">Итог:</b> {esc(e["summary"])}')
    log = sorted((x for x in (e.get("log") or []) if isinstance(x, dict) and x.get("t") and x.get("k") in LOG_LBL),
                 key=lambda x: x["t"])
    for x in log:
        tm = datetime.fromtimestamp(x["t"] / 1000, TZ).strftime("%H:%M")
        v = f"{x.get('v')} из 10" if x["k"] == "level" else str(x.get("v", ""))
        note.append(f'<span class="t">{tm}</span> <b class="k">{esc(LOG_LBL[x["k"]])}:</b> {esc(v)}')
    if any(isinstance(v, dict) for v in e.get("voice", [])):
        note.append('<span class="t">есть голосовая (в дневнике владельца)</span>')
    cell = lambda v: f'<td class="u">{esc(v)}</td>'  # noqa: E731
    names = lambda kind, ids: ", ".join(n for n in (list_name(kind, i, lang) for i in (ids if isinstance(ids, list) else [])) if n)  # noqa: E731
    trig = names("trig", e.get("trig"))
    need = names("need", e.get("needs"))
    ok = LISTS.get("ok", {}).get(e.get("needOk")) if need else None
    if ok:
        need += f" ({ok[1 if lang == 'uk' else 0]})"
    # «Состояние»: имя эмоции уже на нужном языке (class="u" — не переводить ещё раз); старые записи без эмоции — тревога
    state = emo_name(e.get("emo") or "anx", lang) or ("тривога" if lang == "uk" else "тревога")
    lv_html = f'<span style="background:{lc}">{esc(lvl)}</span>'
    extra = []
    for sc in (e.get("scales") if isinstance(e.get("scales"), list) else []):
        if isinstance(sc, dict) and emo_name(sc.get("e"), lang) and isinstance(sc.get("v"), (int, float)):
            extra.append(f'{emo_name(sc["e"], lang)} {sc["v"]}')
    if extra:
        lv_html += '<br><span class="u">' + esc(", ".join(extra)) + '</span>'
    return (f'<tr><td class="dt">{when}</td>{cell(val(e, "sitQ", "sit"))}{cell(trig)}{cell(body_val(e))}{cell(val(e, "thQ", "th"))}'
            f'<td class="u">{esc(state)}</td><td class="lv">{lv_html}</td>{cell(val(e, "help", "helpT"))}{cell(need)}'
            f'<td class="u">{"<br>".join(note)}</td></tr>')


TABLE_HEAD = ('<table class="sheet"><thead><tr><th>Дата</th><th>Ситуация</th><th>Триггер</th><th>Что я чувствую в теле</th>'
              '<th>Какие мысли были?</th><th>Состояние</th><th>Уровень (0–10)</th><th>Что помогло / Что я сделал?</th><th>Потребности</th>'
              '<th>Комментарий</th></tr></thead>')


def day_rows(entries: list, esc, lang: str = "ru") -> str:
    """Один день — один <tbody>: стили рисуют вокруг него рамку."""
    return "<tbody>" + "".join(entry_cells(e, esc, lang) for e in entries) + "</tbody>"


def month_grid(y: int, m: int, by_day: dict) -> str:
    """Месяц: дни с записями окрашены по максимальному уровню, полоска — фон дня."""
    import calendar
    cells = []
    first_wd, ndays = calendar.monthrange(y, m)
    cells += ['<span class="cd e"></span>'] * first_wd
    for d in range(1, ndays + 1):
        key = f"{y:04d}-{m:02d}-{d:02d}"
        es = by_day.get(key, [])
        if not es:
            cells.append(f'<span class="cd">{d}</span>')
            continue
        lv = [x for e in es if e.get("kind") != "day" for x in [e.get("levelEnd") if e.get("levelEnd") is not None else e.get("level")]
              if isinstance(x, int)]
        mx = max(lv) if lv else None
        bg = next((DAY_BG.get(e.get("bg")) for e in es if e.get("kind") == "day" and DAY_BG.get(e.get("bg"))), None)
        n = sum(1 for e in es if e.get("kind") != "day")
        style = f' style="background:{level_color(mx)};color:#fff"' if mx is not None else ""
        bar = f'<i style="background:{bg[1]}"></i>' if bg else ""
        sub = f"<small>{mx}</small>" if mx is not None else ""
        cells.append(f'<button type="button" class="cd has" data-d="{key}"{style} aria-label="{d}: записей {n}">{d}{sub}{bar}</button>')
    wd = "".join(f"<span class=\"wd\">{w}</span>" for w in ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"])
    return (f'<div class="month" data-m="{y:04d}-{m:02d}"><div class="mh"><button type="button" class="nav" data-step="-1" aria-label="Прошлый месяц">‹</button>'
            f'<b>{MONTHS_FULL[m - 1]} {y}</b><button type="button" class="nav" data-step="1" aria-label="Следующий месяц">›</button></div>'
            f'<div class="grid">{wd}{"".join(cells)}</div></div>')


async def share_page(request):
    headers = SHARE_HEADERS
    tok = share_token(request)
    st = db.share_status(tok) if tok else None
    if st == "legacy":  # старые ссылки /s/ заменены приглашениями через бота
        return web.Response(text=SHARE_HTML.replace("{BODY}", f'<p class="empty">{html.escape(LEGACY_TEXT)}</p>').replace("{SUB}", ""),
                            content_type="text/html", headers=headers, status=410)
    if st in GONE_TEXT:  # просрочена или отозвана — 410 и понятная страница
        return web.Response(text=SHARE_HTML.replace("{BODY}", f'<p class="empty">{GONE_TEXT[st]}</p>').replace("{SUB}", ""),
                            content_type="text/html", headers=headers, status=410)
    if st == "live" and db.share_fmt(tok) == 2:  # этап 3: расшифровка в браузере, просмотр считает /api/s
        return web.FileResponse(STATIC / "share.html", headers=headers)
    s = db.open_share(tok) if st == "live" else None
    if not s:
        return web.Response(text=SHARE_HTML.replace("{BODY}", '<p class="empty">Ссылка недействительна или доступ закрыт.</p>')
                            .replace("{SUB}", ""), content_type="text/html", headers=headers, status=404)
    if s["first_view"]:
        try:
            await bot.send_message(s["uid"], "👀 Ссылку для специалиста только что открыли впервые.")
        except Exception:
            pass
    return web.Response(text=render_share_html(s), content_type="text/html", headers=headers)


def share_talks(entries: list, since: float) -> tuple[int, str]:
    """Темы «Поговорить потом»: необсуждённые — все, обсуждённые — ниже, если обсудили за период."""
    def num(v):
        return v if isinstance(v, (int, float)) else 0

    def dt(v, fmt="%d.%m.%Y %H:%M"):
        return datetime.fromtimestamp(num(v) / 1000, TZ).strftime(fmt)

    def item(e):
        d = e.get("done")
        was = f'<small>обсудили {dt(d, "%d.%m.%Y")}</small>' if d else ""
        cls = ' class="dn"' if d else ""
        return f'<li{cls}><span class="wd">{dt(e.get("ts"))}{was}</span><span class="u">{html.escape(str(e["t"]))}</span></li>'

    def items(a):
        return '<ul class="wins">' + "".join(item(e) for e in a) + "</ul>"
    talks = [e for e in entries if e.get("kind") == "talk" and str(e.get("t") or "").strip()]
    wait = sorted((e for e in talks if not e.get("done")), key=lambda e: -num(e.get("ts")))
    done = sorted((e for e in talks if num(e.get("done")) and num(e["done"]) >= since), key=lambda e: -num(e["done"]))
    out = items(wait) if wait else '<p class="empty">Тем для разговора пока нет.</p>'
    return len(wait), out + (f'<h3 class="tkh">Уже обсудили</h3>{items(done)}' if done else "")


def render_share_html(s: dict) -> str:
    """Страница записей для психолога, собранная сервером (формат 1, без шифрования на устройстве)."""
    if db.is_e2e(s["uid"]):  # записи зашифрованы на устройстве владельца — сервер их показать не может (этап 3)
        page = SHARE_HTML.replace("{BODY}", '<p class="empty">Владелец дневника включил шифрование на устройстве. '
                                            'Попросите у него новую ссылку.</p>').replace("{SUB}", "")
        if db.get_lang(s["uid"]) == "uk":
            page = uk_bot.tr_html(page).replace('<html lang="ru">', '<html lang="uk">')
        return page
    lang = db.get_lang(s["uid"]) or "ru"
    rows = [e for e in db.list_entries(s["uid"])
            if e.get("kind") in (None, "", "day") and (not s["days"] or e.get("ts", 0) >= (time.time() - s["days"] * 86400) * 1000)]
    rows.sort(key=lambda e: (day_key(e), 0 if e.get("kind") == "day" else 1, e.get("ts", 0)))
    esc = html.escape
    since = (time.time() - s["days"] * 86400) * 1000 if s["days"] else 0
    xtra = [e for e in db.list_entries(s["uid"]) if e.get("ts", 0) >= since]
    wins = sorted((e for e in xtra if e.get("kind") == "win" and str(e.get("t", "")).strip()), key=lambda e: -e.get("ts", 0))
    super_days = len({day_key(e) for e in xtra if e.get("kind") == "mood" and e.get("v") == 5})
    wins_html = (f'<p class="wsum"><b>{len(wins)}</b> побед · <b>{super_days}</b> дней, когда настроение было супер</p>'
                 + (('<ul class="wins">' + "".join(
                     f'<li><span class="wd">{datetime.fromtimestamp(e["ts"] / 1000, TZ).strftime("%d.%m.%Y %H:%M")}</span>'
                     f'<span class="u">{esc(str(e["t"]))}</span></li>' for e in wins) + '</ul>')
                    if wins else '<p class="empty">За этот период побед не записано.</p>'))
    lv = [e["level"] for e in rows if isinstance(e.get("level"), int)]
    sub = (f"{'Последние ' + str(s['days']) + ' дней' if s['days'] else 'Все записи'} · записей: {sum(1 for e in rows if e.get('kind') != 'day')}"
           + (f" · средний уровень: {sum(lv) / len(lv):.1f}" if lv else "")
           + (lambda c: f" · фон дней: нормально {c[1]}, есть тревога {c[2]}, тяжело {c[3]}" if sum(c.values()) else "")(
               {k: sum(1 for e in rows if e.get("kind") == "day" and e.get("bg") == k) for k in (1, 2, 3)}))
    wins_tab = (f'<button type="button" role="tab" data-v="wins" aria-selected="false">Победы ({len(wins)})</button>')
    wins_view = f'<div class="view" data-v="wins" hidden><h2 class="ph">Победы</h2>{wins_html}</div>'
    talk_n, talk_html = share_talks(db.list_entries(s["uid"]), since)
    wins_tab += f'<button type="button" role="tab" data-v="talk" aria-selected="false">Поговорить ({talk_n})</button>'
    wins_view += f'<div class="view" data-v="talk" hidden><h2 class="ph">Поговорить</h2>{talk_html}</div>'
    if not rows:
        body = (f'<div class="tabs" role="tablist"><button type="button" role="tab" data-v="table" aria-selected="true">Записи</button>'
                f'{wins_tab}<button type="button" class="pr" onclick="window.print()">Распечатать / PDF</button></div>'
                f'<div class="view" data-v="table"><p class="empty">За этот период записей нет.</p></div>{wins_view}')
    else:
        by_day: dict[str, list] = {}
        for e in rows:
            by_day.setdefault(day_key(e), []).append(e)
        table = TABLE_HEAD + "".join(day_rows(v, esc, lang) for v in by_day.values()) + "</table>"
        months = sorted({k[:7] for k in by_day} | {datetime.now(TZ).strftime("%Y-%m")})
        cal = "".join(month_grid(int(k[:4]), int(k[5:]), by_day) for k in months)
        days = "".join(f'<section class="dayv" data-d="{k}" hidden><h3>{k[8:]}.{k[5:7]}.{k[:4]}</h3><div class="tw">'
                       + TABLE_HEAD + day_rows(v, esc, lang) + "</table></div></section>"
                       for k, v in by_day.items())
        body = (f'<div class="tabs" role="tablist"><button type="button" role="tab" data-v="table" aria-selected="true">Таблица</button>'
                f'<button type="button" role="tab" data-v="cal" aria-selected="false">Календарь</button>{wins_tab}'
                f'<button type="button" class="pr" onclick="window.print()">Распечатать / PDF</button></div>'
                f'<div class="view" data-v="table"><div class="tw">{table}</div></div>'
                f'<div class="view" data-v="cal" hidden><div class="cal">{cal}</div>'
                f'<p class="hint" id="calHint">Нажми на день с записями, чтобы их увидеть.</p>{days}'
                f'<p class="legend"><span class="lg"></span> 0 → 10 уровень · полоска снизу — фон дня</p></div>{wins_view}')
    page = SHARE_HTML.replace("{SUB}", esc(sub)).replace("{BODY}", body)
    if db.get_lang(s["uid"]) == "uk":
        page = uk_bot.tr_html(page).replace('<html lang="ru">', '<html lang="uk">')
    return page


SHARE_HTML = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>Дневник состояний — просмотр</title>
<style>
:root{color-scheme:light dark;--bg:light-dark(#EEF3EF,#0E1714);--card:light-dark(#fff,#15211C);--ink:light-dark(#13201A,#E6EEE9);--mut:light-dark(#5A6B62,#8FA399);--g:light-dark(#1E6A45,#9BD8B0);--gs:light-dark(#E2ECE5,#1D2B25);--line:light-dark(#D3DED7,#263731);--day:light-dark(#7FA38E,#5C8271)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{padding:22px max(4vw,14px) 6px}header div{max-width:1440px;margin:0 auto}
h1{margin:0;font-size:26px;letter-spacing:-.01em}header p{margin:4px 0 0;color:var(--mut);font-size:14px}
main{padding:10px max(4vw,14px) 40px}main>*{max-width:1440px;margin-left:auto;margin-right:auto}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin:6px auto 14px;align-items:center}
.tabs [role=tab]{min-height:44px;padding:0 18px;border-radius:12px;border:0;background:var(--gs);color:var(--mut);font:600 15px system-ui;cursor:pointer}
.tabs [aria-selected=true]{background:var(--g);color:light-dark(#fff,#0E1714)}
.pr{margin-left:auto;min-height:44px;padding:0 14px;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--ink);font:600 14px system-ui;cursor:pointer}
/* Таблица: каждый день — свой <tbody> в скруглённой рамке. Колонки общие, потому что таблица одна.
   border-collapse:separate обязателен: при collapse скругление ячеек не работает. */
.tw{overflow-x:auto}
table.sheet{border-collapse:separate;border-spacing:0;width:100%;font-size:14px}
.sheet th{background:var(--gs);text-align:left;font-weight:700;padding:10px;border:solid var(--line);border-width:1px 0;vertical-align:bottom;font-size:13px;min-width:8.3em}
.sheet th:first-child{border-left-width:1px;border-radius:14px 0 0 14px;min-width:6.6em}.sheet th:last-child{border-right-width:1px;border-radius:0 14px 14px 0;min-width:13em}
.sheet th:nth-child(4){min-width:9.1em}.sheet th:nth-child(6){min-width:7.3em}.sheet th:nth-child(7){min-width:6.2em}
.sheet td{background:var(--card);padding:10px;border:0 solid var(--line);border-top-width:1px;vertical-align:top;overflow-wrap:anywhere}.sheet .u{white-space:pre-line}
.sheet td+td,.sheet th+th{border-left:1px solid var(--line)}
.sheet tbody::before{content:"";display:table-row;height:14px}
.sheet tbody tr:first-child td{border-top:2px solid var(--day)}.sheet tbody tr:last-child td{border-bottom:2px solid var(--day)}
.sheet tbody td:first-child{border-left:2px solid var(--day)}.sheet tbody td:last-child{border-right:2px solid var(--day)}
.sheet tbody tr:first-child td:first-child{border-top-left-radius:14px}.sheet tbody tr:first-child td:last-child{border-top-right-radius:14px}
.sheet tbody tr:last-child td:first-child{border-bottom-left-radius:14px}.sheet tbody tr:last-child td:last-child{border-bottom-right-radius:14px}
.sheet td.dt{font-weight:700}.sheet tbody tr:first-child td.dt{font-size:17px}.sheet .t{color:var(--mut);font-weight:600;font-size:12px}
.sheet td.lv{text-align:center}.sheet td.lv span{display:inline-block;min-width:52px;padding:6px 8px;border-radius:10px;color:#fff;font-weight:800}
.sheet tr.dayrow td{background:light-dark(#F6F9F7,#121D19)}.bgdot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}
@media(max-width:1250px){header,main{padding-left:14px;padding-right:14px}.sheet th:last-child{min-width:10.4em}.sheet td,.sheet th{padding:10px 7px}}
.k{font-weight:650}
.cal{display:grid;gap:14px}.month{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;max-width:520px}
.mh{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}.mh b{font-size:18px}
.nav{width:44px;height:40px;border-radius:10px;border:0;background:var(--gs);color:var(--ink);font-size:20px;cursor:pointer}
.grid{display:grid;grid-template-columns:repeat(7,1fr);gap:6px}.wd{text-align:center;color:var(--mut);font-size:12px}
.cd{position:relative;aspect-ratio:1/1;border-radius:10px;display:grid;place-items:center;align-content:center;font:600 15px system-ui;color:var(--mut);background:transparent;border:1px solid var(--line)}
.cd.e{border:0}.cd.has{cursor:pointer;color:var(--ink);background:var(--gs)}.cd small{font-size:11px;opacity:.9;line-height:1}
.cd i{position:absolute;left:22%;right:22%;bottom:5px;height:4px;border-radius:2px}
.cd.sel{outline:3px solid var(--g);outline-offset:1px}
.dayv{margin-top:14px}.dayv h3{margin:0 0 8px}.hint,.legend{color:var(--mut);font-size:13px}
.lg{display:inline-block;width:90px;height:8px;border-radius:4px;vertical-align:middle;background:linear-gradient(90deg,hsl(140 55% 40%),hsl(75 65% 40%),hsl(38 85% 46%),hsl(8 70% 46%))}
.empty{color:var(--mut);text-align:center;padding:30px}
.ph{display:none;margin:18px 0 8px;font-size:18px}.wsum{color:var(--mut);margin:0 0 12px}.wsum b{color:var(--ink);font-size:18px}
.wins{max-width:1066px;list-style:none;margin:0;padding:0;background:var(--card);border:1px solid var(--line);border-radius:14px}
.wins li{display:flex;gap:14px;padding:12px 14px;border-top:1px solid var(--line)}.wins li:first-child{border-top:0}
.wins .wd{white-space:nowrap;color:var(--mut);font-weight:600;font-size:13px;min-width:118px}.wins .u{white-space:pre-wrap;overflow-wrap:anywhere;min-width:0}.wins .dn .u{color:var(--mut)}.wins .dn small{display:block;color:var(--mut)}.tkh{margin:18px 0 8px;font-size:15px}.note{font-size:12px;color:var(--mut);text-align:center;margin-top:20px}
:focus-visible{outline:3px solid var(--g);outline-offset:2px}
@media print{@page{size:A4 landscape;margin:10mm}:root{color-scheme:light}body{background:#fff;color:#000;font-size:11px}
 .tabs,.view[data-v=cal],.note{display:none!important}.view[data-v=table],.view[data-v=wins],.view[data-v=talk]{display:block!important}.ph{display:block}
 .wins{border:0}.wins li{border-top:1px solid #999;break-inside:avoid}.tw{overflow:visible}
 :root{--line:#bbb;--day:#444}header,main{padding-left:0;padding-right:0}
 table.sheet,.sheet th{font-size:11px}.sheet th{background:#eee}.sheet td,.sheet tr.dayrow td{background:none}.sheet td,.sheet th{padding:5px}
 .sheet tbody tr:first-child td.dt{font-size:14px}.sheet .t{font-size:10px}tr{break-inside:avoid}tr.dayrow{break-after:avoid}
 .sheet td.lv span{color:#000;border:1px solid #999;background:none!important}}
</style></head><body><header><div><h1>Дневник состояний</h1><p>{SUB}</p></div></header>
<main>{BODY}<p class="note">Только просмотр. Доступ открыл владелец дневника и может закрыть его в любой момент.</p></main>
<script>
(function(){
  var tabs=document.querySelectorAll('[role=tab]'),views=document.querySelectorAll('.view');
  tabs.forEach(function(t){t.onclick=function(){tabs.forEach(function(x){x.setAttribute('aria-selected',x===t)});
    views.forEach(function(v){v.hidden=v.dataset.v!==t.dataset.v})}});
  var months=[].slice.call(document.querySelectorAll('.month')),cur=months.length-1;
  function showM(i){cur=Math.max(0,Math.min(months.length-1,i));months.forEach(function(m,j){m.hidden=j!==cur})}
  if(months.length)showM(cur);
  document.addEventListener('click',function(ev){var n=ev.target.closest('.nav');if(n){showM(cur+(+n.dataset.step));return}
    var d=ev.target.closest('.cd.has');if(!d)return;
    document.querySelectorAll('.cd.sel').forEach(function(x){x.classList.remove('sel')});d.classList.add('sel');
    document.querySelectorAll('.dayv').forEach(function(s){s.hidden=s.dataset.d!==d.dataset.d});
    var h=document.getElementById('calHint');if(h)h.hidden=true;
    var s=document.querySelector('.dayv[data-d="'+d.dataset.d+'"]');if(s)s.scrollIntoView({behavior:'smooth',block:'start'})});
})();
</script></body></html>"""


# ---- Диктовка из мини-аппа. Расшифровка идёт отдельной задачей и не зависит от соединения: приложение можно
# закрыть, а потом забрать текст по тому же id. Здесь звук и текст живут ТОЛЬКО в памяти процесса — ни диск, ни база,
# ни журнал их не видят (важно для E2E). Звук выбрасываем сразу после расшифровки, текст — когда приложение
# подтвердило получение (DELETE) или через VOICE_TTL. Сервер перезапустился → 404 → телефон присылает звук ещё раз.
# Хранение звука — отдельно (api_audio_* ниже): его присылает телефон, когда текст уже вставлен.
VOICE_TTL = 6 * 3600
VOICE_MAX_FILE = 15 * 1024 * 1024
VOICE_MAX_TOTAL = 60 * 1024 * 1024  # весь звук, который ждёт расшифровки, у всех вместе
VOICE_PER_USER = 3   # сколько голосовых одного человека ждут расшифровки
VOICE_KEEP = 10      # сколько готовых текстов держим для одного человека
VOICE_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
VOICE_JOBS: dict[tuple[int, str], dict] = {}  # (uid, id) -> {task, run, size, text (None — ещё идёт), exp}
VOICE_TURN = asyncio.Lock()  # по одной: очередь ждёт здесь и не занимает потоки


async def voice_run(job: dict, data: bytes, lang: str) -> None:
    text = ""
    try:
        async with VOICE_TURN:
            job["run"] = True
            text = await transcribe.transcribe(data, lang)
    except Exception as e:  # только тип ошибки: текста в журнале быть не должно
        log.error("dictation failed: %s", type(e).__name__)
    finally:
        job["text"], job["size"], job["exp"] = text, 0, time.time() + VOICE_TTL


def voice_gc(now: float | None = None) -> None:
    now = now or time.time()
    for k in [k for k, j in VOICE_JOBS.items() if j["text"] is not None and j["exp"] < now]:
        VOICE_JOBS.pop(k, None)


def voice_drop(uid: int, cid: str | None = None) -> None:
    """Забыть одну диктовку или все диктовки человека. Ждущую очереди отменяем, уже начатая доработает впустую."""
    for k in [k for k in VOICE_JOBS if k[0] == uid and cid in (None, k[1])]:
        job = VOICE_JOBS.pop(k)
        if not job["run"]:
            job["task"].cancel()


def voice_state(job: dict) -> web.Response:
    if job["text"] is None:
        return web.json_response({"state": "busy"})
    return web.json_response({"state": "done" if job["text"] else "fail", "ok": bool(job["text"]),
                              "text": job["text"], "label": transcribe.label()},
                             headers={"Cache-Control": "no-store"})


async def api_transcribe(request):
    """Голос из мини-аппа → текст. С ?id= отвечаем сразу, текст забирают через /api/dictation/{id};
    тот же id второй раз не расшифровываем. Без id (старая страница) — ждём и отдаём текст в ответе."""
    if not transcribe.enabled():
        raise web.HTTPServiceUnavailable(text="transcription off")
    uid, cid = request["uid"], request.query.get("id")
    if cid is not None and not VOICE_ID.fullmatch(cid):
        raise web.HTTPBadRequest(text="bad id")
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "file":
        raise web.HTTPBadRequest(text="no file")
    data = await field.read(decode=False)
    if len(data) > VOICE_MAX_FILE:
        raise web.HTTPRequestEntityTooLarge(max_size=VOICE_MAX_FILE, actual_size=len(data))
    voice_gc()
    key = (uid, cid or "once-" + secrets.token_urlsafe(12))
    job = VOICE_JOBS.get(key)
    if job is None or job["text"] == "":  # новая или прошлая попытка не удалась
        waiting = [k for k, j in VOICE_JOBS.items() if j["text"] is None]
        if sum(k[0] == uid for k in waiting) >= VOICE_PER_USER:
            raise web.HTTPTooManyRequests(text="too many voices", headers={"Retry-After": "30"})
        if sum(j["size"] for j in VOICE_JOBS.values()) + len(data) > VOICE_MAX_TOTAL:
            raise web.HTTPTooManyRequests(text="voice queue is full", headers={"Retry-After": "60"})
        ready = sorted((j["exp"], k) for k, j in VOICE_JOBS.items() if k[0] == uid and j["text"] is not None)
        for _, k in ready[:max(0, len(ready) - VOICE_KEEP + 1)]:
            VOICE_JOBS.pop(k, None)
        job = VOICE_JOBS[key] = {"text": None, "run": False, "size": len(data), "exp": 0.0}
        job["task"] = asyncio.create_task(voice_run(job, data, db.get_lang(uid) or "ru"))
    del data
    if cid is None:
        try:
            await asyncio.wait([job["task"]])
        finally:
            VOICE_JOBS.pop(key, None)
    return voice_state(job)


async def api_dictation_get(request):
    voice_gc()
    job = VOICE_JOBS.get((request["uid"], request.match_info["id"]))
    if job is None:
        raise web.HTTPNotFound(text="no dictation")
    return voice_state(job)


async def api_dictation_done(request):
    """Приложение сохранило текст (или человек отказался) — забываем его."""
    voice_drop(request["uid"], request.match_info["id"])
    return web.json_response({"ok": True})


# ---- Звук диктовок: хранение и прослушивание в дневнике. Не /api/voice/ — тот пересылает голосовые из чата.
# Всё только по h(uid): чужой и несуществующий id неотличимы (404). Наружу (специалист, ссылки, отчёты) не отдаётся.
AUDIO_MIME = {"audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/wav", "audio/aac"}
AUDIO_NOW: dict[int, int] = {}   # uid → сколько его загрузок сейчас в памяти
AUDIO_TOTAL = 8


def _int(v, top: int) -> int:
    return min(int(v), top) if v and v.isascii() and v.isdigit() else 0


async def api_audio_put(request):
    """Тело — байты звука (у E2E — уже шифротекст). Повтор с тем же id безопасен: отвечаем так же, второй файл не заводим.
    У перешедшего на E2E тот же запрос меняет старый, зашифрованный сервером звук на шифротекст телефона."""
    uid, vid, q = request["uid"], request.match_info["id"], request.query
    if not VOICE_ID.fullmatch(vid):
        raise web.HTTPBadRequest(text="bad id")
    eid, fmt = valid_id(q.get("eid", "")), 2 if q.get("fmt") == "2" else 1
    mime = q.get("mime", "").split(";")[0].strip().lower()
    if mime not in AUDIO_MIME:
        raise web.HTTPBadRequest(text="bad mime")
    if db.is_e2e(uid) != (fmt == 2):
        return web.json_response({"error": "format"}, status=409)
    if (request.content_length or 0) > VOICE_MAX_FILE + 64:
        return web.json_response({"error": "too_big"}, status=413)
    old = db.voice_meta(uid, vid)
    if old and old["fmt"] == fmt:
        return web.json_response({"ok": True})
    if not old and q.get("re"):   # перешифровка звука, который тем временем удалили, — не воскрешать
        raise web.HTTPNotFound(text="not found")
    if AUDIO_NOW.get(uid, 0) >= 2 or sum(AUDIO_NOW.values()) >= AUDIO_TOTAL:
        raise web.HTTPTooManyRequests(text="busy", headers={"Retry-After": "15"})
    AUDIO_NOW[uid] = AUDIO_NOW.get(uid, 0) + 1
    try:
        data = await request.read()   # обрыв посередине — исключение, на диск ничего не попало
        if len(data) > VOICE_MAX_FILE + 64:
            return web.json_response({"error": "too_big"}, status=413)
        if len(data) < 30 or (fmt == 2 and data[0] != 2):
            raise web.HTTPBadRequest(text="bad audio")
        if not old:
            db.voice_room(uid, len(data))
        file, size = await asyncio.to_thread(db.voice_write, uid, vid, fmt, data)
    except ConnectionResetError:   # связь пропала посреди загрузки: телефон пришлёт ещё раз
        return web.Response(status=400)
    except VoiceFull:
        return web.json_response({"error": "full", "max_mb": VOICE_USER_MAX // 1024 // 1024}, status=413)
    finally:
        AUDIO_NOW[uid] -= 1
        if not AUDIO_NOW[uid]:
            del AUDIO_NOW[uid]
    if db.is_e2e(uid) != (fmt == 2):   # пока писали, человек перешёл на E2E
        db.voice_drop_file(file)
        return web.json_response({"error": "format"}, status=409)
    if old:
        done = db.voice_reseal(uid, vid, file, size)
    else:
        done = db.voice_add(uid, vid, eid, fmt, file, size, mime, _int(q.get("dur"), 86400),
                            _int(q.get("at"), 10 ** 14) or int(time.time() * 1000))
    if not done:
        db.voice_drop_file(file)   # такой же прислали параллельно
        if not db.voice_meta(uid, vid):
            raise web.HTTPNotFound(text="not found")   # перешифровывали, а звук тем временем удалили
    return web.json_response({"ok": True})


async def api_audio_get(request):
    uid, vid = request["uid"], request.match_info["id"]
    meta = db.voice_meta(uid, vid)
    data = await asyncio.to_thread(db.voice_read, uid, vid, meta) if meta else None
    if data is None:
        raise web.HTTPNotFound(text="not found")
    return web.Response(body=data, content_type="application/octet-stream", headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Audio-Fmt": str(meta["fmt"])})


async def api_audio_delete(request):
    if not db.voice_delete(request["uid"], request.match_info["id"]):
        raise web.HTTPNotFound(text="not found")
    return web.json_response({"ok": True})


async def api_audio_keep(request):
    """Телефон: у меня есть незаконченная новая запись с этим id — её звук не брошен."""
    return web.json_response({"ok": True, "n": db.voice_touch(request["uid"], valid_id(request.match_info["eid"]))})


async def api_lang_get(request):
    return web.json_response({"lang": db.get_lang(request["uid"])})


async def api_lang_set(request):
    lang = (await read_json(request)).get("lang")
    if lang not in ("ru", "uk"):
        raise web.HTTPBadRequest(text="lang: ru|uk")
    db.set_lang(request["uid"], lang)
    return web.json_response({"ok": True, "lang": lang})


def page(name: str) -> web.Response:
    """Страница мини-аппа с подставленной версией (её шлёт журнал ошибок JavaScript)."""
    text = (STATIC / name).read_text(encoding="utf-8").replace("__APP_VER__", GIT_COMMIT or "dev")
    return web.Response(text=text, content_type="text/html",
                        headers={"Cache-Control": "no-cache", "Referrer-Policy": "no-referrer"})


# Загрузчик на «/» и «/uk». Сервер не видит, открыто ли из Telegram: подпись initData Telegram кладёт
# во фрагмент адреса (#tgWebAppData=…), а фрагмент на сервер не отправляется. Загрузчик берёт подпись
# из фрагмента (или из sessionStorage, куда её сохраняет telegram-web-app.js) и перезагружает тот же
# адрес с ?tg=<initData>; сервер проверяет подпись и только тогда отдаёт приложение.
# Без подписи (обычный браузер) — выглядит как обычный «404: Not Found» aiohttp.
LOADER_HTML = (
    '<html><head><script>(function(){try{var q=new URLSearchParams(location.search),d="";'
    'if(q.get("tg"))return;'
    'try{d=new URLSearchParams(location.hash.slice(1)).get("tgWebAppData")||""}catch(e){}'
    'if(!d)try{d=JSON.parse(sessionStorage.getItem("__telegram__initParams")||"{}").tgWebAppData||""}catch(e){}'
    'if(!d)try{d=window.Telegram.WebApp.initData||""}catch(e){}'
    'if(!d)return;document.documentElement.style.visibility="hidden";q.set("tg",d);'
    'location.replace(location.pathname+"?"+q.toString()+location.hash)}catch(e){}})()</script></head>'
    '<body><pre style="word-wrap: break-word; white-space: pre-wrap;">404: Not Found</pre></body></html>'
)


def app_page(request: web.Request, name: str) -> web.Response:
    if validate_init_data(request.query.get("tg", ""), BOT_TOKEN):
        return page(name)
    return web.Response(text=LOADER_HTML, content_type="text/html", headers={"Cache-Control": "no-cache"})


async def index_uk(request):
    return app_page(request, "index.uk.html")


async def index(request):
    return app_page(request, "index.html")


async def e2e_js(request):
    resp = web.FileResponse(STATIC / "e2e.js", headers={"Content-Type": "application/javascript; charset=utf-8"})
    resp.headers["Cache-Control"] = "no-cache"
    return resp


async def lists_js(request):
    resp = web.FileResponse(STATIC / "lists.js", headers={"Content-Type": "application/javascript; charset=utf-8"})
    resp.headers["Cache-Control"] = "no-cache"
    return resp


REPO_URL = "https://github.com/Petr1kk/anxiety-diary"
GIT_COMMIT = "".join(ch for ch in os.environ.get("GIT_COMMIT", "") if ch.isalnum())[:12]


async def help_page(request):
    uk = request.query.get("lang") == "uk"
    ver = (f'<a href="{REPO_URL}/commit/{GIT_COMMIT}"><code>{GIT_COMMIT}</code></a>'
           if GIT_COMMIT else "невідома" if uk else "неизвестна")
    text = (STATIC / ("help.uk.html" if uk else "help.html")).read_text(encoding="utf-8").replace("{{VERSION}}", ver)
    return web.Response(text=text, content_type="text/html", headers={"Cache-Control": "no-cache"})


async def health(request):
    # Только изнутри (docker compose exec, сервер). Снаружи запрос идёт через Caddy,
    # а он всегда добавляет X-Forwarded-For / X-Forwarded-Host — тогда «не существует».
    if "X-Forwarded-For" in request.headers or "X-Forwarded-Host" in request.headers:
        raise web.HTTPNotFound()
    return web.Response(text="ok")


def signed_uid(request: web.Request) -> int | None:
    """Для лимита запросов: чей это запрос, если подпись Telegram верна (иначе None — считаем по IP)."""
    if request.path.startswith("/api/"):
        data = request.headers.get("X-Telegram-Init-Data", "")
    elif request.path in ("/", "/uk"):
        data = request.query.get("tg", "")
    else:
        return None
    try:
        user = validate_init_data(data, BOT_TOKEN)
    except ValueError:  # не-UTF-8 байты в заголовке: иначе исключение обошло бы лимит
        return None
    return user["id"] if user else None


def link_live(token: str) -> bool:
    """Для лимита запросов: действует ли ссылка для браузера."""
    return bool(token) and len(token) <= 64 and all(c in TOKEN_OK for c in token) and db.share_status(token) == "live"


def make_app() -> web.Application:
    ratelimit.setup(signed_uid, link_live)
    app = web.Application(middlewares=[ratelimit.rate_mw, errors_mw, auth_mw], client_max_size=16 * 1024 * 1024)
    app.router.add_get("/", index)
    app.router.add_get("/uk", index_uk)
    app.router.add_get("/lists.js", lists_js)
    app.router.add_get("/e2e.js", e2e_js)
    app.router.add_post("/api/e2e/setup", api_e2e_setup)
    app.router.add_put("/api/e2e/rewrap", api_e2e_rewrap)
    app.router.add_delete("/api/inbox", api_inbox_delete)
    app.router.add_post("/api/inbox/attach", api_inbox_attach)
    app.router.add_get("/api/lang", api_lang_get)
    app.router.add_put("/api/lang", api_lang_set)
    app.router.add_get("/health", health)
    app.router.add_post("/api/clientlog", api_clientlog)
    app.router.add_get("/api/state", api_state)
    app.router.add_put("/api/entries/{id}", api_put_entry)
    app.router.add_delete("/api/entries/{id}", api_delete_entry)
    app.router.add_get("/api/trash", api_trash_list)
    app.router.add_post("/api/trash/{id}/restore", api_trash_restore)
    app.router.add_delete("/api/trash/{id}", api_trash_delete)
    app.router.add_delete("/api/trash", api_trash_clear)
    app.router.add_put("/api/quick", api_put_quick)
    app.router.add_put("/api/settings", api_settings)
    app.router.add_post("/api/import", api_import)
    app.router.add_post("/api/send/report", api_send_report)
    app.router.add_post("/api/dl", api_dl_put)
    app.router.add_get("/dl/{token}/{name}", dl_get)
    app.router.add_post("/api/voice/{id}/{idx}", api_send_voice)
    app.router.add_post("/api/pin/unlock", api_pin_unlock)
    app.router.add_put("/api/pin", api_pin_set)
    app.router.add_delete("/api/pin", api_pin_delete)
    app.router.add_post("/api/shares", api_share_create)
    app.router.add_delete("/api/shares/{id}", api_share_delete)
    app.router.add_post("/api/shares/{id}/send", api_share_send)
    app.router.add_put("/api/shares/{id}", api_share_update)
    app.router.add_get("/api/s/{token}", api_share_public)
    app.router.add_get("/s/{token}", share_page)
    app.router.add_get("/p/{id}", psy_page)
    app.router.add_get("/api/psy/{id}", api_psy_get)
    app.router.add_put("/api/psy/{id}/pub", api_psy_pub)
    app.router.add_put("/api/shares/{id}/psykey", api_share_psykey)
    app.router.add_post("/api/transcribe", api_transcribe)
    app.router.add_get("/api/dictation/{id}", api_dictation_get)
    app.router.add_delete("/api/dictation/{id}", api_dictation_done)
    app.router.add_put("/api/audio/{id}", api_audio_put)
    app.router.add_get("/api/audio/{id}", api_audio_get)
    app.router.add_delete("/api/audio/{id}", api_audio_delete)
    app.router.add_post("/api/audio-keep/{eid}", api_audio_keep)
    app.router.add_post("/api/pin/recover", api_pin_recover)
    app.router.add_post("/api/trust/invite", api_trust_invite)
    app.router.add_delete("/api/trust", api_trust_delete)
    app.router.add_get("/help", help_page)
    app.router.add_delete("/api/me", api_delete_me)
    return app


# ---------------------------------------------------------------- напоминания

async def reminders_loop():
    while True:
        try:
            await check_reminders()
        except Exception:
            log.exception("reminders failed")
        voice_gc()
        await asyncio.sleep(300)


async def check_reminders():
    # 1) открытая запись висит долго — спросить, отпустило ли;  1б) входящие из бота давно ждут
    await send_notices(entry_notices() + inbox_notices())

    now = datetime.now(TZ)

    # раз в день: удалить записи старше срока, который выбрал пользователь
    if db.get_meta("purge_day") != now.strftime("%Y-%m-%d"):
        db.set_meta("purge_day", now.strftime("%Y-%m-%d"))
        n = db.purge_old()
        if n:
            log.info("purged %d old entries", n)
        n = db.purge_trash()
        if n:
            log.info("purged %d entries from trash", n)
        n = db.voice_clean()  # звук брошенных черновиков
        if n:
            log.info("purged %d draft voices", n)
        n = db.purge_links()  # просроченные/отозванные ссылки для браузера: стираем снимок
        if n:
            log.info("purged %d browser links", n)

    # 2) статистика админам раз в день
    today = now.strftime("%Y-%m-%d")
    if ADMINS and now.hour >= STATS_HOUR and db.get_meta("stats_sent") != today:
        await send_notices(stats_notices(now))
        if not any(m <= 0 for m in stats_marks(today).values()):
            db.set_meta("stats_sent", today)

    # 3) вечером: если за день не было ни одной записи
    # цикл крутится раз в ~5 минут: отметка в meta не даёт весь час REMIND_HOUR ходить по всем
    # пользователям и переживает перезапуск. Ставим её, только когда неотправленных не осталось
    if now.hour != REMIND_HOUR or db.get_meta("remind_day") == today:
        return
    if await send_reminders(now):
        db.set_meta("remind_day", today)


# --- напоминания о записях и входящих, статистика админам
# Уведомление — функция, которую зовут перед самой отправкой: она заново читает базу и возвращает None (уже не
# нужно) или (кому, текст, кнопки, занять, вернуть). «Занять» ставит отметку «больше не слать» до отправки,
# «вернуть» снимает её, если точно не дошло. Исход неизвестен или процесс упал — отметка остаётся: дубль хуже пропуска.
# Число точных неудач хранится в самой отметке (db.after_fail), поэтому повторы не бесконечные.

quiet_until = 0.0  # time.monotonic(): раньше этого Telegram просил не писать (retry_after)


async def send_notices(jobs: list) -> None:
    """Один проход. Не дошедшее остаётся на следующий (через ~5 минут): здесь не ждём, чтобы не держать цикл."""
    if not jobs or time.monotonic() < quiet_until or not await telegram_ready():
        return
    random.shuffle(jobs)  # чтобы тот, у кого всё время ошибка, не задерживал одних и тех же людей
    unknown = 0
    for job in jobs:
        notice = job()
        if not notice:
            continue
        uid, text, kb, claim, release = notice
        claim()
        result, _ = await deliver(uid, text, kb)
        if result in ("wait", "retry"):
            release()
        if result == "unknown":
            unknown += 1
        if result == "wait" or unknown >= REMIND_UNKNOWN_MAX:
            return
        if result != "done" and not await telegram_ready():
            return
        await asyncio.sleep(REMIND_PAUSE)


def entry_notices() -> list:
    def cutoff():
        return now_ms() - NUDGE_AFTER_MIN * 60_000

    def job(uid, eid):
        fresh = db.open_to_nudge(cutoff(), uid, eid)
        if not fresh or not fresh[0]["reminders"]:
            return None
        r = fresh[0]
        if r["data"] is None:  # E2E: сервер не знает текст записи
            text = "Запись всё ещё «в процессе». Отпустило? Можно подвести итог."
        else:
            text = f"Запись «{short(str(r['data'].get('sit') or 'без названия'))}» всё ещё «в процессе». Отпустило? Можно подвести итог."
        return (uid, text, open_kb("Подвести итог"), lambda: db.mark_nudged(uid, eid),
                lambda: db.nudge_failed(uid, eid, r["nudged"]))

    jobs = []
    for r in db.open_to_nudge(cutoff()):
        if r["reminders"]:
            jobs.append(partial(job, r["uid"], r["id"]))
        else:
            db.mark_nudged(r["uid"], r["id"])
    return jobs


def inbox_notices() -> list:
    """Входящие ждут под замком — без текста, только «открой дневник»."""
    def cutoff():
        return now_ms() - INBOX_NUDGE_H * 3600_000

    def job(uid, h):
        fresh = db.inbox_to_nudge(cutoff(), h)
        if not fresh or not fresh[0]["reminders"]:
            return None
        old = []
        return (uid, "Сообщения из чата ждут под замком. Открой дневник, чтобы они попали в записи.", open_kb(),
                lambda: old.extend(db.inbox_mark_nudged(h)), lambda: db.inbox_nudge_failed(h, old))

    jobs = []
    for r in db.inbox_to_nudge(cutoff()):
        if r["reminders"] and allowed(r["uid"]):
            jobs.append(partial(job, r["uid"], r["h"]))
        else:
            db.inbox_mark_nudged(r["h"])
    return jobs


def stats_marks(today: str) -> dict[str, int]:
    """Кому из админов сегодня уже ушла статистика: {псевдоним: отметка}, смысл отметки — как у nudged в db.py."""
    saved = json.loads(db.get_meta("stats_marks") or "{}")
    marks = saved.get("marks", {}) if saved.get("day") == today else {}
    return {h: marks.get(h, 0) for h in map(db.h, ADMINS)}


def stats_notices(now: datetime) -> list:
    today = now.strftime("%Y-%m-%d")

    def mark(h, value):
        db.set_meta("stats_marks", json.dumps({"day": today, "marks": {**stats_marks(today), h: value}}))

    def job(aid):
        h = db.h(aid)
        old = stats_marks(today)[h]
        if old > 0 or datetime.now(TZ).strftime("%Y-%m-%d") != today:
            return None
        return aid, stats_text(now), None, lambda: mark(h, 1), lambda: mark(h, db.after_fail(old))

    marks = stats_marks(today)
    return [partial(job, aid) for aid in ADMINS if marks[db.h(aid)] <= 0]


# --- вечерние напоминания
REMIND_TEXT = "Как прошёл день? Если была тревога — запиши пару слов, пока помнишь."
REMIND_PAUSE = 0.05       # секунд между отправками: не больше ~20 сообщений в секунду
REMIND_TIMEOUT = 20       # секунд ждём ответа Telegram
REMIND_WAIT_MAX = 90      # Telegram просит ждать дольше — не держим цикл, продолжим на следующем проходе
REMIND_UNKNOWN_MAX = 3    # столько отправок без ответа за проход — прерываемся, чтобы не потерять остальных
REMIND_TRIES = 3          # попыток одному человеку за проход, если Telegram просит подождать


def remind_due(uid: int, now: datetime) -> bool:
    """Нужно ли напоминание прямо сейчас. Читает базу заново: проход может идти долго."""
    today = now.strftime("%Y-%m-%d")
    u = db.get_user(uid)
    # «дата?» — отправка была начата, но исход неизвестен (см. send_reminder): второй раз не шлём
    if not u or not u["reminders"] or u["last_remind"] in (today, today + "?") or not allowed(uid):
        return False
    day_start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    if db.count_since(uid, day_start):
        db.set_last_remind(uid, today)
        return False
    return True


async def deliver(uid: int, text: str, kb: InlineKeyboardMarkup | None = None) -> tuple[str, float]:
    """Одна попытка отправить, базу не трогает. Возвращает (исход, сколько секунд ждать):
    done — дошло или Telegram отказал насовсем, больше не слать; wait — Telegram просит подождать;
    retry — точно не дошло, повторить позже; unknown — неизвестно, дошло ли."""
    global quiet_until
    try:
        await bot.send_message(uid, text, reply_markup=kb, request_timeout=REMIND_TIMEOUT)
    except TelegramRetryAfter as e:
        quiet_until = time.monotonic() + e.retry_after
        return "wait", e.retry_after
    except TelegramNetworkError as e:
        # исходная ошибка: в aiogram 3.34 — e.original, в более старых — __cause__
        if isinstance(getattr(e, "original", None) or e.__cause__, (ClientConnectorError, ConnectionTimeoutError)):
            return "retry", 0  # соединения не было — сообщение точно не ушло
        return "unknown", 0
    except (TelegramForbiddenError, TelegramBadRequest, TelegramNotFound, TelegramMigrateToChat) as e:
        log.info("reminder refused: %s", type(e).__name__)  # бот заблокирован, чат не найден — повтор не поможет
    except (TelegramAPIError, ClientDecodeError) as e:  # остальные отказы: 5xx, 502 с HTML вместо JSON, сбой токена
        if not said_ok(e):
            return "retry", 0
    except Exception as e:  # непонятно что — могло и уйти
        log.warning("reminder failed: %s", type(e).__name__)
        return "unknown", 0
    return "done", 0


async def send_reminder(uid: int, today: str) -> tuple[str, float]:
    """Вечернее напоминание: одна попытка, исход — как у deliver.

    Перед отправкой пишем «дата?», после успеха — «дата», при точной неудаче отметку снимаем. Если процесс
    упал посреди отправки или ответ потерялся (таймаут, обрыв), остаётся «дата?», и сегодня человеку больше
    не пишем: лучше пропустить одно напоминание, чем прислать два."""
    db.set_last_remind(uid, today + "?")
    result, delay = await deliver(uid, REMIND_TEXT, open_kb())
    if result != "unknown":
        db.set_last_remind(uid, today if result == "done" else None)
    return result, delay


def said_ok(e: Exception) -> bool:
    """Telegram ответил «ok», но aiogram не разобрал сам ответ (новое поле в API): запрос выполнен."""
    if not isinstance(e, ClientDecodeError):
        return False
    data = e.data
    if isinstance(data, str):  # aiogram 3.34 кладёт сюда текст ответа, более старые — разобранный словарь
        try:
            data = json.loads(data)
        except ValueError:
            return False
    return isinstance(data, dict) and data.get("ok") is True


async def telegram_ready() -> bool:
    """Отвечает ли Telegram. Проверяем безобидным запросом, чтобы при сбое не терять чьё-то напоминание на таймауте."""
    try:
        await bot.get_me(request_timeout=REMIND_TIMEOUT)
        return True
    except Exception as e:
        if said_ok(e):
            return True
        log.warning("reminders: telegram not ready (%s)", type(e).__name__)
        return False


async def send_reminders(start: datetime) -> bool:
    """Проход вечерних напоминаний. True — неотправленных не осталось, день можно закрыть."""
    today = start.strftime("%Y-%m-%d")

    def clock() -> datetime | None:  # None — час напоминаний кончился
        now = datetime.now(TZ)
        return now if now.hour == REMIND_HOUR and now.strftime("%Y-%m-%d") == today else None

    todo = [u["uid"] for u in db.all_users() if remind_due(u["uid"], start)]
    if not todo:
        return True
    if not await telegram_ready():
        return False
    random.shuffle(todo)  # чтобы те, у кого всё время ошибка, не задерживали одних и тех же людей
    left = unknown = 0
    for uid in todo:
        for attempt in range(REMIND_TRIES):
            now = clock()
            if not now:
                log.warning("reminders: hour is over, some were not sent")
                return False
            if not remind_due(uid, now):
                break
            result, delay = await send_reminder(uid, today)
            await asyncio.sleep(REMIND_PAUSE)
            if result == "wait":
                if delay > REMIND_WAIT_MAX or attempt == REMIND_TRIES - 1:  # лимит общий для бота — остальным тоже рано
                    log.warning("reminders: flood limit, continue on next pass")
                    return False
                await asyncio.sleep(delay)
                continue
            if result == "retry":
                left += 1
            if result == "unknown":
                unknown += 1
                if unknown >= REMIND_UNKNOWN_MAX:
                    return False
            if result != "done" and not await telegram_ready():
                return False
            break
    if left:
        log.warning("reminders: %d not sent, retry on next pass", left)
    return not left


# ---------------------------------------------------------------- запуск

async def main():
    global BOT_USERNAME
    try:
        BOT_USERNAME = (await bot.get_me()).username or ""
    except Exception:
        log.warning("get_me failed")
    if WEBAPP_URL:
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Дневник", web_app=WebAppInfo(url=WEBAPP_URL)))
        except Exception:
            log.warning("could not set menu button")
    runner = web.AppRunner(make_app())
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("web on :%s, webapp url %s", PORT, WEBAPP_URL or "(не задан)")
    db.purge_links()  # при старте: снимки просроченных ссылок для браузера
    n = db.purge_trash()  # при старте: просроченное из корзин
    if n:
        log.info("purged %d entries from trash", n)
    asyncio.create_task(reminders_loop())
    asyncio.create_task(patch_on_start())
    transcribe.start()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
