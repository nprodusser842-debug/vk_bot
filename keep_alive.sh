#!/bin/bash
# Запускает бота, если он не запущен. Вызывается по расписанию (cron) раз в 5 минут:
# если процесс убит хостингом или упал, через пару минут он поднимется снова.
# Ожидает: проект в ~/vk_bot, окружение Python в ~/botenv.

PROJECT="$HOME/vk_bot"
PY="$HOME/botenv/bin/python"
PIDFILE="$PROJECT/bot.pid"

cd "$PROJECT" || exit 1

is_running() {
    local pid state
    pid="$(cat "$PIDFILE" 2>/dev/null)" || return 1
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null || return 1
    state="$(ps -o stat= -p "$pid" 2>/dev/null | cut -c1)"
    [ "$state" != "Z" ]   # «зомби» — процесс уже завершён
}

if is_running; then
    exit 0   # уже работает
fi

echo "$(date '+%F %T') запуск бота" >> "$PROJECT/keep_alive.log"
nohup "$PY" main.py >> "$PROJECT/bot.log" 2>&1 &
echo $! > "$PIDFILE"
