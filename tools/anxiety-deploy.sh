#!/bin/sh
# Копия /usr/local/bin/anxiety-deploy (автообновление из GitHub Actions).
# Ключ ci-deploy может запускать только этот скрипт. После правки — скопировать на сервер.
set -e
exec 9>/tmp/anxiety-deploy.lock
flock -w 600 9
cd /opt/anxiety-diary
OLD="$(git rev-parse --short HEAD)"
git fetch -q origin main
git checkout -q main
git merge -q --ff-only origin/main
GIT_COMMIT="$(git rev-parse --short HEAD)"
echo "Обновляю до $GIT_COMMIT"
if [ "$OLD" != "$GIT_COMMIT" ] && [ -f tools/patchnote.py ]; then
  python3 tools/patchnote.py "$OLD" "$GIT_COMMIT" data/patchnote || echo "Патчноут не собрался"
fi
mkdir -p data/logs
# Сначала собираем образ (старый контейнер в это время работает), потом быстро пересоздаём.
# Пока app перезапускается, Caddy держит запросы до 30 с (lb_try_duration), поэтому 502 не будет.
sudo GIT_COMMIT="$GIT_COMMIT" docker compose build app 2>&1 | tail -2
sudo GIT_COMMIT="$GIT_COMMIT" docker compose up -d 2>&1 | tail -3
# Caddyfile смонтирован файлом: после git checkout контейнер видит старую версию — пересоздаём caddy, если файл поменялся
if ! sudo docker compose exec -T caddy cat /etc/caddy/Caddyfile 2>/dev/null | cmp -s - Caddyfile; then
  echo "Caddyfile изменился — перезапускаю caddy"
  sudo docker compose up -d --force-recreate --no-deps caddy 2>&1 | tail -1
fi
i=0
until sudo docker compose exec -T app python -c "import urllib.request as u;u.urlopen('http://127.0.0.1:8080/health',timeout=2)" >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "$i" -ge 60 ]; then echo "ВНИМАНИЕ: app не ответил на /health за 60 с"; exit 1; fi
  sleep 1
done
echo "Готово: $GIT_COMMIT (app ответил через ~${i} с)"
