#!/bin/bash
# Первая установка бота на хостинг без терминала. Запускается один раз из «Планировщика CRON» панели.
# В домашней папке должны лежать: vk_bot-web.zip, .env (или env.txt), fitness_bot.db (необязательно).
# Результат и ошибки пишет в ~/setup.log; когда всё готово, создаёт ~/setup.done и больше ничего не делает.

cd "$HOME" || exit 1
[ -f setup.done ] && exit 0
exec >> "$HOME/setup.log" 2>&1
echo "=== $(date '+%F %T') начало установки ==="

PYBASE="${PYBASE:-/opt/python/python-3.11/bin/python}"
fail() { echo "ОШИБКА: $1"; exit 1; }

# 1. Распаковка проекта (один раз)
if [ ! -f vk_bot/main.py ]; then
    [ -f vk_bot-web.zip ] || fail "в домашней папке нет vk_bot-web.zip"
    "$PYBASE" -m zipfile -e vk_bot-web.zip "$HOME" || fail "не удалось распаковать архив"
fi
[ -f vk_bot/main.py ] || fail "после распаковки нет vk_bot/main.py"

# 2. Ключи и база
for src in .env env.txt; do
    if [ -f "$src" ] && [ ! -f vk_bot/.env ]; then
        mv "$src" vk_bot/.env
    fi
done
[ -f vk_bot/.env ] || fail "нет файла .env (загрузите его в домашнюю папку)"
# на хостинге веб запускается иначе: порт и адрес из ноутбучного .env не нужны
sed -i -e '/^[[:space:]]*WEB_PORT=/d' -e '/^[[:space:]]*WEB_HOST=/d' vk_bot/.env
chmod 600 vk_bot/.env
if [ -f fitness_bot.db ] && [ ! -f vk_bot/db/fitness_bot.db ]; then
    mkdir -p vk_bot/db && mv fitness_bot.db vk_bot/db/fitness_bot.db
fi

# 3. Окружение и библиотеки
if [ ! -x botenv/bin/python ]; then
    "$PYBASE" -m venv botenv || fail "не удалось создать окружение (проверьте путь $PYBASE)"
fi
if [ -z "$SKIP_PIP" ]; then
    botenv/bin/python -m pip install --upgrade pip || fail "pip не обновился"
    botenv/bin/python -m pip install -r vk_bot/requirements.txt || fail "не установились библиотеки"
fi

# 4. Запуск бота
bash vk_bot/keep_alive.sh
sleep 5
echo "--- bot.log ---"
tail -n 15 vk_bot/bot.log 2>/dev/null
touch setup.done
echo "=== $(date '+%F %T') установка завершена ==="
