# Сервер и выкладка

## Файлы
- `Dockerfile` — берёт `ARG GIT_COMMIT` → `ENV GIT_COMMIT`, копирует `app/`, запуск `python main.py`.
- `docker-compose.yml` — два сервиса: `app` (`env_file: .env`, `DB_PATH=/data/diary.db`, тома `./data` и `./models` для голосовой модели, порт 8080 только внутри) и `caddy` (80/443, тома `Caddyfile`, `./data/logs`).
- `Caddyfile` — HTTPS для `{$DOMAIN}`, gzip, `reverse_proxy app:8080` (ждёт до 30 с, пока приложение поднимается), заголовки безопасности, страница «Обновляемся» (RU+UK, код 503) на 502/503/504. Лог ошибок `data/logs/caddy-errors.log` (ротация). В логе вырезаны IP, TLS, заголовки; ссылки `/s/<токен>` маскируются как `/s/***`.
- `.github/workflows/deploy.yml` («Обновить сервер») — запуск на push в `main` и вручную. Заходит по SSH и вызывает только команду `deploy`. Секреты Actions: `DEPLOY_SSH_KEY`, `DEPLOY_HOST`, `DEPLOY_KNOWN_HOSTS` (значения не трогаем).
- `tools/anxiety-deploy.sh` — копия скрипта `/usr/local/bin/anxiety-deploy` на сервере. SSH-ключ может запускать только его. **Правка в репозитории сама на сервер не попадает** — скрипт нужно скопировать вручную.
- `backup.sh` — ночной бэкап по cron (см. db-data.md). `deploy.sh` в корне — старый ручной скрипт, не основной путь.

## Что делает выкладка
`anxiety-deploy`: блокировка flock (ждёт до 10 мин) → `git fetch` + `merge --ff-only origin/main` → `tools/patchnote.py` (готовит патчноут из `patchnotes/`) → `docker compose build app` + `up -d` → если менялся `Caddyfile`, пересоздаёт caddy → ждёт `/health` внутри контейнера до 60 с → «Готово: <коммит>».
Шаг проверки в Actions: до 20 попыток через 6 с открывает публичный `/help`, берёт `<code>…</code>` и сравнивает с первыми 7 символами `GITHUB_SHA`.

## Как проверить версию и здоровье
- Версия на сервере: страница `/help` (на публичном адресе) показывает `<code>коммит</code>`; `?lang=uk` — украинская. Версия = `GIT_COMMIT` из сборки (только буквы/цифры, до 12 знаков).
- Статус выкладки: `gh run list --branch main --limit 1 --json headSha,status,conclusion`.
- `/health` отвечает «ok» **только изнутри** контейнера; через Caddy (заголовки `X-Forwarded-*`) даёт 404 — это нормально, не баг.
- Мини-приложение `/` и `/uk` без подписи Telegram (`?tg=`) показывает заглушку «404: Not Found» — так задумано.

## Объявление в канал патчноутов
Текст положить в `/opt/anxiety-diary/data/announce.md`, затем
`cd /opt/anxiety-diary && sudo docker compose exec -T app python announce.py /data/announce.md` → ответ `ok`.
Шлёт только в канал из `meta.patch_chat`. Предпросмотр локально: `python announce.py --dry файл.md` из `app/`. Формат и лимит 4096 знаков — `patchnotes/README.md`.

## Грабли
- Два push подряд: группа `deploy` в Actions сериализует, но старый прогон может показать «не та версия» — смотри последний.
- Менять `.env` на сервере руками можно, но в репозиторий и в чат значения не попадают.
- `data/` и `models/` — не в образе, это тома; пересборка данные не трогает.
- Новые файлы вне `app/` в образ не попадают (`COPY app/ .`).

## Проверка и тесты
Правка только Docker/Caddy/скрипта: прочитать diff, `docker compose config` (если Docker есть), после слияния — Actions success и `/help`. Код `app/` — см. тесты в других шпаргалках.
