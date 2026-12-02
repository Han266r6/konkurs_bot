# Telegram Giveaway Randomizer Bot

Чистый Python-бот для запуска через GitHub и Render.

1. Загрузите `new_bot.py`, `database.py`, `requirements.txt`, `render.yaml` в новый репозиторий GitHub.
2. В Render создайте Web Service:
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `python new_bot.py`
3. Добавьте `BOT_TOKEN` и `ADMIN_IDS` (6640701495) в Environment Variables.
4. Добавьте бота администратором в свой канал и во все проверяемые каналы-спонсоры.
