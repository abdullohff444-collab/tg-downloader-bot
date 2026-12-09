# Telegram-бот: видео без водяного знака + музыка

Бот принимает ссылку на видео (TikTok, Instagram, YouTube, X, VK…) и присылает
файл, а по названию песни находит трек на YouTube и присылает mp3.

## Локальный запуск

```bash
pip install -r requirements.txt
cp .env.example .env   # вписать токен от @BotFather
python bot.py
```

## Деплой на Render (бесплатно)

1. Создайте репозиторий на GitHub и загрузите в него файлы этого проекта.
2. На [render.com](https://render.com) нажмите **New + → Blueprint**, выберите
   репозиторий — Render сам прочитает `render.yaml`.
3. Введите токен в переменную `TELEGRAM_BOT_TOKEN` и нажмите **Deploy**.
4. Чтобы бесплатный инстанс не засыпал, пингуйте его URL каждые 5–10 минут
   (например, через [UptimeRobot](https://uptimerobot.com)).

Токен хранится только в переменных окружения Render — в репозиторий его не
кладём.
