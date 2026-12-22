"""Лимит запросов (защита от спама, перебора ссылок и простого ддоса).

Кого считаем:
- запрос с ПРОВЕРЕННОЙ подписью Telegram — по пользователю: люди за одним IP друг другу не мешают;
- без подписи или с неверной — по IP, uid из такого запроса не используется;
- живая ссылка /s/ — по паре «IP + ссылка», её открывает и тот, чей IP забанен за чужой перебор;
- сверху общий потолок на IP. В него идут только пропущенные запросы: спам, уже отбитый своим
  лимитом, не съедает потолок соседей.

Только в памяти процесса (после перезапуска счётчики пустые), IP в журнал не пишется.
Перед приложением стоит Caddy: настоящий адрес клиента берём из X-Forwarded-For,
но ТОЛЬКО если запрос пришёл от доверенного прокси (адрес из TRUSTED_PROXIES).
Caddy без trusted_proxies не доверяет чужому X-Forwarded-For и ставит свой адрес клиента
последним — поэтому берём последний элемент: подделать его с улицы нельзя.

Настройки (env, значения по умолчанию — в скобках):
  RATE_LIMIT        on | off (on)
  RL_IP_PER_MIN     общий потолок на один IP по всем адресам вместе (3000)
  RL_SHARE_PER_MIN  /s/…, /api/s/… — на одну живую ссылку с одного IP; неживые — все вместе с одного IP (30)
  RL_MISS_PER_HOUR  неверные / просроченные ссылки (404/410) с одного IP, потом 429 на все неживые (30)
  RL_SHARE_CHECK_PER_MIN  сколько раз в минуту с одного IP вообще проверяем ссылку по базе (600)
  RL_PSY_PER_MIN    /p/…, /api/psy/… — психолог из бота (60)
  RL_API_PER_MIN    остальное API мини-аппа (300)
  RL_HEAVY_PER_MIN  тяжёлое: расшифровка голоса, отчёты, импорт, файлы (12)
  RL_STATIC_PER_MIN одинаковые для всех страницы и скрипты мини-аппа, подписи у них нет (1200)
  RL_PAGE_PER_MIN   остальные страницы и файлы (120)
  TRUSTED_PROXIES   сети, от которых верим X-Forwarded-For (частные сети docker и localhost)
"""
import hashlib
import ipaddress
import os
import time

from aiohttp import web


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


ENABLED = os.environ.get("RATE_LIMIT", "on").strip().lower() not in ("off", "0", "no", "false")
LIMITS = {  # имя корзины → (запросов, за секунд)
    "ip": (_env_int("RL_IP_PER_MIN", 3000), 60),
    "check": (_env_int("RL_SHARE_CHECK_PER_MIN", 600), 60),
    "static": (_env_int("RL_STATIC_PER_MIN", 1200), 60),
    "share": (_env_int("RL_SHARE_PER_MIN", 30), 60),
    "miss": (_env_int("RL_MISS_PER_HOUR", 30), 3600),
    "psy": (_env_int("RL_PSY_PER_MIN", 60), 60),
    "api": (_env_int("RL_API_PER_MIN", 300), 60),
    "heavy": (_env_int("RL_HEAVY_PER_MIN", 12), 60),
    "page": (_env_int("RL_PAGE_PER_MIN", 120), 60),
}
TRUSTED = []
for _n in os.environ.get("TRUSTED_PROXIES",
                         "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7").split(","):
    try:
        TRUSTED.append(ipaddress.ip_network(_n.strip(), strict=False))
    except ValueError:
        pass
MAX_KEYS = 50_000  # больше адресов — чистим старые (память не растёт бесконечно)
HEAVY = ("/api/transcribe", "/api/send/", "/api/voice/", "/api/import", "/api/dl")
SKIP = ("/health",)
STATIC = ("/", "/uk", "/lists.js", "/e2e.js", "/help")


class Bucket:
    """«Ведро с жетонами»: ёмкость cap, наполняется со скоростью cap/per в секунду."""

    def __init__(self, cap: int, per: float):
        self.cap, self.rate = float(cap), cap / per
        self.d: dict[str, tuple[float, float]] = {}

    def _level(self, key: str, now: float) -> float:
        t, ts = self.d.get(key, (self.cap, now))
        return min(self.cap, t + (now - ts) * self.rate)

    def hit(self, key: str, now: float | None = None) -> float:
        """Взять жетон. 0 — можно; иначе через сколько секунд повторить."""
        now = time.monotonic() if now is None else now
        if len(self.d) > MAX_KEYS:
            self._gc(now)
        t = self._level(key, now)
        if t < 1:
            self.d[key] = (t, now)
            return (1 - t) / self.rate
        self.d[key] = (t - 1, now)
        return 0.0

    def wait(self, key: str, now: float | None = None) -> float:
        """Сколько ждать, не тратя жетон (0 — ещё можно)."""
        now = time.monotonic() if now is None else now
        t = self._level(key, now)
        return 0.0 if t >= 1 else (1 - t) / self.rate

    def _gc(self, now: float) -> None:
        full = self.cap / self.rate
        self.d = {k: v for k, v in self.d.items() if now - v[1] < full}
        # выкидываем самых давних с запасом: иначе чистка шла бы на каждый запрос, а сброс всего снимал бы баны
        extra = len(self.d) - MAX_KEYS * 4 // 5
        if extra > 0:
            for k in sorted(self.d, key=lambda k: self.d[k][1])[:extra]:
                del self.d[k]


BUCKETS = {k: Bucket(*v) for k, v in LIMITS.items()}


def client_ip(request: web.Request) -> str:
    """Адрес клиента. X-Forwarded-For — только от доверенного прокси (Caddy)."""
    peer = request.remote or "?"
    try:
        p = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    xff = request.headers.get("X-Forwarded-For", "")
    if xff and any(p in n for n in TRUSTED):
        last = xff.split(",")[-1].strip()
        try:
            p = ipaddress.ip_address(last)
        except ValueError:
            pass
    if p.version == 6:  # у IPv6 у одного человека обычно целая сеть /64
        return str(ipaddress.ip_network(f"{p}/64", strict=False))
    return str(p)


def bucket_of(path: str) -> str | None:
    if path in SKIP:
        return None
    if path.startswith("/s/") or path.startswith("/api/s/"):
        return "share"
    if path.startswith("/p/") or path.startswith("/api/psy/"):
        return "psy"
    if path.startswith(HEAVY):
        return "heavy"
    if path.startswith("/api/"):
        return "api"
    return "static" if path in STATIC else "page"


# Подключает main.make_app: сам модуль не знает ни токена бота, ни базы
_signed_uid = lambda request: None  # noqa: E731
_link_live = lambda token: False  # noqa: E731


def setup(signed_uid, link_live) -> None:
    """signed_uid(request) → id пользователя с проверенной подписью или None; link_live(token) → ссылка действует."""
    global _signed_uid, _link_live
    _signed_uid, _link_live = signed_uid, link_live


TOO_MANY_HTML = ("<!DOCTYPE html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
                 "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                 "<meta name=\"robots\" content=\"noindex,nofollow\"><title>Слишком много запросов</title>"
                 "<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;"
                 "font:17px/1.5 system-ui,sans-serif;background:#f4f7f3;color:#14201a;text-align:center;padding:20px;"
                 "box-sizing:border-box}@media(prefers-color-scheme:dark){body{background:#0c1510;color:#e6efe8}}"
                 "h1{font-size:22px;margin:0 0 8px}</style></head><body><div><h1>Слишком много запросов</h1>"
                 "<p>Подождите минуту и откройте страницу ещё раз.</p><h1 lang=\"uk\">Забагато запитів</h1>"
                 "<p lang=\"uk\">Зачекайте хвилину й відкрийте сторінку ще раз.</p></div></body></html>")


def too_many(path: str, retry: float) -> web.Response:
    headers = {"Retry-After": str(max(1, int(retry + 0.999))), "Cache-Control": "no-store",
               "X-Robots-Tag": "noindex, nofollow"}
    if path.startswith("/api/"):
        return web.json_response({"error": "rate"}, status=429, headers=headers)
    return web.Response(text=TOO_MANY_HTML, content_type="text/html", status=429, headers=headers)


@web.middleware
async def rate_mw(request: web.Request, handler):
    name = bucket_of(request.path) if ENABLED else None
    if not name:
        return await handler(request)
    ip = client_ip(request)
    path = request.path
    retry = BUCKETS["ip"].wait(ip)
    if retry:
        return too_many(path, retry)
    live = False
    if name == "share":
        # Сначала узнаём, живая ли ссылка: настоящую открываем даже с забаненного IP.
        # Число таких проверок ограничено, поэтому гадать без конца после бана нельзя.
        retry = BUCKETS["check"].hit(ip)
        if retry:
            return too_many(path, retry)
        token = path.split("/s/", 1)[1]
        live = _link_live(token)
        if not live:  # кто много раз промахнулся, получает 429 на любую неживую ссылку
            retry = BUCKETS["miss"].wait(ip)
            if retry:
                return too_many(path, retry)
        key = f"{ip}|{hashlib.sha256(token.encode()).hexdigest()[:16]}" if live else ip
    else:
        uid = _signed_uid(request)
        key = ip if uid is None else f"u:{uid}"
        if uid is not None and name == "static":
            name = "page"  # страница с подписью — обычный лимит, но на человека
    retry = BUCKETS[name].hit(key)
    if retry:
        return too_many(path, retry)
    BUCKETS["ip"].hit(ip)
    miss = name == "share" and not live
    try:
        resp = await handler(request)
    except web.HTTPException as e:
        if miss and e.status in (404, 410):
            BUCKETS["miss"].hit(ip)
        raise
    if miss and resp.status in (404, 410):
        BUCKETS["miss"].hit(ip)
    return resp
