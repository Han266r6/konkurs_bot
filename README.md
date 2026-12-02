# Telegram Giveaway Randomizer Bot

Чистый автономный Telegram-бот для проведения розыгрышей с проверкой подписки на основной и дополнительные каналы-спонсоры.

## Запуск на GitHub + Render

1. Загрузите файлы `bot.mjs`, `package.json`, `render.yaml`, `.env.example` в ваш репозиторий на **GitHub**.
2. В панели **Render** нажмите **New + → Web Service** и подключите репозиторий.
3. Укажите команды:
   - **Build Command**: `npm install`
   - **Start Command**: `npm start`
4. В разделе **Environment Variables** добавьте:
   - `BOT_TOKEN` — токен вашего бота от @BotFather
   - `ADMIN_IDS` — ваш числовой Telegram ID (можно узнать через бота при первом `/start` или через @userinfobot)
5. Добавьте бота **администратором** в ваш основной канал и во все проверяемые каналы-спонсоры (чтобы работал `getChatMember`).
6. Откройте бота в Telegram и нажмите **Start** — внизу сразу появится меню с готовыми кнопками и эмодзи-стикерами.
