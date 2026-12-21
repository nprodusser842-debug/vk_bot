#!/bin/bash
# Перезапуск бота одной командой:  bash ~/vk_bot/restart.sh
# 1) останавливает старый процесс и ДОЖИДАЕТСЯ, пока он завершится (если не реагирует — убивает принудительно);
# 2) запускает нового через keep_alive.sh;
# 3) просит хостинг перезапустить веб-приложение (файл ~/.restart-app) и показывает итог.
# Раньше «kill» и «keep_alive.sh» подряд не поднимали бота: скрипт видел ещё не завершившийся процесс и выходил.

PROJECT="$HOME/vk_bot"
PIDFILE="$PROJECT/bot.pid"
WAIT="${RESTART_WAIT:-20}"      # сколько секунд ждать мягкого завершения

alive() {   # процесс есть и это не «зомби»
    local pid="$1" state
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null || return 1
    state="$(ps -o stat= -p "$pid" 2>/dev/null | cut -c1)"
    [ "$state" != "Z" ]
}

old="$(cat "$PIDFILE" 2>/dev/null)"
if alive "$old"; then
    echo "Останавливаю бота (PID $old)…"
    kill "$old" 2>/dev/null
    for _ in $(seq 1 "$WAIT"); do
        alive "$old" || break
        sleep 1
    done
    if alive "$old"; then
        echo "Не завершился за ${WAIT} с — убиваю принудительно."
        kill -9 "$old" 2>/dev/null
        sleep 1
    fi
else
    echo "Старый процесс не найден — просто запускаю."
fi

bash "$PROJECT/keep_alive.sh"
sleep 3
touch "$HOME/.restart-app"

new="$(cat "$PIDFILE" 2>/dev/null)"
if alive "$new"; then
    echo "Бот запущен, PID $new."
    echo "Лог: tail -n 20 $PROJECT/bot.log   (ищи строку «Слушаю сообщения»)"
else
    echo "Бот НЕ запустился. Смотри: tail -n 30 $PROJECT/bot.log"
    exit 1
fi
