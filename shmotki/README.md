# Shmotki

Поиск вещей на Facebook Marketplace, Skelbiu, Vinted, Kaina24 и Kainos по вопросу в теме «Shmotki»
Telegram-группы. Ответ приходит туда же.

Пример: «зимняя куртка мужская L до 60», «iPhone 13 128 от 250 до 400», «коляска только vinted».

Электроника и детали — `/elektronika raspberry pi 3b+`: ищет только в Anodas, RCL, Lemona и Evita
(список магазинов команды — `commands:` в `settings.yaml`).

Автозапчасти и масла — `/auto 5w30`, `/auto stabdžių diskai Golf 5`.

Новые листовки Lidl «NE MAISTO PREKIŲ PASIŪLYMAI» бот сам присылает в тему из `LIDL_THREAD_ID`
(PDF и ссылка, проверка раз в 3 часа; список листовок — `lidl_leaflets` в `settings.yaml`).

## Запуск на OptiPlex

1. Бот из @BotFather (свой, не reidai/benz). Там же: `/setprivacy` → выбрать бота → **Disable**,
   иначе в группе он видит только /команды. Если бот уже был в группе — удали и добавь заново,
   чтобы настройка применилась.
2. Добавь бота в группу.
3. `cp .env.example .env`, заполни `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (тот же, что у reidai),
   `VNC_PASSWORD`. Для прокси Surfshark — `SURFSHARK_USER` и `SURFSHARK_PASS` из benz/.env
   (без них браузер ходит напрямую). Необязательно: `GEMINI_API_KEY` (можно тот же, что у reidai) — тогда
   вопросы читает Gemini, а локальная модель Ollama — только если Gemini не ответил. На бесплатном тарифе
   Google использует тексты запросов для улучшения своих продуктов.
4. `docker compose up -d --build`
5. Узнай номер темы: напиши что-нибудь в теме Shmotki и посмотри `docker compose logs shmotki` —
   там строка `ignored a message in chat ..., topic 12`. Впиши `TELEGRAM_THREAD_ID=12` в `.env`
   и `docker compose up -d`. Так же для листовок Lidl: напиши в теме Lidlos и впиши её номер в
   `LIDL_THREAD_ID`.
6. Открой `http://<optiplex>:6081/vnc.html`, введи `VNC_PASSWORD`, в окне браузера открой
   facebook.com и войди (один раз; вход хранится в томе `data`).
7. В теме Shmotki: `/help` или просто вопрос.

Если в ответе написано, что сайт просит доказать, что ты человек — открой noVNC и пройди проверку
в соответствующей вкладке, потом спроси ещё раз.

Логи: `docker compose logs -f shmotki`.
Проверить без Telegram: `docker compose exec shmotki python shmotki.py --ask "зимняя куртка до 60"`.
