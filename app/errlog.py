"""Журнал ошибок, который не теряется при пересоздании контейнера.

Файлы лежат на томе: /data/logs (на сервере /opt/anxiety-diary/data/logs)
  errors.log        — исключения сервера (aiohttp, бот, фоновые задачи) с трейсбеком
  client.log        — ошибки JavaScript в мини-приложении (POST /api/clientlog), одна строка JSON
  caddy-errors.log  — ошибки прокси Caddy (502/503/504), пишет сам Caddy
Ротация: 5 МБ × 5 файлов на каждый журнал.

Приватность: всё, что попадает в errors.log и client.log, проходит через scrub():
Telegram ID и любые длинные числа, токены ссылок психолога (/s/<token>), initData,
токен бота и значения секретов из окружения заменяются на ***.
"""
import calendar
import json
import logging
import os
import re
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 5
MAX_RECORD = 8000

_SECRET_NAME = re.compile(r"TOKEN|KEY|SECRET|PASS", re.I)
_PATTERNS = [
    (re.compile(r"((?:https?://|/)[^\s?#\"')]*)[?#][^\s\"')]*"), r"\1"),            # строка запроса и #фрагмент URL
    (re.compile(r"/s/[^\s/?#\"']+"), "/s/***"),                                       # токен ссылки психолога
    (re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{20,}"), "***"),                               # токен бота
    (re.compile(r"(query_id|user|receiver|chat|auth_date|hash|signature|start_param|tgWebAppData)"
                r"(=|%3D)[^&\s\"']+", re.I), r"\1\2***"),                               # initData
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), "***"),                                       # хэши, ключи
    (re.compile(r"[A-Za-z0-9_-]{40,}"), "***"),                                         # длинные токены
    (re.compile(r"(?<![\w.])-?\d{6,}(?![\w.])"), "***"),                                # Telegram ID и т.п.
]


def _secret_values() -> list[str]:
    vals = set()
    for k, v in os.environ.items():
        if k in ("ADMIN_IDS", "ALLOWED_USERS"):
            vals.update(x for x in v.replace(" ", "").split(",") if len(x) >= 4)
        elif _SECRET_NAME.search(k) and len(v) >= 6:
            vals.add(v)
    return sorted(vals, key=len, reverse=True)


_SECRETS = _secret_values()


def scrub(text: str) -> str:
    text = str(text)
    for v in _SECRETS:
        if v in text:
            text = text.replace(v, "***")
    for rx, rep in _PATTERNS:
        text = rx.sub(rep, text)
    return text


class _ScrubFormatter(logging.Formatter):
    converter = time.gmtime

    def format(self, record):
        return scrub(super().format(record))[:MAX_RECORD]


LOG_DIR: Path | None = None
client_log = logging.getLogger("clientlog")


def _handler(path: Path, fmt: str, level: int) -> RotatingFileHandler:
    h = RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True)
    h.setLevel(level)
    h.setFormatter(_ScrubFormatter(fmt, "%Y-%m-%d %H:%M:%S"))
    return h


def setup(log_dir: Path) -> None:
    """Подключает errors.log к корневому логгеру (уровень ERROR) и client.log к логгеру клиента."""
    global LOG_DIR
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        logging.getLogger("diary").warning("logs dir unavailable, errors.log off")
        return
    LOG_DIR = log_dir
    for h in logging.getLogger().handlers:   # и в docker logs без личных данных
        h.setFormatter(_ScrubFormatter(h.formatter._fmt if h.formatter else "%(message)s", "%Y-%m-%d %H:%M:%S"))
    logging.getLogger().addHandler(_handler(log_dir / "errors.log", "%(asctime)s UTC %(levelname)s [%(name)s] %(message)s",
                                            logging.ERROR))
    client_log.setLevel(logging.INFO)
    client_log.propagate = False
    client_log.addHandler(_handler(log_dir / "client.log", "%(message)s", logging.INFO))


def client_error(fields: dict) -> None:
    """Одна ошибка мини-приложения → строка JSON в client.log."""
    row = {"ts": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())}
    row.update({k: scrub(v) for k, v in fields.items() if v})
    client_log.info(json.dumps(row, ensure_ascii=False))


# ---------------------------------------------------------------- подсчёт для статистики

def _files(name: str) -> list[Path]:
    if not LOG_DIR:
        return []
    return [p for p in [LOG_DIR / name, *(LOG_DIR / f"{name}.{i}" for i in range(1, BACKUPS + 1))] if p.exists()]


def _lines(name: str):
    for p in _files(name):
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                yield from f
        except OSError:
            continue


_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")


def _ts(s: str) -> float | None:
    try:
        return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S"))  # строки в UTC
    except ValueError:
        return None


def counts(t0: float, t1: float) -> dict:
    """Сколько ошибок между t0 и t1 (unix-время): server / client / proxy (502–504)."""
    out = {"server": 0, "client": 0, "proxy": 0}
    for line in _lines("errors.log"):
        m = _TS.match(line)
        if m and (" ERROR " in line[:45] or " CRITICAL " in line[:45]):
            t = _ts(m.group(1))
            if t is not None and t0 <= t < t1:
                out["server"] += 1
    for line in _lines("client.log"):
        m = re.search(r'"ts": "([^"]+)"', line)
        t = _ts(m.group(1)) if m else None
        if t is not None and t0 <= t < t1:
            out["client"] += 1
    for line in _lines("caddy-errors.log"):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("status") in (502, 503, 504) and t0 <= float(r.get("ts", 0)) < t1:
            out["proxy"] += 1
    return out
