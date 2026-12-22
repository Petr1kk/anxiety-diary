# Бот (aiogram 3)

Весь бот — в `app/main.py` (там же веб-сервер). Второй файл `app/uk_bot.py` — украинские тексты. `UkMiddleware` подбирает язык. Токен бота — только из `.env`.

## Где что искать (по именам функций)
- Вспомогательное: `uk_kb`, `help_url`, `allowed` (кто допущен), `e2e_allowed`, `open_kb` (кнопка «Открыть дневник»), `touch` (отметка активности).
- Приглашения:
  - доверенный человек: `cmd_start_trust`, `cb_trust`, `notify_trusted`;
  - психолог: `cmd_start_psy`, `psy_open_kb`, `cb_psy` (подробно — psychologist-access.md).
  Ссылка вида `t.me/<бот>?start=trust_…` / `start=psy_…` — это deep link; обработчик выбирается по `magic=F.args.startswith(...)`.
- Команды: `cmd_start`, `cmd_resetpin` (сброс PIN), `cmd_help`, `cmd_stats` (+ `stats_text`, `errors_line`), `cmd_reminders`, `cmd_patchnote`.
- Патчноуты и канал: `patch_stats`, `patch_send`, `patch_connect`, `on_my_member` (бот добавлен в канал), `on_patch_cmd`, `patch_on_start`. Канал хранится в `meta.patch_chat`. Файл `app/patchnote.py` и `app/announce.py` — разбор и отправка.
- Входящие из чата: `to_inbox`, `bind_kb`, `apply_inbox`, `bind_inbox`, `on_voice`, `voice_to_text` (распознавание — `app/transcribe.py`, модель в `./models`), `on_text`, `cb_bind`. Содержимое попадает в таблицу `inbox`.
- Ошибки бота: `on_bot_error` (журнал `app/errlog.py`).
- Фон: `reminders_loop` / `check_reminders` (напоминания), запуск всего — `main()`.
- Вечернее напоминание — `send_reminders` / `send_reminder`. `users.last_remind`: «дата?» перед отправкой, «дата» после успеха, пусто после точной неудачи (429, 5xx, нет соединения) — тогда повтор на следующем проходе, пока идёт `REMIND_HOUR`. Осталось «дата?» (таймаут, обрыв, перезапуск посреди отправки) — исход неизвестен, сегодня больше не шлём: лучше пропуск, чем дубль. `meta.remind_day` ставится, только когда неотправленных нет. Скорость до 20/с, при 429 ждём до 90 с. Тесты: `tests/test_reminders_retry.py`, `tests/test_remind_once.py`.
- Напоминания об открытой записи и о входящих, статистика админам — `send_notices` (`entry_notices`, `inbox_notices`, `stats_notices`); саму отправку и разбор ошибок делает `deliver`, общий с вечерними. Отметка «больше не слать» ставится до отправки и снимается только при точной неудаче. `nudged` в `entries` и `inbox`: 0 — не слали, 1 — больше не слать, −1, −2… — столько раз точно не дошло (после `NOTIFY_TRIES` = 12 становится 1). У статистики такие же отметки по каждому админу в `meta.stats_marks`, `meta.stats_sent` ставится, когда закончили со всеми. При 429 проход прерывается, до срока (`quiet_until`, в памяти) эти уведомления не шлём. Тест: `tests/test_notify_retry.py`.
- Ошибки aiogram у версий 3.31 и 3.34 устроены по-разному (`e.original` / `__cause__`, `ClientDecodeError.data`): правки проверять на версии из `requirements.txt`.

## Грабли
- Порядок регистрации обработчиков важен: deep link `/start psy_…` должен идти раньше общего `cmd_start`, а `on_text` — последним, иначе перехватит всё.
- Секреты и содержимое записей в сообщения и логи не писать; Telegram id не показывать, пользователь внутри — псевдоним `h`.
- Любой новый видимый текст нужен на двух языках (русский + украинский).
- Бот и сайт — один процесс: падение в боте может уложить `/health`.
- Telegram на телефоне сессии не проверяют — только логика и тесты.

## Проверка и тесты
- Точечно: `python tests/test_voice_bind.py` (входящие), `tests/test_voice_progress.py`, `tests/test_psy_invite.py` (приглашения), `tests/test_browser404.py`.
- Проверка текста патчноута без отправки: `python announce.py --dry файл.md` из `app/`.
- Полный прогон — один раз перед слиянием.
