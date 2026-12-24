# Reidai

Карта радаров и полицейских рейдов из Facebook-группы, по команде `/reidai` в Telegram.

Три вида меток: 📷 trikojis (мобильный радар, точка), 🚓 reidas (проверка документов и трезвости, точка),
🕵️ nezymetas (полиция без опознавательных знаков, линия по улице, где её видели). В списке под картой у каждой
метки есть ссылка на пост.

## Запуск на OptiPlex

1. Новый бот у @BotFather (токен benz нельзя: два процесса не могут читать один бот).
   Добавь бота в чат.
2. `cp .env.example .env` и заполни `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `VNC_PASSWORD`.
   Необязательно: `GEMINI_API_KEY` (ключ из [AI Studio](https://aistudio.google.com/apikey)). Тогда посты
   читает Gemini, по очереди до шести моделей, а локальная модель Ollama — только если не ответила ни одна. На бесплатном
   тарифе Google использует тексты запросов для улучшения своих продуктов.
3. В `settings.yaml` укажи `group_url` — адрес группы.
4. `docker compose up -d --build`
   Первый старт: скачивается модель Ollama (~3–4 ГБ) и карта улиц Литвы (225 МБ → 3 МБ индекс).
5. Открой `http://<optiplex>:6080/vnc.html`, введи `VNC_PASSWORD` и войди в Facebook
   в окне браузера (один раз; вход хранится в томе `data`). Убедись, что аккаунт состоит в группе.
6. В чате: `/reidai`.

Логи: `docker compose logs -f reidai`.
Проверить без Facebook: `docker compose exec reidai python reidai.py --post "Ukmergės ir Ozo sankryžoj fotikas"`.
