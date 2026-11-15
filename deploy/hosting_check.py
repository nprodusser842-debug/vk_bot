"""
Проверка, подходит ли хостинг для бота-тренера. Ничего не устанавливает и не меняет, пишет только heartbeat.log
рядом со скриптом. Работает на Python 3.8+.

  python3 hosting_check.py                 — диагностика: версия Python, исходящие соединения, лимиты, библиотеки
  nohup python3 hosting_check.py --heartbeat > /dev/null 2>&1 &
                                           — фоновый процесс: раз в 30 секунд пишет строку в heartbeat.log.
                                             Если хостинг убивает долгие процессы, запись остановится.
  python3 hosting_check.py --report        — показать, как давно и как долго шёл heartbeat
"""

import datetime
import os
import platform
import socket
import ssl
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "heartbeat.log")
INTERVAL = int(os.getenv("HEARTBEAT_INTERVAL", "30"))


def ok(flag):
    return "OK " if flag else "НЕТ"


def check_outbound(url, timeout=10):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "hosting-check"})
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
                return True, "ответ HTTP %s" % resp.status
        except urllib.error.HTTPError as exc:   # сервер ответил кодом ошибки — значит, соединение есть
            return True, "ответ HTTP %s (соединение работает)" % exc.code
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, exc)


def diagnostics():
    print("== Система ==")
    print("Python:", sys.version.split()[0], "| платформа:", platform.platform())
    print("Python 3.9+ (нужен для zoneinfo):", ok(sys.version_info >= (3, 9)))
    print("Пользователь:", os.environ.get("USER") or os.environ.get("LOGNAME") or "?", "| папка:", HERE)
    try:
        import resource
        for name in ("RLIMIT_NPROC", "RLIMIT_AS", "RLIMIT_CPU", "RLIMIT_NOFILE"):
            soft, hard = resource.getrlimit(getattr(resource, name))
            fmt = lambda v: "без лимита" if v == resource.RLIM_INFINITY else str(v)
            print("Лимит %s: %s (жёсткий %s)" % (name[7:], fmt(soft), fmt(hard)))
    except Exception:  # noqa: BLE001
        print("Лимиты процесса прочитать не удалось")

    print("\n== Исходящие соединения (нужны боту) ==")
    for name, url in (("VK API", "https://api.vk.com/method/utils.getServerTime"),
                      ("DeepSeek API", "https://api.deepseek.com"),
                      ("PyPI (установка библиотек)", "https://pypi.org/simple/")):
        good, info = check_outbound(url)
        print("%-28s %s  %s" % (name, ok(good), info))

    print("\n== Библиотеки (для информации; установим сами) ==")
    for module in ("zoneinfo", "sqlite3", "ssl", "venv", "flask", "vk_api"):
        try:
            __import__(module)
            print("%-10s %s" % (module, ok(True)))
        except Exception as exc:  # noqa: BLE001
            print("%-10s %s  (%s)" % (module, ok(False), type(exc).__name__))
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo("Asia/Yekaterinburg")
        print("База часовых поясов:", ok(True))
    except Exception as exc:  # noqa: BLE001
        print("База часовых поясов: НЕТ (%s) — понадобится пакет tzdata" % type(exc).__name__)

    print("\n== Можно ли открыть свой порт ==")
    try:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        print("Свой порт на 127.0.0.1:", ok(True), "(порт %s)" % s.getsockname()[1])
        s.close()
    except Exception as exc:  # noqa: BLE001
        print("Свой порт на 127.0.0.1: НЕТ (%s)" % exc)
    print("\nДальше запустите проверку фонового процесса:")
    print("  nohup python3 hosting_check.py --heartbeat > /dev/null 2>&1 &")


def heartbeat():
    """Имитирует бота: главный поток + фоновый поток, раз в INTERVAL секунд пишет строку в heartbeat.log."""
    started = datetime.datetime.now()
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("START pid=%s %s\n" % (os.getpid(), started.isoformat(timespec="seconds")))
    beat = {"n": 0}

    def background():
        while True:
            time.sleep(INTERVAL)
            beat["n"] += 1

    threading.Thread(target=background, daemon=True).start()
    while True:
        time.sleep(INTERVAL)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("beat pid=%s %s thread_beats=%s\n" % (os.getpid(), datetime.datetime.now().isoformat(timespec="seconds"), beat["n"]))


def report():
    if not os.path.exists(LOG):
        print("heartbeat.log нет — фоновая проверка ещё не запускалась.")
        return
    lines = [l.strip() for l in open(LOG, encoding="utf-8") if l.strip()]
    starts = [l for l in lines if l.startswith("START")]
    beats = [l for l in lines if l.startswith("beat")]
    print("Запусков процесса:", len(starts), "| записей heartbeat:", len(beats))
    if not beats:
        print("Записей heartbeat ещё нет (подождите минуту) или процесс сразу убили.")
        return
    first = datetime.datetime.fromisoformat(starts[-1].split()[-1])
    last = datetime.datetime.fromisoformat(beats[-1].split()[2])
    now = datetime.datetime.now()
    print("Последний запуск:", first.isoformat(sep=" "))
    print("Последняя запись:", last.isoformat(sep=" "), "(%s назад)" % str(now - last).split(".")[0])
    print("Процесс прожил:", str(last - first).split(".")[0])
    if (now - last).total_seconds() > INTERVAL * 3:
        print("ВЫВОД: запись остановилась — процесс завершён (хостинг убивает фоновые процессы или процесс упал).")
    else:
        print("ВЫВОД: процесс жив и пишет. Проверьте ещё раз через несколько часов и после выхода из SSH.")


if __name__ == "__main__":
    if "--heartbeat" in sys.argv:
        heartbeat()
    elif "--report" in sys.argv:
        report()
    else:
        diagnostics()
