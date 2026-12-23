"""Хранилище: один файл SQLite, в котором нет ничего читаемого о людях.

Как защищено (если утечёт файл базы или бэкап):
- Telegram ID нигде не хранится открыто. Вместо него — «псевдоним»:
  HMAC-SHA256(секрет, telegram_id). По псевдониму нельзя узнать ID,
  а без секрета нельзя даже проверить догадку «это вот этот человек».
- Чтобы бот мог написать человеку (напоминание, отчёт), его chat id
  лежит в зашифрованном виде.
- Содержимое записей и быстрые ответы зашифрованы (AES-256-GCM).
  Каждая запись «привязана» к своему владельцу и id: подменить или
  переставить зашифрованные записи между людьми не получится.
- Открытыми остаются только время записи и флаг «в процессе» —
  они нужны серверу для сортировки, напоминаний и статистики.

Секрет — MASTER_KEY в .env. Он НЕ хранится в базе и не попадает в бэкапы.
Потеряешь MASTER_KEY — данные не расшифровать. Храни копию в менеджере паролей.

Новая защита (E2E, docs/E2E_PLAN.md, этап 1): у перешедших пользователей (users.e2e=1) записи
(entries.fmt=2) и быстрые ответы шифрует сам браузер ключом, которого у сервера нет. Сервер хранит
их как есть и расшифровать не может. Старые строки (MASTER_KEY) при переходе копируются в e2e_backup
и лежат там, пока владелец не удалит их командой `python e2e_backup.py purge`.

Этап 2: сообщения и голосовые, отправленные боту, у E2E-пользователя сразу «запечатываются» открытым
ключом его «замка» (ECDH P-256 + HKDF + AES-GCM, seal) и кладутся в inbox. Открыть их может только
приложение (приватный ключ лежит под DEK); оно вливает их в записи и удаляет из inbox.

Звук диктовок (таблица voice + файлы data/voice) шифруется так же, как записи: у обычных — MASTER_KEY, у E2E —
в браузере. backup.sh копирует только базу: звука в резервных копиях сервера нет.

Карта полей: что зашифровано и в каком формате.
  «M» = MASTER_KEY: base64(nonce12 + AES-256-GCM(json)), AAD в кавычках; сервер может расшифровать.
  «D» = DEK (E2E): {"v":2,"n":nonce,"c":шифротекст}, шифрует браузер, AAD "ad2|<вид>|<id>"; сервер не может.
  users.h            — HMAC-псевдоним Telegram ID (не шифр, но и не ID).
  users.chat         — M, "chat:<h>". Нужен, чтобы бот мог написать.
  users.quick        — fmt по users.e2e: 0 → M "quick:<h>"; 1 → D "ad2|quick".
  users.pin          — не шифр: соль:scrypt(PIN). PIN — только замок экрана, данные им не шифруются.
  users.rec          — не шифр: соль:scrypt(код восстановления); у E2E — scrypt от reset=HKDF(код,"ad2-pin-reset").
  users.rec_enc      — M "rec:<h>", сам код (для пересылки доверенному). У E2E пусто: код у сервера не лежит.
  users.wrapped_dek  — DEK, завёрнутый ключом из кода восстановления (PBKDF2-SHA256, параметры в users.kdf).
  users.pubkey       — открытый ключ «замка» (P-256), открыт. users.priv_enc — приватный ключ, D "ad2|privkey".
  users.trust_chat / trust_name — M "tchat:<h>" / "tname:<h>". users.invite — sha256 токена приглашения.
  entries.data       — по entries.fmt: 1 → M "entry:<h>:<id>"; 2 → D "ad2|entry|<id>".
                       Открыты: ts, open, nudged, updated, deleted_at. activity — только дни (h, day).
  inbox.data         — seal {"v":2,"e","n","c"}, AAD "ad2|inbox|<id>" (см. seal выше); открыты ts, nudged.
  shares.sid         — sha256 токена ссылки; shares.token — M. shares.fmt: 1 — старые ссылки (сервер расшифровывает);
                       2 — у E2E (этап 3): blob — снимок записей, зашифрованный на клиенте ключом из #фрагмента
                       ссылки (сервер его не видит), key_enc — этот ключ под DEK.
  voice              — звук диктовок: в строке открыто h, eid (к какой записи), размер, длительность и время; сам звук —
                       файл data/voice/<file> по voice.fmt: 1 → nonce12 + AES-256-GCM(ключ M), "voice:<h>:<id>";
                       2 → 0x02 + nonce12 + AES-256-GCM(DEK), "ad2|voice|<id>" (шифрует браузер).
  e2e_backup.data    — старые M-строки перешедших (kind entry|quick|rec), до `e2e_backup.py purge`.
"""
import base64
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

NOTIFY_TRIES = 12  # столько точных неудач подряд — и напоминание о записи / входящих больше не повторяем (~час)
INBOX_MAX_DAYS = 180  # входящие, которые так и не открыли, живут не дольше (или срока хранения пользователя)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    h           TEXT PRIMARY KEY,          -- псевдоним пользователя
    chat        TEXT NOT NULL,             -- зашифрованный chat id
    quick       TEXT,                      -- зашифрованные быстрые ответы
    reminders   INTEGER NOT NULL DEFAULT 1,
    last_remind TEXT,
    created     INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    h        TEXT    NOT NULL,
    id       TEXT    NOT NULL,
    ts       INTEGER NOT NULL,
    open     INTEGER NOT NULL DEFAULT 0,
    nudged   INTEGER NOT NULL DEFAULT 0,
    data     TEXT    NOT NULL,             -- зашифрованная запись
    updated  INTEGER NOT NULL,
    PRIMARY KEY (h, id)
);
CREATE INDEX IF NOT EXISTS entries_h_ts ON entries(h, ts);
CREATE TABLE IF NOT EXISTS activity (
    h   TEXT NOT NULL,
    day TEXT NOT NULL,
    PRIMARY KEY (h, day)
);
CREATE TABLE IF NOT EXISTS shares (
    sid      TEXT PRIMARY KEY,             -- sha256 от токена ссылки (сам токен в базе не лежит открыто)
    h        TEXT NOT NULL,
    token    TEXT NOT NULL,                -- зашифрованный токен (чтобы владелец мог скопировать ссылку снова)
    days     INTEGER NOT NULL,             -- 0 = все записи, иначе последние N дней
    created  INTEGER NOT NULL,
    expires  INTEGER,                      -- unix-время или NULL = бессрочно
    views    INTEGER NOT NULL DEFAULT 0,
    last_view INTEGER
);
CREATE TABLE IF NOT EXISTS e2e_backup (     -- старые (MASTER_KEY) данные перешедших на E2E, до подтверждения владельца
    h      TEXT NOT NULL,
    kind   TEXT NOT NULL,                  -- entry | quick | rec
    id     TEXT NOT NULL,
    ts     INTEGER,
    open   INTEGER,
    nudged INTEGER,
    data   TEXT,
    updated INTEGER,
    saved  INTEGER NOT NULL,
    PRIMARY KEY (h, kind, id)
);
CREATE TABLE IF NOT EXISTS inbox (           -- E2E: входящие из бота, запечатаны «замком» пользователя
    h      TEXT NOT NULL,
    id     TEXT NOT NULL,                  -- случайный
    ts     INTEGER NOT NULL,               -- когда пришло, мс (открыто: напоминание и чистка)
    data   TEXT NOT NULL,                  -- {"v":2,"e":eph_pub,"n":nonce,"c":шифротекст}
    nudged INTEGER NOT NULL DEFAULT 0,     -- напомнили «открой дневник, чтобы сохранить»
    PRIMARY KEY (h, id)
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS voice (           -- звук диктовок; сами байты — в файлах data/voice (база и её копии не пухнут)
    h       TEXT NOT NULL,
    id      TEXT NOT NULL,
    eid     TEXT NOT NULL,                 -- id записи. Записи ещё нет — это черновик, id для неё уже выбран
    fmt     INTEGER NOT NULL,              -- 1 = MASTER_KEY, 2 = E2E
    file    TEXT NOT NULL,                 -- случайное имя
    mime    TEXT NOT NULL,
    dur     INTEGER NOT NULL DEFAULT 0,    -- секунды
    at      INTEGER NOT NULL,              -- когда надиктовано, мс
    size    INTEGER NOT NULL,              -- байт на диске
    seen    INTEGER NOT NULL,              -- для черновиков: когда телефон последний раз сказал «ещё нужен», сек
    PRIMARY KEY (h, id)
);
CREATE INDEX IF NOT EXISTS voice_eid ON voice(h, eid);
CREATE TABLE IF NOT EXISTS voice_gone (file TEXT PRIMARY KEY);  -- файлы, которые осталось стереть (voice_sweep)
-- Звук уходит вместе с записью в той же транзакции, каким бы путём её ни удалили (в том числе старой версией кода).
-- INSERT OR REPLACE эти триггеры не вызывает (recursive_triggers выключен по умолчанию) — сохранение звук не трогает.
CREATE TRIGGER IF NOT EXISTS voice_entry_gone AFTER DELETE ON entries
    BEGIN DELETE FROM voice WHERE h=OLD.h AND eid=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS voice_user_gone AFTER DELETE ON users
    BEGIN DELETE FROM voice WHERE h=OLD.h; END;
CREATE TRIGGER IF NOT EXISTS voice_row_gone AFTER DELETE ON voice
    BEGIN INSERT OR IGNORE INTO voice_gone(file) VALUES(OLD.file); END;
"""
VOICE_DRAFT_DAYS = 30   # звук, чьей записи так и нет, живёт столько после последней отметки
VOICE_USER_MAX = int(os.environ.get("VOICE_USER_MB", "300")) * 1024 * 1024   # на человека: ~20 часов при 32 кбит/с
VOICE_DISK_FREE = 2 * 1024 ** 3   # меньше этого на диске — звук не принимаем, чтобы не остановить базу


class VoiceFull(Exception):
    """Место для голосовых кончилось."""


def seal(pubkey_b64: str, obj, aad: str) -> str:
    """Запечатать obj «замком» пользователя: открыть может только владелец приватного ключа (в браузере).
    Эфемерная пара P-256 → ECDH → HKDF-SHA256(salt=eph_pub, info="ad2-inbox") → AES-256-GCM(AAD)."""
    user_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.b64decode(pubkey_b64))
    eph = ec.generate_private_key(ec.SECP256R1())
    eph_pub = eph.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = eph.exchange(ec.ECDH(), user_pub)
    k = HKDF(hashes.SHA256(), 32, eph_pub, b"ad2-inbox").derive(shared)
    nonce = os.urandom(12)
    ct = AESGCM(k).encrypt(nonce, json.dumps(obj, ensure_ascii=False).encode(), aad.encode())
    return json.dumps({"v": 2, "e": base64.b64encode(eph_pub).decode(), "n": base64.b64encode(nonce).decode(),
                       "c": base64.b64encode(ct).decode()})


def inbox_aad(iid: str) -> str:
    return "ad2|inbox|" + iid


def _derive(master: str, label: bytes) -> bytes:
    return hmac.new(master.encode(), label, hashlib.sha256).digest()


class DB:
    def __init__(self, path: str, master_key: str):
        if not master_key or len(master_key) < 32:
            raise SystemExit("MASTER_KEY не задан или слишком короткий (нужно 32+ символа). См. README.")
        self._pepper = _derive(master_key, b"user-id-pseudonym")
        self._aead = AESGCM(_derive(master_key, b"data-encryption"))
        self.voice_dir = Path(path).resolve().parent / "voice"
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA secure_delete=ON")  # удалённое затирается в файле, а не просто помечается
        self.conn.executescript(SCHEMA)
        for col in ("pin TEXT", "pin_fails INTEGER NOT NULL DEFAULT 0", "pin_until INTEGER NOT NULL DEFAULT 0",
                    "rec TEXT", "rec_enc TEXT", "retain INTEGER NOT NULL DEFAULT 0",
                    "trust_chat TEXT", "trust_name TEXT", "invite TEXT", "invite_exp INTEGER", "lang TEXT",
                    "e2e INTEGER NOT NULL DEFAULT 0", "wrapped_dek TEXT", "kdf TEXT", "pubkey TEXT", "priv_enc TEXT",
                    "trash_days INTEGER NOT NULL DEFAULT 30"):
            try:
                self.conn.execute(f"ALTER TABLE users ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass  # колонка уже есть
        try:
            self.conn.execute("ALTER TABLE entries ADD COLUMN fmt INTEGER NOT NULL DEFAULT 1")  # 1 = MASTER_KEY, 2 = E2E
        except sqlite3.OperationalError:
            pass
        try:  # корзина: NULL — запись жива, иначе время удаления (unix, сек)
            self.conn.execute("ALTER TABLE entries ADD COLUMN deleted_at INTEGER")
        except sqlite3.OperationalError:
            pass
        # привязка голосовых/текстов из чата: target = id записи / "new" / NULL (решу в дневнике);
        # enc=1 — входящее обычного (не E2E) аккаунта, зашифровано MASTER_KEY; 0 — запечатано «замком»
        for col in ("target TEXT", "enc INTEGER NOT NULL DEFAULT 0"):
            try:
                self.conn.execute(f"ALTER TABLE inbox ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass
        # ссылки этапа 3 (E2E): blob — снимок под ключом из #фрагмента, key_enc — этот ключ под DEK
        for col in ("blob TEXT", "key_enc TEXT", "fmt INTEGER NOT NULL DEFAULT 1"):
            try:
                self.conn.execute(f"ALTER TABLE shares ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass
        # приглашение психолога через бота (19.12): доступ привязан к одному Telegram-аккаунту.
        # legacy=1 — старые ссылки /s/<token>, их больше не открываем (метка ставится один раз)
        for col in ("inv TEXT", "inv_exp INTEGER", "state TEXT", "viewer_h TEXT", "viewer TEXT",
                    "viewer_name TEXT", "viewer_pub TEXT", "psy_key TEXT"):
            try:
                self.conn.execute(f"ALTER TABLE shares ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass
        try:
            self.conn.execute("ALTER TABLE shares ADD COLUMN legacy INTEGER NOT NULL DEFAULT 0")
            self.conn.execute("UPDATE shares SET legacy=1")
        except sqlite3.OperationalError:
            pass
        self.conn.execute("CREATE INDEX IF NOT EXISTS shares_inv ON shares(inv)")
        # ссылка для браузера (21.12): kind='link' — открывается без Telegram, ключ во #фрагменте.
        # revoked — когда отозвана (строка остаётся, чтобы ответить 410), notified — последнее «👀 Ссылку открыли»
        for col in ("kind TEXT", "revoked INTEGER", "notified INTEGER"):
            try:
                self.conn.execute(f"ALTER TABLE shares ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass
        self.conn.commit()
        self._check_key()

    # --- шифрование
    def h(self, uid: int) -> str:
        return hmac.new(self._pepper, str(int(uid)).encode(), hashlib.sha256).hexdigest()

    def _enc(self, obj, aad: str) -> str:
        nonce = os.urandom(12)
        ct = self._aead.encrypt(nonce, json.dumps(obj, ensure_ascii=False).encode(), aad.encode())
        return base64.b64encode(nonce + ct).decode()

    def _dec(self, blob: str, aad: str):
        raw = base64.b64decode(blob)
        return json.loads(self._aead.decrypt(raw[:12], raw[12:], aad.encode()))

    def _check_key(self) -> None:
        """Защита от запуска с другим ключом: иначе старые данные молча станут нечитаемыми."""
        probe = self.get_meta("key_check")
        if probe is None:
            self.set_meta("key_check", self._enc("ok", "key_check"))
            return
        try:
            self._dec(probe, "key_check")
        except Exception:
            raise SystemExit("MASTER_KEY не подходит к этой базе. Верни прежний ключ в .env.")

    # --- служебное
    def get_meta(self, key: str) -> str | None:
        r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, value))
        self.conn.commit()

    # тестовый режим бота: окно [начало, конец) в секундах
    def _test_window(self, uid: int) -> tuple[int, int]:
        a, _, b = (self.get_meta("test:" + self.h(uid)) or "0:0").partition(":")
        return int(a), int(b)

    def set_test(self, uid: int, start: int, end: int) -> None:
        self.set_meta("test:" + self.h(uid), f"{start}:{end}")

    def set_test_end(self, uid: int, end: int) -> None:
        self.set_test(uid, self._test_window(uid)[0], end)

    def in_test(self, uid: int, ts: int) -> bool:
        a, b = self._test_window(uid)
        return a <= ts < b

    # --- пользователи
    def ensure_user(self, uid: int) -> None:
        h = self.h(uid)
        self.conn.execute("INSERT OR IGNORE INTO users(h, chat, created) VALUES(?, ?, ?)",
                          (h, self._enc(int(uid), "chat:" + h), int(time.time())))
        self.conn.commit()

    def get_user(self, uid: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM users WHERE h=?", (self.h(uid),)).fetchone()

    def all_users(self) -> list[dict]:
        """Для рассылки напоминаний: расшифровывает chat id."""
        out = []
        for r in self.conn.execute("SELECT * FROM users").fetchall():
            try:
                out.append({**dict(r), "uid": self._dec(r["chat"], "chat:" + r["h"])})
            except Exception:
                continue
        return out

    def get_quick(self, uid: int) -> dict | None:
        h = self.h(uid)
        r = self.conn.execute("SELECT quick, e2e FROM users WHERE h=?", (h,)).fetchone()
        return self._dec(r["quick"], "quick:" + h) if r and r["quick"] and not r["e2e"] else None

    def set_quick(self, uid: int, quick: dict) -> None:
        self.ensure_user(uid)
        h = self.h(uid)
        self.conn.execute("UPDATE users SET quick=? WHERE h=?", (self._enc(quick, "quick:" + h), h))
        self.conn.commit()

    def set_reminders(self, uid: int, on: bool) -> None:
        self.ensure_user(uid)
        self.conn.execute("UPDATE users SET reminders=? WHERE h=?", (1 if on else 0, self.h(uid)))
        self.conn.commit()

    def set_last_remind(self, uid: int, day: str | None) -> None:
        self.conn.execute("UPDATE users SET last_remind=? WHERE h=?", (day, self.h(uid)))
        self.conn.commit()

    # --- записи
    def _aad(self, h: str, eid: str) -> str:
        return f"entry:{h}:{eid}"

    def list_entries(self, uid: int) -> list[dict]:
        h = self.h(uid)
        out = []
        for r in self.conn.execute("SELECT id, data FROM entries WHERE h=? AND fmt=1 AND deleted_at IS NULL ORDER BY ts DESC", (h,)).fetchall():
            try:
                out.append({**self._dec(r["data"], self._aad(h, r["id"])), "id": r["id"]})
            except Exception:
                continue
        return out

    def get_entry(self, uid: int, eid: str) -> dict | None:
        h = self.h(uid)
        r = self.conn.execute("SELECT data FROM entries WHERE h=? AND id=? AND fmt=1 AND deleted_at IS NULL", (h, eid)).fetchone()
        return {**self._dec(r["data"], self._aad(h, eid)), "id": eid} if r else None

    def put_entry(self, uid: int, eid: str, data: dict) -> None:
        self.ensure_user(uid)
        h = self.h(uid)
        data = {k: v for k, v in data.items() if k != "id"}
        ts = int(data.get("ts") or time.time() * 1000)
        data["ts"] = ts
        is_open = 1 if data.get("open") else 0
        old = self.conn.execute("SELECT open, nudged, deleted_at FROM entries WHERE h=? AND id=?", (h, eid)).fetchone()
        nudged = old["nudged"] if old and old["open"] and is_open else 0
        deleted = old["deleted_at"] if old else None  # запись из корзины сохранение не воскрешает
        self.conn.execute(
            "INSERT OR REPLACE INTO entries(h, id, ts, open, nudged, data, updated, deleted_at) VALUES(?,?,?,?,?,?,?,?)",
            (h, eid, ts, is_open, nudged, self._enc(data, self._aad(h, eid)), int(time.time()), deleted),
        )
        self.conn.commit()

    def delete_entry(self, uid: int, eid: str, only_open: bool = False) -> bool:
        """Удаляет свою запись (владелец — по h(uid)). only_open — только незаконченную (open=1).
        Голосовые из чата хранятся внутри записи (file_id Telegram), звук диктовок — в voice; уходят вместе с ней.
        Если у пользователя включена корзина (trash_days>0), запись не стирается, а получает deleted_at."""
        h = self.h(uid)
        cond = " WHERE h=? AND id=? AND deleted_at IS NULL" + (" AND open=1" if only_open else "")
        if self.get_trash_days(uid) > 0:
            n = self.conn.execute("UPDATE entries SET deleted_at=?" + cond, (int(time.time()), h, eid)).rowcount
        else:
            n = self.conn.execute("DELETE FROM entries" + cond, (h, eid)).rowcount
        self.conn.commit()
        self.voice_sweep()
        return n > 0

    # --- корзина (удалённые записи)
    def get_trash_days(self, uid: int) -> int:
        r = self.conn.execute("SELECT trash_days FROM users WHERE h=?", (self.h(uid),)).fetchone()
        return int(r["trash_days"]) if r and r["trash_days"] is not None else 30

    def set_trash_days(self, uid: int, days: int) -> None:
        """0 — «не хранить»: корзина пользователя сразу стирается."""
        self.ensure_user(uid)
        h = self.h(uid)
        self.conn.execute("UPDATE users SET trash_days=? WHERE h=?", (int(days), h))
        if int(days) == 0:
            self.conn.execute("DELETE FROM entries WHERE h=? AND deleted_at IS NOT NULL", (h,))
        self.conn.commit()
        self.voice_sweep()
        if int(days) > 0:
            self.purge_trash()  # срок сократили — просроченное уходит сразу

    def trash_count(self, uid: int) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM entries WHERE h=? AND deleted_at IS NOT NULL",
                                 (self.h(uid),)).fetchone()[0]

    def trash_list(self, uid: int) -> list[dict]:
        """Записи корзины: fmt=1 — расшифрованные data, fmt=2 — шифротекст blob (расшифрует клиент)."""
        h = self.h(uid)
        out = []
        for r in self.conn.execute("SELECT id, ts, open, data, fmt, deleted_at FROM entries "
                                   "WHERE h=? AND deleted_at IS NOT NULL ORDER BY deleted_at DESC", (h,)).fetchall():
            item = {"id": r["id"], "ts": r["ts"], "open": bool(r["open"]), "deleted_at": r["deleted_at"]}
            if r["fmt"] == 2:
                item["blob"] = r["data"]
            else:
                try:
                    item["data"] = {**self._dec(r["data"], self._aad(h, r["id"])), "id": r["id"]}
                except Exception:
                    continue
            out.append(item)
        return out

    def trash_restore(self, uid: int, eid: str) -> bool:
        n = self.conn.execute("UPDATE entries SET deleted_at=NULL, nudged=1 WHERE h=? AND id=? AND deleted_at IS NOT NULL",
                              (self.h(uid), eid)).rowcount
        self.conn.commit()
        return n > 0

    def trash_delete(self, uid: int, eid: str) -> bool:
        n = self.conn.execute("DELETE FROM entries WHERE h=? AND id=? AND deleted_at IS NOT NULL",
                              (self.h(uid), eid)).rowcount
        self.conn.commit()
        self.voice_sweep()
        return n > 0

    def trash_clear(self, uid: int) -> int:
        n = self.conn.execute("DELETE FROM entries WHERE h=? AND deleted_at IS NOT NULL", (self.h(uid),)).rowcount
        self.conn.commit()
        self.voice_sweep()
        return n

    def purge_trash(self) -> int:
        """Окончательно стирает просроченное из корзин (срок — users.trash_days; 0 — сразу)."""
        now = int(time.time())
        n = self.conn.execute(
            "DELETE FROM entries WHERE deleted_at IS NOT NULL AND h IN (SELECT h FROM users u WHERE u.trash_days<=0 "
            "OR entries.deleted_at < ? - u.trash_days*86400)", (now,)).rowcount
        n += self.conn.execute(  # строки без пользователя (на всякий случай) — по сроку по умолчанию
            "DELETE FROM entries WHERE deleted_at IS NOT NULL AND deleted_at < ? AND h NOT IN (SELECT h FROM users)",
            (now - 30 * 86400,)).rowcount
        self.conn.commit()
        self.voice_sweep()
        return n

    def latest_open(self, uid: int) -> dict | None:
        h = self.h(uid)
        r = self.conn.execute("SELECT id, data FROM entries WHERE h=? AND open=1 AND fmt=1 AND deleted_at IS NULL "
                              "ORDER BY ts DESC LIMIT 1",
                              (h,)).fetchone()
        return {**self._dec(r["data"], self._aad(h, r["id"])), "id": r["id"]} if r else None

    # Отметка nudged (entries, inbox): 0 — ещё не слали; 1 — больше не слать (отправлено, отправляется прямо сейчас
    # или исход неизвестен); -1, -2… — столько раз точно не дошло, можно повторить.
    @staticmethod
    def after_fail(mark: int) -> int:
        """Отметка после ещё одной точной неудачи; попытки кончились — 1."""
        return mark - 1 if mark - 1 > -NOTIFY_TRIES else 1

    def open_to_nudge(self, older_than_ms: int, uid: int | None = None, eid: str | None = None) -> list[dict]:
        """Незакрытые записи, о которых пора напомнить. С uid и eid — проверка одной записи перед отправкой."""
        one = uid is not None
        rows = self.conn.execute(
            "SELECT e.h, e.id, e.data, e.fmt, e.nudged, u.chat, u.reminders FROM entries e JOIN users u ON u.h=e.h "
            "WHERE e.open=1 AND e.nudged<=0 AND e.deleted_at IS NULL AND e.ts<?" + (" AND e.h=? AND e.id=?" if one else ""),
            (older_than_ms, self.h(uid), eid) if one else (older_than_ms,)
        ).fetchall()
        out = []
        for r in rows:
            try:
                out.append({"uid": self._dec(r["chat"], "chat:" + r["h"]), "id": r["id"], "reminders": r["reminders"],
                            "nudged": r["nudged"],
                            "data": self._dec(r["data"], self._aad(r["h"], r["id"])) if r["fmt"] == 1 else None})
            except Exception:
                continue
        return out

    def mark_nudged(self, uid: int, eid: str) -> None:
        self.conn.execute("UPDATE entries SET nudged=1 WHERE h=? AND id=?", (self.h(uid), eid))
        self.conn.commit()

    def nudge_failed(self, uid: int, eid: str, mark: int) -> None:
        """Точно не дошло. mark — отметка до отправки. Если запись за это время закрыли, отметка уже не 1 — не трогаем."""
        self.conn.execute("UPDATE entries SET nudged=? WHERE h=? AND id=? AND nudged=1",
                          (self.after_fail(mark), self.h(uid), eid))
        self.conn.commit()

    def count_since(self, uid: int, since_ms: int) -> int:
        """Сколько записей с момента since_ms (плюс входящие из бота: это тоже «записал сегодня»)."""
        h = self.h(uid)
        return sum(self.conn.execute(f"SELECT COUNT(*) FROM {t} h=? AND ts>=?", (h, since_ms)).fetchone()[0]
                   for t in ("entries WHERE deleted_at IS NULL AND", "inbox WHERE"))

    # --- статистика (только количества)
    def mark_active(self, uid: int, day: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO activity(h, day) VALUES(?, ?)", (self.h(uid), day))
        self.conn.commit()

    def stats(self, day: str, week_from: str, day_start: int, day_end: int, exclude: set[int]) -> dict:
        ex = [self.h(x) for x in exclude] or [""]
        marks = ",".join("?" * len(ex))

        def q(sql, *a):
            return self.conn.execute(sql.replace("{EX}", marks), (*ex, *a)).fetchone()[0]

        return {
            "users": q("SELECT COUNT(*) FROM users WHERE h NOT IN ({EX})"),
            "new": q("SELECT COUNT(*) FROM users WHERE h NOT IN ({EX}) AND created>=? AND created<?",
                     day_start // 1000, day_end // 1000),
            "dau": q("SELECT COUNT(DISTINCT h) FROM activity WHERE h NOT IN ({EX}) AND day=?", day),
            "wau": q("SELECT COUNT(DISTINCT h) FROM activity WHERE h NOT IN ({EX}) AND day>=? AND day<=?",
                     week_from, day),
            "entries": q("SELECT COUNT(*) FROM entries WHERE h NOT IN ({EX}) AND deleted_at IS NULL AND ts>=? AND ts<?", day_start, day_end),
            "entries_total": q("SELECT COUNT(*) FROM entries WHERE h NOT IN ({EX}) AND deleted_at IS NULL"),
            "open": q("SELECT COUNT(*) FROM entries WHERE h NOT IN ({EX}) AND open=1 AND deleted_at IS NULL"),
        }

    # --- PIN-код (хранится только хэш scrypt с солью)
    def has_pin(self, uid: int) -> bool:
        r = self.conn.execute("SELECT pin FROM users WHERE h=?", (self.h(uid),)).fetchone()
        return bool(r and r["pin"])

    @staticmethod
    def _kdf(secret: str, salt: bytes) -> str:
        return hashlib.scrypt(secret.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()

    @staticmethod
    def norm_code(code: str) -> str:
        return "".join(ch for ch in code.upper() if ch.isalnum())

    def set_pin(self, uid: int, pin: str | None) -> str | None:
        """Ставит/снимает PIN. При установке возвращает новый код восстановления (показать один раз).
        У E2E-пользователя код живёт отдельно от PIN: PIN его не создаёт и не стирает."""
        self.ensure_user(uid)
        h = self.h(uid)
        pin_val = rec_val = rec_enc = code = None
        if self.is_e2e(uid):
            if pin:
                salt = os.urandom(16)
                pin_val = salt.hex() + ":" + self._kdf(pin, salt)
            self.conn.execute("UPDATE users SET pin=?, pin_fails=0, pin_until=0 WHERE h=?", (pin_val, h))
            self.conn.commit()
            return None
        if pin:
            salt = os.urandom(16)
            pin_val = salt.hex() + ":" + self._kdf(pin, salt)
            alphabet = "ABCDEFGHJKMNPQRSTVWXYZ23456789"  # без похожих O/0, I/1, L, U
            raw = "".join(alphabet[b % len(alphabet)] for b in os.urandom(12))
            code = "-".join(raw[i:i + 4] for i in range(0, 12, 4))
            salt2 = os.urandom(16)
            rec_val = salt2.hex() + ":" + self._kdf(raw, salt2)
            rec_enc = self._enc(code, "rec:" + h)  # чтобы отправить копию доверенному человеку
        self.conn.execute("UPDATE users SET pin=?, rec=?, rec_enc=?, pin_fails=0, pin_until=0 WHERE h=?",
                          (pin_val, rec_val, rec_enc, h))
        self.conn.commit()
        return code

    def recovery_code(self, uid: int) -> str | None:
        h = self.h(uid)
        r = self.conn.execute("SELECT rec_enc FROM users WHERE h=?", (h,)).fetchone()
        return self._dec(r["rec_enc"], "rec:" + h) if r and r["rec_enc"] else None

    def _attempt(self, uid: int, field: str, secret: str) -> tuple[bool, int]:
        h = self.h(uid)
        r = self.conn.execute(f"SELECT {field} AS v, pin_fails, pin_until FROM users WHERE h=?", (h,)).fetchone()
        if not r or not r["v"]:
            return False, 0
        now = int(time.time())
        if r["pin_until"] > now:
            return False, r["pin_until"] - now
        salt, dk = r["v"].split(":")
        if hmac.compare_digest(self._kdf(secret, bytes.fromhex(salt)), dk):
            self.conn.execute("UPDATE users SET pin_fails=0, pin_until=0 WHERE h=?", (h,))
            self.conn.commit()
            return True, 0
        fails = r["pin_fails"] + 1
        wait = 0 if fails < 5 else min(60 * 2 ** (fails - 5), 24 * 3600)
        self.conn.execute("UPDATE users SET pin_fails=?, pin_until=? WHERE h=?", (fails, now + wait if wait else 0, h))
        self.conn.commit()
        return False, wait

    def check_recovery(self, uid: int, code: str) -> tuple[bool, int]:
        return self._attempt(uid, "rec", self.norm_code(code))

    def check_reset(self, uid: int, reset: str) -> tuple[bool, int]:
        """E2E: сброс PIN токеном reset = HKDF(код). Сам код на сервер не приходит."""
        return self._attempt(uid, "rec", reset.lower())

    def check_pin(self, uid: int, pin: str) -> tuple[bool, int]:
        """(верно?, сколько секунд ждать). После 5 ошибок — пауза, каждая следующая ошибка её удваивает."""
        if not self.has_pin(uid):
            return True, 0
        return self._attempt(uid, "pin", pin)

    # --- ссылки для психолога
    def add_share(self, uid: int, token: str, days: int, expires: int | None,
                  fmt: int = 1, key_enc: str | None = None, blob: str | None = None,
                  invite: str | None = None, kind: str | None = None) -> str:
        """invite — одноразовый код приглашения психолога (храним только хеш). kind='link' — ссылка для браузера."""
        h = self.h(uid)
        sid = hashlib.sha256(token.encode()).hexdigest()
        now = int(time.time())
        inv = inv_exp = state = None
        if invite:
            inv = hashlib.sha256(invite.encode()).hexdigest()
            inv_exp = now + self.PSY_INVITE_TTL
            if expires:
                inv_exp = min(inv_exp, expires)
            state = "pending"
        self.conn.execute("INSERT INTO shares(sid, h, token, days, created, expires, fmt, key_enc, blob, "
                          "inv, inv_exp, state, kind) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (sid, h, self._enc(token, "share:" + h), days, now, expires,
                           fmt, key_enc, blob, inv, inv_exp, state, kind))
        self.conn.commit()
        return sid[:16]

    def set_share_blob(self, uid: int, short_id: str, blob: str, key_enc: str | None = None) -> bool:
        """Этап 3: клиент пересобрал снимок для ссылки (только fmt=2). key_enc пишется один раз."""
        h = self.h(uid)
        cur = self.conn.execute("UPDATE shares SET blob=? WHERE h=? AND substr(sid,1,16)=? AND fmt=2 "
                                "AND revoked IS NULL",
                                (blob, h, short_id))
        if cur.rowcount and key_enc:
            self.conn.execute("UPDATE shares SET key_enc=? WHERE h=? AND substr(sid,1,16)=? AND key_enc IS NULL",
                              (key_enc, h, short_id))
        self.conn.commit()
        return cur.rowcount > 0

    PSY_INVITE_TTL = 3 * 86400

    def _psy_row(self, code: str):
        inv = hashlib.sha256(code.encode()).hexdigest()
        return self.conn.execute("SELECT s.*, u.chat FROM shares s JOIN users u ON u.h=s.h WHERE s.inv=?",
                                 (inv,)).fetchone()

    def find_psy_invite(self, code: str) -> dict | None:
        """Живое (ждёт ответа, не истекло) приглашение психолога по коду из deep-link."""
        r = self._psy_row(code)
        now = time.time()
        if not r or r["state"] != "pending" or (r["inv_exp"] and r["inv_exp"] < now) \
                or (r["expires"] and r["expires"] < now):
            return None
        return {"id": r["sid"][:16], "h": r["h"], "uid": self._dec(r["chat"], "chat:" + r["h"]),
                "days": r["days"], "expires": r["expires"]}

    def accept_psy_invite(self, code: str, viewer_uid: int, name: str) -> dict | None:
        """Атомарно: приглашение сгорает, доступ привязывается к Telegram id психолога."""
        inv = self.find_psy_invite(code)
        if not inv or inv["uid"] == viewer_uid:
            return None
        sid_like = inv["id"]
        cur = self.conn.execute(
            "UPDATE shares SET state='accepted', inv=NULL, inv_exp=NULL, viewer_h=?, viewer=?, viewer_name=? "
            "WHERE inv=? AND state='pending' AND inv_exp>=?",
            (self.h(viewer_uid), self._enc(viewer_uid, "vchat:" + sid_like),
             self._enc((name or "")[:64], "vname:" + sid_like),
             hashlib.sha256(code.encode()).hexdigest(), int(time.time())))
        self.conn.commit()
        return inv if cur.rowcount else None

    def decline_psy_invite(self, code: str) -> dict | None:
        inv = self.find_psy_invite(code)
        if not inv:
            return None
        cur = self.conn.execute("UPDATE shares SET state='declined', inv=NULL, inv_exp=NULL "
                                "WHERE inv=? AND state='pending'", (hashlib.sha256(code.encode()).hexdigest(),))
        self.conn.commit()
        return inv if cur.rowcount else None

    def _psy_viewer_row(self, short_id: str, viewer_uid: int):
        r = self.conn.execute("SELECT s.*, u.chat FROM shares s JOIN users u ON u.h=s.h "
                              "WHERE substr(s.sid,1,16)=? AND s.viewer_h=? AND s.state='accepted' AND s.legacy=0",
                              (short_id, self.h(viewer_uid))).fetchone()
        if not r or (r["expires"] and r["expires"] < time.time()):
            return None
        return r

    def psy_share(self, short_id: str, viewer_uid: int, mark: bool = True) -> dict | None:
        """Данные доступа для привязанного психолога (чужой аккаунт — None)."""
        r = self._psy_viewer_row(short_id, viewer_uid)
        if not r:
            return None
        if mark:
            self.conn.execute("UPDATE shares SET views=views+1, last_view=? WHERE sid=?",
                              (int(time.time()), r["sid"]))
            self.conn.commit()
        return {"h": r["h"], "uid": self._dec(r["chat"], "chat:" + r["h"]), "days": r["days"],
                "first_view": r["views"] == 0, "expires": r["expires"], "fmt": r["fmt"], "blob": r["blob"],
                "id": short_id, "viewer_pub": r["viewer_pub"], "psy_key": r["psy_key"]}

    def psy_shares_of(self, viewer_uid: int) -> list[str]:
        vh = self.h(viewer_uid)
        now = time.time()
        return [r["sid"][:16] for r in self.conn.execute(
            "SELECT sid, expires FROM shares WHERE viewer_h=? AND state='accepted' AND legacy=0 "
            "ORDER BY created DESC", (vh,)).fetchall() if not (r["expires"] and r["expires"] < now)]

    def set_viewer_pub(self, short_id: str, viewer_uid: int, pub: str) -> bool:
        """Психолог прислал открытый ключ своего устройства; старый запечатанный ключ сбрасываем."""
        r = self._psy_viewer_row(short_id, viewer_uid)
        if not r:
            return False
        if r["viewer_pub"] == pub:
            return True
        self.conn.execute("UPDATE shares SET viewer_pub=?, psy_key=NULL WHERE sid=?", (pub, r["sid"]))
        self.conn.commit()
        return True

    def set_psy_key(self, uid: int, short_id: str, sealed: str, pub: str) -> bool:
        """Владелец запечатал ключ снимка под открытый ключ психолога (только под текущий)."""
        cur = self.conn.execute("UPDATE shares SET psy_key=? WHERE h=? AND substr(sid,1,16)=? "
                                "AND state='accepted' AND viewer_pub=?", (sealed, self.h(uid), short_id, pub))
        self.conn.commit()
        return cur.rowcount > 0

    def share_viewer_chat(self, uid: int, short_id: str) -> int | None:
        r = self.conn.execute("SELECT sid, viewer, state FROM shares WHERE h=? AND substr(sid,1,16)=?",
                              (self.h(uid), short_id)).fetchone()
        if not r or r["state"] != "accepted" or not r["viewer"]:
            return None
        return self._dec(r["viewer"], "vchat:" + r["sid"][:16])

    def is_legacy_share(self, token: str) -> bool:
        sid = hashlib.sha256(token.encode()).hexdigest()
        r = self.conn.execute("SELECT legacy FROM shares WHERE sid=?", (sid,)).fetchone()
        return bool(r and r["legacy"])

    def share_fmt(self, token: str) -> int | None:
        """Формат живой ссылки без отметки просмотра (None — нет или истекла)."""
        sid = hashlib.sha256(token.encode()).hexdigest()
        r = self.conn.execute("SELECT fmt, expires, legacy, state, revoked FROM shares WHERE sid=?", (sid,)).fetchone()
        if not r or r["legacy"] or r["state"] or r["revoked"] or (r["expires"] and r["expires"] < time.time()):
            return None
        return r["fmt"]

    def list_shares(self, uid: int) -> list[dict]:
        h = self.h(uid)
        out = []
        for r in self.conn.execute("SELECT * FROM shares WHERE h=? ORDER BY created DESC", (h,)).fetchall():
            if r["expires"] and r["expires"] < time.time():
                continue
            if r["revoked"]:  # отозванная ссылка для браузера — строка только для ответа 410
                continue
            if not r["state"] and not r["legacy"] and r["kind"] != "link":  # суточная ссылка для PDF — не показываем
                continue
            out.append({"id": r["sid"][:16], "token": self._dec(r["token"], "share:" + h), "days": r["days"],
                        "created": r["created"], "expires": r["expires"], "views": r["views"],
                        "last_view": r["last_view"], "fmt": r["fmt"], "key_enc": r["key_enc"],
                        "state": r["state"], "legacy": bool(r["legacy"]), "inv_exp": r["inv_exp"],
                        "viewer_name": self._dec(r["viewer_name"], "vname:" + r["sid"][:16])
                        if r["viewer_name"] else None,
                        "viewer_pub": r["viewer_pub"], "has_psy_key": bool(r["psy_key"]), "kind": r["kind"]})
        return out

    def delete_share(self, uid: int, short_id: str) -> None:
        """Закрыть доступ. Ссылку для браузера отзываем (снимок стираем, строка остаётся — ответ 410), остальное удаляем."""
        h = self.h(uid)
        cur = self.conn.execute("UPDATE shares SET revoked=?, blob=NULL, key_enc=NULL WHERE h=? AND substr(sid,1,16)=? "
                                "AND kind='link' AND revoked IS NULL", (int(time.time()), h, short_id))
        if not cur.rowcount:
            self.conn.execute("DELETE FROM shares WHERE h=? AND substr(sid,1,16)=? AND (kind IS NULL OR kind!='link')",
                              (h, short_id))
        self.conn.commit()

    def open_share(self, token: str) -> dict | None:
        """По токену из ссылки: владелец (псевдоним + chat id), период. Отмечает просмотр."""
        sid = hashlib.sha256(token.encode()).hexdigest()
        r = self.conn.execute("SELECT s.*, u.chat FROM shares s JOIN users u ON u.h=s.h WHERE s.sid=?", (sid,)).fetchone()
        if not r or r["legacy"] or r["state"] or r["revoked"] or (r["expires"] and r["expires"] < time.time()):
            return None
        self.conn.execute("UPDATE shares SET views=views+1, last_view=? WHERE sid=?", (int(time.time()), sid))
        self.conn.commit()
        return {"h": r["h"], "uid": self._dec(r["chat"], "chat:" + r["h"]), "days": r["days"],
                "first_view": r["views"] == 0, "expires": r["expires"], "fmt": r["fmt"], "blob": r["blob"],
                "id": r["sid"][:16], "kind": r["kind"]}

    @staticmethod
    def _sid(token: str) -> str:
        """sha256 токена. Ищем по хешу, поэтому время поиска не выдаёт, сколько первых знаков угадано."""
        return hashlib.sha256(token.encode()).hexdigest()

    def share_status(self, token: str) -> str | None:
        """Без отметки просмотра: None — такой ссылки нет; live / expired / revoked / legacy / bot
        (bot — доступ через бота, по /s/ не открывается)."""
        sid = self._sid(token)
        r = self.conn.execute("SELECT sid, legacy, state, revoked, expires FROM shares WHERE sid=?", (sid,)).fetchone()
        if not r or not hmac.compare_digest(r["sid"], sid):
            return None
        if r["legacy"]:
            return "legacy"
        if r["state"]:
            return "bot"
        if r["revoked"]:
            return "revoked"
        if r["expires"] and r["expires"] < time.time():
            return "expired"
        return "live"

    def link_notify_due(self, short_id: str, every_s: int) -> bool:
        """«👀 Ссылку открыли» — не чаще раза в every_s секунд на одну ссылку (атомарно)."""
        now = int(time.time())
        cur = self.conn.execute("UPDATE shares SET notified=? WHERE substr(sid,1,16)=? AND kind='link' "
                                "AND (notified IS NULL OR notified<=?)", (now, short_id, now - every_s))
        self.conn.commit()
        return cur.rowcount > 0

    def purge_links(self) -> int:
        """Просроченные и отозванные ссылки для браузера: стираем зашифрованный снимок, строку оставляем (для 410)."""
        cur = self.conn.execute("UPDATE shares SET blob=NULL, key_enc=NULL WHERE kind='link' AND blob IS NOT NULL "
                                "AND (revoked IS NOT NULL OR (expires IS NOT NULL AND expires<?))", (int(time.time()),))
        self.conn.commit()
        return cur.rowcount

    # --- доверенный человек (хранит копию кода восстановления, не записи)
    def create_invite(self, uid: int, token: str) -> None:
        self.ensure_user(uid)
        self.conn.execute("UPDATE users SET invite=?, invite_exp=? WHERE h=?",
                          (hashlib.sha256(token.encode()).hexdigest(), int(time.time()) + 7 * 86400, self.h(uid)))
        self.conn.commit()

    def find_invite(self, token: str) -> dict | None:
        r = self.conn.execute("SELECT h, chat, invite_exp FROM users WHERE invite=?",
                              (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not r or (r["invite_exp"] or 0) < time.time():
            return None
        return {"h": r["h"], "uid": self._dec(r["chat"], "chat:" + r["h"])}

    def set_trusted(self, owner_uid: int, chat: int, name: str) -> None:
        h = self.h(owner_uid)
        self.conn.execute("UPDATE users SET trust_chat=?, trust_name=?, invite=NULL, invite_exp=NULL WHERE h=?",
                          (self._enc(int(chat), "tchat:" + h), self._enc(name, "tname:" + h), h))
        self.conn.commit()

    def get_trusted(self, uid: int) -> dict | None:
        h = self.h(uid)
        r = self.conn.execute("SELECT trust_chat, trust_name FROM users WHERE h=?", (h,)).fetchone()
        if not r or not r["trust_chat"]:
            return None
        return {"chat": self._dec(r["trust_chat"], "tchat:" + h), "name": self._dec(r["trust_name"], "tname:" + h)}

    def clear_trusted(self, uid: int) -> None:
        self.conn.execute("UPDATE users SET trust_chat=NULL, trust_name=NULL, invite=NULL, invite_exp=NULL WHERE h=?",
                          (self.h(uid),))
        self.conn.commit()

    # --- срок хранения записей
    def set_retain(self, uid: int, days: int) -> None:
        self.ensure_user(uid)
        self.conn.execute("UPDATE users SET retain=? WHERE h=?", (int(days), self.h(uid)))
        self.conn.commit()

    def purge_old(self) -> int:
        """Удаляет записи старше выбранного пользователем срока и старую статистику активности."""
        n = 0
        now_ms = int(time.time() * 1000)
        for r in self.conn.execute("SELECT h, retain FROM users WHERE retain>0").fetchall():
            n += self.conn.execute("DELETE FROM entries WHERE h=? AND open=0 AND ts<?",
                                   (r["h"], now_ms - r["retain"] * 86400_000)).rowcount
        n += self.conn.execute("DELETE FROM inbox WHERE ts<?", (now_ms - INBOX_MAX_DAYS * 86400_000,)).rowcount
        for r in self.conn.execute("SELECT h, retain FROM users WHERE retain>0").fetchall():
            n += self.conn.execute("DELETE FROM inbox WHERE h=? AND ts<?", (r["h"], now_ms - r["retain"] * 86400_000)).rowcount
        cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 60 * 86400))
        self.conn.execute("DELETE FROM activity WHERE day<?", (cutoff,))
        self.conn.commit()
        self.voice_sweep()
        return n

    def delete_user(self, uid: int) -> None:
        """Полное удаление: записи, ссылки, активность, настройки."""
        h = self.h(uid)
        for t in ("entries", "shares", "activity", "e2e_backup", "inbox", "voice", "users"):
            self.conn.execute(f"DELETE FROM {t} WHERE h=?", (h,))
        self.conn.execute("DELETE FROM meta WHERE key=?", ("test:" + h,))
        self.conn.commit()
        self.voice_sweep()

    # --- звук диктовок (см. таблицу voice). Запись файла идёт раньше строки, стирание — после: обрыв посередине
    # оставляет разве что лишний файл с шифротекстом, его подберёт voice_clean
    def _voice_path(self, file: str) -> Path:
        return self.voice_dir / file[:2] / file

    def voice_list(self, uid: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT id, eid, fmt, mime, dur, at, size FROM voice WHERE h=? ORDER BY at, id", (self.h(uid),)).fetchall()]

    def voice_meta(self, uid: int, vid: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM voice WHERE h=? AND id=?", (self.h(uid), vid)).fetchone()
        return dict(r) if r else None

    def voice_room(self, uid: int, size: int) -> None:
        used = self.conn.execute("SELECT COALESCE(SUM(size),0) FROM voice WHERE h=?", (self.h(uid),)).fetchone()[0]
        if used + size > VOICE_USER_MAX or shutil.disk_usage(self.voice_dir.parent).free < VOICE_DISK_FREE + size:
            raise VoiceFull

    def voice_write(self, uid: int, vid: str, fmt: int, data: bytes) -> tuple[str, int]:
        """Байты на диск (можно из потока: базу не трогает). fmt=1 — шифрует сервер, 2 — уже шифротекст. → (имя, размер)"""
        if fmt == 1:
            nonce = os.urandom(12)
            data = nonce + self._aead.encrypt(nonce, data, f"voice:{self.h(uid)}:{vid}".encode())
        file = os.urandom(16).hex()
        p = self._voice_path(file)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return file, len(data)

    def voice_drop_file(self, file: str) -> None:
        """Файл записали, а строка не понадобилась."""
        self.conn.execute("INSERT OR IGNORE INTO voice_gone(file) VALUES(?)", (file,))
        self.conn.commit()
        self.voice_sweep()

    def voice_add(self, uid: int, vid: str, eid: str, fmt: int, file: str, size: int, mime: str, dur: int, at: int) -> bool:
        """False — такой звук уже есть (повтор после обрыва)."""
        self.ensure_user(uid)
        n = self.conn.execute("INSERT OR IGNORE INTO voice(h, id, eid, fmt, file, mime, dur, at, size, seen) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (self.h(uid), vid, eid, fmt, file, mime, dur, at, size, int(time.time()))).rowcount
        self.conn.commit()
        return n > 0

    def voice_reseal(self, uid: int, vid: str, file: str, size: int) -> bool:
        """Переход на E2E: шифротекст телефона встал на место серверного. Одной транзакцией, старый файл стирается после."""
        h = self.h(uid)
        with self.conn:
            r = self.conn.execute("SELECT file FROM voice WHERE h=? AND id=? AND fmt=1", (h, vid)).fetchone()
            if not r:
                return False
            self.conn.execute("UPDATE voice SET fmt=2, file=?, size=? WHERE h=? AND id=?", (file, size, h, vid))
            self.conn.execute("INSERT OR IGNORE INTO voice_gone(file) VALUES(?)", (r["file"],))
        self.voice_sweep()
        return True

    def voice_read(self, uid: int, vid: str, meta: dict) -> bytes | None:
        """fmt=1 — расшифрованный звук, 2 — шифротекст телефона. None — файла нет (базу вернули из копии)."""
        try:
            raw = self._voice_path(meta["file"]).read_bytes()
        except FileNotFoundError:
            return None
        if meta["fmt"] == 2:
            return raw
        return self._aead.decrypt(raw[:12], raw[12:], f"voice:{self.h(uid)}:{vid}".encode())

    def voice_delete(self, uid: int, vid: str) -> bool:
        n = self.conn.execute("DELETE FROM voice WHERE h=? AND id=?", (self.h(uid), vid)).rowcount
        self.conn.commit()
        self.voice_sweep()
        return n > 0

    def voice_touch(self, uid: int, eid: str) -> int:
        """Черновик ещё жив — его звук не считать брошенным."""
        n = self.conn.execute("UPDATE voice SET seen=? WHERE h=? AND eid=?", (int(time.time()), self.h(uid), eid)).rowcount
        self.conn.commit()
        return n

    def voice_sweep(self) -> None:
        """Стереть с диска файлы, строк которых уже нет: затереть нулями (как secure_delete в базе) и удалить."""
        for r in self.conn.execute("SELECT file FROM voice_gone").fetchall():
            p = self._voice_path(r["file"])
            try:
                with open(p, "r+b") as f:
                    f.write(bytes(os.fstat(f.fileno()).st_size))
                p.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                continue   # занят — в следующий раз
            self.conn.execute("DELETE FROM voice_gone WHERE file=?", (r["file"],))
        self.conn.commit()

    def voice_clean(self) -> int:
        """Раз в день: брошенные черновики (записи с таким id нет ни в дневнике, ни в корзине, и телефон давно о звуке
        не напоминал) и файлы без строк. Файл без строки сначала только помечаем (.orph) и ждём ещё столько же:
        если базу вернут из копии, строка появится снова и файл пригодится."""
        old = int(time.time()) - VOICE_DRAFT_DAYS * 86400
        n = self.conn.execute("DELETE FROM voice WHERE seen<? AND NOT EXISTS "
                              "(SELECT 1 FROM entries e WHERE e.h=voice.h AND e.id=voice.eid)", (old,)).rowcount
        self.conn.commit()
        self.voice_sweep()
        have = {r["file"] for r in self.conn.execute("SELECT file FROM voice").fetchall()}
        for p in self.voice_dir.glob("??/*"):
            try:
                if p.suffix == ".orph":
                    if p.stem in have:
                        p.rename(p.with_suffix(""))
                    elif p.stat().st_mtime < old:
                        p.unlink()
                elif p.name not in have and p.stat().st_mtime < time.time() - 86400:   # сутки: файл мог только что лечь
                    q = p.with_suffix(".orph")
                    p.rename(q)
                    os.utime(q)
            except OSError:
                continue
        return n

    # --- язык интерфейса и сообщений бота (ru/uk); None — ещё не выбран
    def get_lang(self, uid: int) -> str | None:
        r = self.conn.execute("SELECT lang FROM users WHERE h=?", (self.h(uid),)).fetchone()
        return r["lang"] if r and r["lang"] in ("ru", "uk") else None

    def set_lang(self, uid: int, lang: str) -> None:
        self.ensure_user(uid)
        self.conn.execute("UPDATE users SET lang=? WHERE h=?", (lang, self.h(uid)))
        self.conn.commit()

    # --- E2E (этап 1): сервер хранит шифротекст клиента как есть, ключа у него нет
    def is_e2e(self, uid: int) -> bool:
        r = self.conn.execute("SELECT e2e FROM users WHERE h=?", (self.h(uid),)).fetchone()
        return bool(r and r["e2e"])

    def e2e_keys(self, uid: int) -> dict:
        r = self.conn.execute("SELECT wrapped_dek, kdf, pubkey, priv_enc, quick FROM users WHERE h=?",
                              (self.h(uid),)).fetchone()
        return {"wrapped_dek": r["wrapped_dek"], "kdf": json.loads(r["kdf"] or "null"), "pubkey": r["pubkey"],
                "priv_enc": r["priv_enc"], "quick": r["quick"]}

    def list_blobs(self, uid: int) -> list[dict]:
        return [{"id": r["id"], "ts": r["ts"], "open": bool(r["open"]), "blob": r["data"]} for r in self.conn.execute(
            "SELECT id, ts, open, data FROM entries WHERE h=? AND fmt=2 AND deleted_at IS NULL ORDER BY ts DESC", (self.h(uid),)).fetchall()]

    def _backup_entry(self, h: str, eid: str) -> None:
        """Старая (MASTER_KEY) строка записи → e2e_backup. Первая копия не перезаписывается."""
        self.conn.execute(
            "INSERT OR IGNORE INTO e2e_backup(h, kind, id, ts, open, nudged, data, updated, saved) "
            "SELECT h, 'entry', id, ts, open, nudged, data, updated, ? FROM entries WHERE h=? AND id=? AND fmt=1",
            (int(time.time()), h, eid))

    def _put_blob_row(self, h: str, eid: str, ts: int, is_open: bool, blob: str) -> None:
        old = self.conn.execute("SELECT open, nudged, deleted_at FROM entries WHERE h=? AND id=?", (h, eid)).fetchone()
        nudged = old["nudged"] if old and old["open"] and is_open else 0
        deleted = old["deleted_at"] if old else None
        self.conn.execute(
            "INSERT OR REPLACE INTO entries(h, id, ts, open, nudged, data, updated, fmt, deleted_at) "
            "VALUES(?,?,?,?,?,?,?,2,?)",
            (h, eid, int(ts), 1 if is_open else 0, nudged, blob, int(time.time()), deleted))

    def put_blob(self, uid: int, eid: str, ts: int, is_open: bool, blob: str) -> None:
        h = self.h(uid)
        with self.conn:
            self._backup_entry(h, eid)  # запись, которую бот добавил по-старому, клиент перешифровал
            self._put_blob_row(h, eid, ts, is_open, blob)

    def set_quick_blob(self, uid: int, blob: str) -> None:
        self.conn.execute("UPDATE users SET quick=? WHERE h=?", (blob, self.h(uid)))
        self.conn.commit()

    def e2e_setup(self, uid: int, keys: dict, reset: str, quick: str | None, entries: list[dict]) -> int:
        """Переход на E2E одной транзакцией. Старые строки уходят в e2e_backup (не стираются).
        ValueError, если набор записей на сервере не совпал с присланным (тогда ничего не меняется)."""
        h = self.h(uid)
        with self.conn:
            u = self.conn.execute("SELECT e2e, quick, rec, rec_enc FROM users WHERE h=?", (h,)).fetchone()
            if not u or u["e2e"]:
                raise ValueError("already")
            have = {r["id"] for r in self.conn.execute("SELECT id FROM entries WHERE h=? AND fmt=1 AND deleted_at IS NULL", (h,))}
            if have != {e["id"] for e in entries} or len(entries) != len(have):
                raise ValueError("mismatch")
            now = int(time.time())
            for e in entries:
                self._backup_entry(h, e["id"])
                self._put_blob_row(h, e["id"], e["ts"], e["open"], e["blob"])
            self.conn.execute("INSERT OR IGNORE INTO e2e_backup(h, kind, id, data, saved) VALUES(?, 'quick', '', ?, ?)",
                              (h, u["quick"], now))
            self.conn.execute("INSERT OR IGNORE INTO e2e_backup(h, kind, id, data, saved) VALUES(?, 'rec', '', ?, ?)",
                              (h, json.dumps({"rec": u["rec"], "rec_enc": u["rec_enc"]}), now))
            salt = os.urandom(16)
            self.conn.execute(
                "UPDATE users SET e2e=1, wrapped_dek=?, kdf=?, pubkey=?, priv_enc=?, quick=?, rec=?, rec_enc=NULL, "
                "pin_fails=0, pin_until=0 WHERE h=?",
                (keys["wrapped_dek"], json.dumps(keys["kdf"]), keys["pubkey"], keys["priv_enc"], quick,
                 salt.hex() + ":" + self._kdf(reset.lower(), salt), h))
        return len(entries)

    def e2e_rewrap(self, uid: int, wrapped_dek: str, kdf: dict, reset: str) -> None:
        """«Сменить код»: новая обёртка ключа и новый reset; старые затираются."""
        salt = os.urandom(16)
        self.conn.execute("UPDATE users SET wrapped_dek=?, kdf=?, rec=?, pin_fails=0, pin_until=0 WHERE h=? AND e2e=1",
                          (wrapped_dek, json.dumps(kdf), salt.hex() + ":" + self._kdf(reset.lower(), salt), self.h(uid)))
        self.conn.commit()

    # --- старые копии после перехода (только для владельца сервера, через e2e_backup.py)
    def backup_status(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT b.h, SUM(b.kind='entry') AS entries, MIN(b.saved) AS since, u.e2e AS e2e FROM e2e_backup b "
            "LEFT JOIN users u ON u.h=b.h GROUP BY b.h").fetchall()]

    def backup_purge(self, h: str | None = None) -> int:
        n = self.conn.execute("DELETE FROM e2e_backup" + (" WHERE h=?" if h else ""), (h,) if h else ()).rowcount
        self.conn.commit()
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # чтобы удалённые страницы не остались в -wal
        return n

    def backup_restore(self, h: str) -> int:
        """Аварийный откат пользователя на старый формат: вернуть строки из копии, e2e=0.
        Записи, созданные уже в новом формате (их нет в копии), остаются в базе, но старый формат их не покажет."""
        with self.conn:
            rows = self.conn.execute("SELECT * FROM e2e_backup WHERE h=?", (h,)).fetchall()
            n = 0
            for r in rows:
                if r["kind"] == "entry":
                    self.conn.execute(
                        "INSERT OR REPLACE INTO entries(h, id, ts, open, nudged, data, updated, fmt) VALUES(?,?,?,?,?,?,?,1)",
                        (h, r["id"], r["ts"], r["open"], r["nudged"], r["data"], r["updated"]))
                    n += 1
                elif r["kind"] == "quick":
                    self.conn.execute("UPDATE users SET quick=? WHERE h=?", (r["data"], h))
                elif r["kind"] == "rec":
                    old = json.loads(r["data"])
                    self.conn.execute("UPDATE users SET rec=?, rec_enc=? WHERE h=?", (old["rec"], old["rec_enc"], h))
            self.conn.execute("UPDATE users SET e2e=0 WHERE h=?", (h,))
        return n

    # --- E2E этап 2: входящие из бота (запечатаны «замком», сервер их открыть не может)
    def inbox_put(self, uid: int, obj: dict) -> str | None:
        """Запечатать и положить во входящие. None — у пользователя нет «замка» (не E2E)."""
        h = self.h(uid)
        r = self.conn.execute("SELECT e2e, pubkey FROM users WHERE h=?", (h,)).fetchone()
        if not r or not r["e2e"] or not r["pubkey"]:
            return None
        iid = "i" + os.urandom(8).hex()
        self.conn.execute("INSERT INTO inbox(h, id, ts, data) VALUES(?,?,?,?)",
                          (h, iid, int(time.time() * 1000), seal(r["pubkey"], obj, inbox_aad(iid))))
        self.conn.commit()
        return iid

    def inbox_put_plain(self, uid: int, obj: dict) -> str:
        """Входящее обычного аккаунта (без «замка»): шифруется MASTER_KEY, как записи."""
        self.ensure_user(uid)
        h = self.h(uid)
        iid = "i" + os.urandom(8).hex()
        self.conn.execute("INSERT INTO inbox(h, id, ts, data, enc) VALUES(?,?,?,?,1)",
                          (h, iid, int(time.time() * 1000), self._enc(obj, f"inbox|{h}|{iid}")))
        self.conn.commit()
        return iid

    def inbox_get(self, uid: int, iid: str) -> dict | None:
        """{id, ts, target, enc, data}; у enc=1 data — расшифрованный dict, у E2E — запечатанная строка."""
        h = self.h(uid)
        r = self.conn.execute("SELECT id, ts, data, target, enc FROM inbox WHERE h=? AND id=?", (h, iid)).fetchone()
        return self._inbox_row(h, r) if r else None

    def _inbox_row(self, h: str, r) -> dict | None:
        d = {"id": r["id"], "ts": r["ts"], "target": r["target"] or "", "enc": r["enc"], "data": r["data"]}
        if r["enc"]:
            try:
                d["data"] = self._dec(r["data"], f"inbox|{h}|{r['id']}")
            except Exception:
                return None
        return d

    def inbox_set_target(self, uid: int, iid: str, target: str | None) -> bool:
        n = self.conn.execute("UPDATE inbox SET target=? WHERE h=? AND id=?", (target or None, self.h(uid), iid)).rowcount
        self.conn.commit()
        return n > 0

    def inbox_update_plain(self, uid: int, iid: str, obj: dict) -> None:
        h = self.h(uid)
        self.conn.execute("UPDATE inbox SET data=? WHERE h=? AND id=? AND enc=1",
                          (self._enc(obj, f"inbox|{h}|{iid}"), h, iid))
        self.conn.commit()

    def inbox_list(self, uid: int) -> list[dict]:
        h = self.h(uid)
        out = []
        for r in self.conn.execute("SELECT id, ts, data, target, enc FROM inbox WHERE h=? ORDER BY ts, rowid", (h,)).fetchall():
            d = self._inbox_row(h, r)
            if d:
                out.append(d)
        return out

    def open_since(self, uid: int, since_ms: int, limit: int = 3) -> list[dict]:
        """Незавершённые записи начиная с момента (обе схемы): только id и время — текст не нужен."""
        return [{"id": r["id"], "ts": r["ts"]} for r in self.conn.execute(
            "SELECT id, ts FROM entries WHERE h=? AND open=1 AND deleted_at IS NULL AND ts>=? ORDER BY ts DESC LIMIT ?",
            (self.h(uid), since_ms, limit)).fetchall()]

    def entry_meta(self, uid: int, eid: str) -> dict | None:
        r = self.conn.execute("SELECT id, ts, open FROM entries WHERE h=? AND id=? AND deleted_at IS NULL",
                              (self.h(uid), eid)).fetchone()
        return {"id": r["id"], "ts": r["ts"], "open": bool(r["open"])} if r else None

    def inbox_delete(self, uid: int, ids: list[str]) -> int:
        h = self.h(uid)
        n = sum(self.conn.execute("DELETE FROM inbox WHERE h=? AND id=?", (h, i)).rowcount for i in ids)
        self.conn.commit()
        return n

    def inbox_to_nudge(self, older_than_ms: int, h: str | None = None) -> list[dict]:
        """Пользователи, у которых входящие ждут дольше срока и о них ещё не напоминали. С h — проверка одного."""
        out = []
        for r in self.conn.execute(
                "SELECT u.h, u.chat, u.reminders FROM users u WHERE EXISTS "
                "(SELECT 1 FROM inbox i WHERE i.h=u.h AND i.nudged<=0 AND i.ts<?)" + (" AND u.h=?" if h else ""),
                (older_than_ms, h) if h else (older_than_ms,)).fetchall():
            try:
                out.append({"h": r["h"], "uid": self._dec(r["chat"], "chat:" + r["h"]), "reminders": r["reminders"]})
            except Exception:
                continue
        return out

    def inbox_mark_nudged(self, h: str) -> list[tuple[str, int]]:
        """Отмечает всё, о чём ещё не напоминали. Возвращает [(id, прежняя отметка)] — для inbox_nudge_failed."""
        old = [(r["id"], r["nudged"]) for r in
               self.conn.execute("SELECT id, nudged FROM inbox WHERE h=? AND nudged<=0", (h,)).fetchall()]
        self.conn.execute("UPDATE inbox SET nudged=1 WHERE h=? AND nudged<=0", (h,))
        self.conn.commit()
        return old

    def inbox_nudge_failed(self, h: str, old: list[tuple[str, int]]) -> None:
        """Точно не дошло. Только эти входящие: о более старых напомнили раньше, их не трогаем."""
        self.conn.executemany("UPDATE inbox SET nudged=? WHERE h=? AND id=?",
                              [(self.after_fail(mark), h, iid) for iid, mark in old])
        self.conn.commit()
