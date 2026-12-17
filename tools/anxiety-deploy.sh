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
sudo GIT_COMMIT="$GIT_COMMIT" docker compose up -d --build 2>&1 | tail -3
echo "Готово: $GIT_COMMIT"
