# db.py
"""
Модуль для работы с базой данных SQLite.
Хранит профили пользователей, состояние FSM-онбординга,
доступный инвентарь, программы тренировок и историю отчётов.

Все метки времени created_at / updated_at хранятся в UTC (CURRENT_TIMESTAMP).
"""

import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fitness_bot.db")

VALID_SOURCE_TYPES = {"custom", "ai_generated"}
_LOCATIONS = ("gym", "home", "street")  # места тренировок (см. core.locations)

# Внутренние ID аккаунтов. У старых VK-пользователей ID совпадает с VK ID (он всегда меньше этой границы),
# новые аккаунты без VK получают ID от WEB_ID_START — пересечься с VK ID они не могут.
WEB_ID_START = 10_000_000_000
PROVIDERS = ("vk", "web")  # откуда пришёл человек: VK или веб (логин/пароль)


@contextmanager
def get_connection(immediate: bool = False):
    """
    Контекстный менеджер для безопасной работы с транзакциями SQLite.

    immediate=True — сразу берёт блокировку на запись (BEGIN IMMEDIATE).
    Нужно для операций вида «прочитал -> изменил -> записал», чтобы два
    параллельных запроса не затирали изменения друг друга.
    """
    conn = sqlite3.connect(DB_FILE, timeout=10)  # ждём освобождения блокировки, а не падаем сразу
    conn.row_factory = sqlite3.Row  # доступ к колонкам по имени
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _loads(value: Optional[str], default: Any) -> Any:
    """Безопасный json.loads: битые/пустые данные не должны ронять бота."""
    if not value:
        return default
    try:
        result = json.loads(value)
    except (TypeError, ValueError):
        return default
    return default if result is None else result


def _ensure_column(cursor: sqlite3.Cursor, table: str, column: str, ddl: str) -> None:
    """Добавляет колонку в уже существующую таблицу, если её там ещё нет."""
    existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db():
    """Инициализация схемы базы данных (идемпотентна, можно вызывать при каждом старте)."""
    with get_connection() as conn:
        cursor = conn.cursor()

        # 1. Основная таблица пользователей и состояния FSM
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,           -- VK ID пользователя
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            fsm_state TEXT DEFAULT 'NEW',          -- Текущий шаг в анкете/боте
            fsm_draft TEXT DEFAULT '{}',           -- JSON с черновиком ответов онбординга
            is_active INTEGER DEFAULT 1,           -- Завершен ли онбординг (1 - готов к тренировкам)
            last_submission_date TEXT              -- Защита от дублей отчетов в один день (YYYY-MM-DD)
        );
        """)

        # 2. Профиль и физические параметры
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            user_id INTEGER PRIMARY KEY,
            goal TEXT,                             -- 'hypertrophy', 'strength', 'fat_loss', 'recomp'
            height REAL,                           -- см
            weight REAL,                           -- кг
            age INTEGER,
            sex TEXT,                              -- 'male', 'female' или NULL
            training_exp TEXT,                     -- 'beginner', 'intermediate', 'advanced'
            injuries TEXT DEFAULT '[]',            -- JSON-массив суставов: ["knees", "lower_back"]
            allow_axial INTEGER DEFAULT 1,         -- Разрешена ли осевая нагрузка (0 - запрещена)
            other_sports TEXT,                     -- Описание других нагрузок (бег, борьба, физический труд)
            supplements TEXT,                      -- Креатин, протеин, фарма и т.д.
            location_type TEXT,                    -- 'gym', 'home', 'street' или 'mixed' (несколько мест в расписании)
            locations_by_day TEXT DEFAULT '{}',    -- JSON {"0": "gym", "2": "street"}: место тренировки по дням недели
            days_per_week INTEGER,                 -- Сколько дней в неделю готов тренироваться (1-7, сводно)
            session_minutes INTEGER,               -- Средняя желаемая длительность тренировки, минут (сводно)
            training_days TEXT DEFAULT '[]',       -- JSON-массив дней недели (0=Пн ... 6=Вс), нужен для напоминаний
            session_minutes_by_day TEXT DEFAULT '{}', -- JSON {"0": 60, "2": 45, ...}: длительность по дням, если отличается
            session_ranges_by_day TEXT DEFAULT '{}', -- JSON {"0": [90, 120]}: длительность диапазоном (в minutes_by_day — его середина)
            split_preference TEXT,                 -- 'full_body' | 'upper_lower' | 'ppl' | 'bro_split' | NULL
            base_lifts TEXT DEFAULT '{}',          -- JSON с известными рабочими весами/повторами ключевых движений
            base_lifts_text TEXT,                  -- Как атлет описал свои показатели своими словами
            weights_range TEXT DEFAULT '{}',       -- JSON: диапазон/шаг гантелей, мин. блин для штанги
            weights_range_text TEXT,               -- Как атлет описал наличный разброс весов своими словами
            muscle_focus TEXT DEFAULT '[]',        -- JSON: группы, на которые атлет хочет сделать упор (chest/back/shoulders/legs/arms/core)
            muscle_skip TEXT DEFAULT '[]',         -- JSON: группы, которые атлет качать не хочет (минимальный объём)
            muscle_prefs_text TEXT,                -- Пожелания по мышцам дословно
            reminders_enabled INTEGER DEFAULT 1,   -- Напоминания о тренировке (вечер накануне + утро в день)
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 3. Доступный инвентарь пользователя (теги совпадают с exercises_db.py)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_equipment (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            equipment_tag TEXT NOT NULL,           -- например: 'barbell', 'dumbbells', 'cable_crossover'
            UNIQUE(user_id, equipment_tag),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 3b. Инвентарь по местам тренировок (смешанные программы: в зале, дома и на улице он разный).
        #     user_equipment при этом хранит объединение — им пользуются проверки весов и старый код.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS location_equipment (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            location TEXT NOT NULL,                -- 'gym' | 'home' | 'street'
            equipment_tag TEXT NOT NULL,
            UNIQUE(user_id, location, equipment_tag),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 4. Программа тренировок
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS programs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,                   -- Название программы (например, "Full Body 3 дня")
            overview TEXT,                         -- Обзор: почему программа составлена именно так
            source_type TEXT NOT NULL,             -- 'custom' (загрузил сам) или 'ai_generated' (сделал бот)
            is_active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 5. Упражнения программы по дням
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS program_exercises (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            program_id INTEGER NOT NULL,
            day_name TEXT NOT NULL,                -- 'День 1 (Понедельник)' или 'День А'
            day_order INTEGER NOT NULL,            -- Порядок дня в сплите (1, 2, 3...)
            exercise_order INTEGER NOT NULL,       -- Порядковый номер упражнения в тренировке
            exercise_id TEXT,                      -- id из exercises_db.py (если есть)
            exercise_name TEXT NOT NULL,           -- Текстовое название
            sets INTEGER NOT NULL,
            reps TEXT NOT NULL,                    -- '8-12', '5', '10-15'
            target_weight REAL NOT NULL,           -- Базовый/текущий рабочий вес (кг)
            rir INTEGER DEFAULT 2,                 -- Запас повторений
            rest_seconds INTEGER DEFAULT 90,       -- Время отдыха
            notes TEXT,
            location TEXT,                         -- место дня ('gym' | 'home' | 'street'); NULL — не задано (старые/свои программы)
            FOREIGN KEY (program_id) REFERENCES programs(id) ON DELETE CASCADE
        );
        """)

        # 6. Журнал отправленных напоминаний — защита от дублей при перезапуске/повторной проверке
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS reminder_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            local_date TEXT NOT NULL,              -- YYYY-MM-DD (дата в часовом поясе бота)
            kind TEXT NOT NULL,                    -- 'evening' (накануне) | 'morning' (в день тренировки)
            sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, local_date, kind),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 7. Логи тренировок и отчётов
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS workout_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            workout_date TEXT NOT NULL,            -- YYYY-MM-DD
            day_name TEXT,
            user_report TEXT NOT NULL,
            coach_reply TEXT NOT NULL,
            program_id INTEGER,                    -- по какой программе была тренировка
            weights_before TEXT DEFAULT '{}',      -- JSON {id упражнения: вес до отчёта} — нужен для «Исправление:»
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 7a. Пропущенные тренировки: пропущенный день программы считается пройденным (цикл идёт дальше), отчёта нет
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS skipped_workouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            program_id INTEGER,
            slot_date TEXT NOT NULL,               -- YYYY-MM-DD: тренировка по расписанию, которую пропустили
            day_name TEXT,                         -- какой день программы был пропущен
            recorded_on TEXT,                      -- YYYY-MM-DD: когда бот узнал о пропуске (дата в часовом поясе бота)
            UNIQUE(user_id, slot_date),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 8. Упражнения, которые атлет не может или не хочет делать (травма, нет оборудования) — действуют при любой пересборке
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS exclusions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            exercise_key TEXT NOT NULL,            -- id из библиотеки, а для своих упражнений — нормализованное название
            exercise_id TEXT,
            exercise_name TEXT NOT NULL,
            reason TEXT,
            expires_on TEXT,                       -- YYYY-MM-DD; NULL — пока атлет сам не вернёт упражнение
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, exercise_key),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 9. История рабочих весов по отчётам: по ней видно динамику, застой и текущие силовые
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS weight_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            program_id INTEGER,
            log_id INTEGER,                        -- отчёт, после которого вес стал таким (для «Исправления» запись пересоздаётся)
            workout_date TEXT NOT NULL,
            exercise_key TEXT NOT NULL,
            exercise_id TEXT,
            exercise_name TEXT NOT NULL,
            weight REAL NOT NULL,                  -- рабочий вес на следующую тренировку после этого отчёта
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 9. Внешние идентификаторы аккаунта (VK ID и т. п.). users.user_id — внутренний ID аккаунта,
        #    а «кто это в VK» хранится здесь, поэтому один аккаунт можно открыть и в VK, и в вебе.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS identities (
            provider TEXT NOT NULL,                -- 'vk'
            external_id TEXT NOT NULL,             -- для VK: числовой ID пользователя
            user_id INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (provider, external_id),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_identities_user ON identities(user_id, provider)")
        # Все уже существующие пользователи пришли из VK: их внутренний ID равен VK ID
        cursor.execute(
            "INSERT OR IGNORE INTO identities (provider, external_id, user_id) "
            "SELECT 'vk', CAST(user_id AS TEXT), user_id FROM users WHERE user_id < ?",
            (WEB_ID_START,),
        )

        # 10. История переписки с ботом. Сюда попадает всё, что бот отправляет (включая напоминания, которые он пишет сам),
        #     поэтому веб-клиент видит ту же переписку, что и VK. Word-файл хранится прямо в сообщении.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            direction TEXT NOT NULL,               -- 'in' (от человека) | 'out' (от бота)
            text TEXT NOT NULL,
            keyboard TEXT,                         -- JSON кнопок (core.ui.Keyboard.to_dict) или NULL
            file_name TEXT,                        -- имя прикреплённого .docx
            file_data BLOB,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id, id)")

        # 11. Веб-сессии: браузер хранит случайный токен в cookie, в БД лежит только его хеш
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS web_sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_web_sessions_user ON web_sessions(user_id)")

        # 12. Вход по логину и паролю (необязателен: можно входить только через VK). Пароль — только хеш.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS web_credentials (
            user_id INTEGER PRIMARY KEY,
            login TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        """)

        # 13. Одноразовые коды для входа через VK и привязки VK к веб-аккаунту: сайт показывает код,
        #     человек отправляет его боту в VK. В БД лежат только хеши (кода и «пропуска» браузера).
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS vk_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code_hash TEXT NOT NULL UNIQUE,
            poll_hash TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,                    -- 'link' (привязать VK к текущему аккаунту) | 'login' (войти в аккаунт VK)
            user_id INTEGER,                       -- веб-аккаунт, к которому привязываем (для 'link')
            status TEXT NOT NULL DEFAULT 'pending',-- pending | confirmed | conflict | done | failed
            reason TEXT,                           -- причина отказа (для failed)
            vk_account_id INTEGER,                 -- аккаунт того, кто прислал код в VK
            expires_at REAL NOT NULL,              -- unix-время
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE SET NULL
        );
        """)

        # --- Миграция старых баз: добавляем недостающие колонки ---
        _ensure_column(cursor, "users", "timezone", "TEXT")  # IANA-имя пояса человека; NULL — пояс бота (BOT_TIMEZONE)
        _ensure_column(cursor, "profiles", "sex", "TEXT")
        _ensure_column(cursor, "profiles", "days_per_week", "INTEGER")
        _ensure_column(cursor, "profiles", "session_minutes", "INTEGER")
        _ensure_column(cursor, "profiles", "split_preference", "TEXT")
        _ensure_column(cursor, "profiles", "base_lifts", "TEXT DEFAULT '{}'")
        _ensure_column(cursor, "profiles", "base_lifts_text", "TEXT")
        _ensure_column(cursor, "profiles", "training_days", "TEXT DEFAULT '[]'")
        _ensure_column(cursor, "profiles", "session_minutes_by_day", "TEXT DEFAULT '{}'")
        _ensure_column(cursor, "profiles", "session_ranges_by_day", "TEXT DEFAULT '{}'")
        _ensure_column(cursor, "profiles", "weights_range", "TEXT DEFAULT '{}'")
        _ensure_column(cursor, "profiles", "weights_range_text", "TEXT")
        _ensure_column(cursor, "profiles", "reminders_enabled", "INTEGER DEFAULT 1")
        _ensure_column(cursor, "profiles", "muscle_focus", "TEXT DEFAULT '[]'")
        _ensure_column(cursor, "profiles", "muscle_skip", "TEXT DEFAULT '[]'")
        _ensure_column(cursor, "profiles", "muscle_prefs_text", "TEXT")
        _ensure_column(cursor, "profiles", "sports_load", "TEXT DEFAULT '[]'")
        _ensure_column(cursor, "profiles", "refresh_next_offer", "TEXT")
        _ensure_column(cursor, "profiles", "locations_by_day", "TEXT DEFAULT '{}'")
        _ensure_column(cursor, "program_exercises", "location", "TEXT")
        # Второй вариант упражнения (прямой/Z-гриф, прямая/канатная рукоять): чередуется с основным по неделям
        _ensure_column(cursor, "program_exercises", "alt_exercise_id", "TEXT")
        _ensure_column(cursor, "program_exercises", "alt_target_weight", "REAL")
        _ensure_column(cursor, "programs", "variant_week", "INTEGER DEFAULT 0")
        _ensure_column(cursor, "weight_history", "missed", "INTEGER DEFAULT 0")   # 1 — норма упражнения в этом отчёте не выполнена
        _ensure_column(cursor, "programs", "variant_cal", "INTEGER DEFAULT 0")   # 1 — variant_week считается по неделям пн–вс
        _ensure_column(cursor, "programs", "overview", "TEXT")
        _ensure_column(cursor, "programs", "parent_program_id", "INTEGER")
        _ensure_column(cursor, "programs", "change_reason", "TEXT")
        _ensure_column(cursor, "workout_logs", "program_id", "INTEGER")
        _ensure_column(cursor, "workout_logs", "weights_before", "TEXT DEFAULT '{}'")

        # --- Миграция данных: у пользователя должна быть максимум одна активная программа ---
        cursor.execute("""
            UPDATE programs SET is_active = 0
            WHERE is_active = 1
              AND id NOT IN (SELECT MAX(id) FROM programs WHERE is_active = 1 GROUP BY user_id)
        """)

        # --- Индексы (SQLite не создаёт их автоматически для внешних ключей) ---
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_programs_one_active
            ON programs(user_id) WHERE is_active = 1
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_program_exercises_order
            ON program_exercises(program_id, day_order, exercise_order)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_workout_logs_user_date
            ON workout_logs(user_id, workout_date)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_weight_history_lookup
            ON weight_history(user_id, exercise_key, workout_date)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_weight_history_log ON weight_history(log_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_reminder_log_lookup
            ON reminder_log(local_date, kind)
        """)

    # WAL: читатели не блокируют писателя; режим сохраняется в файле БД.
    # Переключение журнала нельзя делать внутри транзакции, поэтому отдельным соединением.
    conn = sqlite3.connect(DB_FILE, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
    finally:
        conn.close()


# ==================== ОПЕРАЦИИ С ПОЛЬЗОВАТЕЛЯМИ И FSM ====================

def get_or_create_user(user_id: int) -> Dict[str, Any]:
    """Возвращает пользователя, либо создаёт нового с начальным FSM-статусом."""
    with get_connection() as conn:
        # INSERT OR IGNORE — безопасно при одновременных сообщениях от нового пользователя
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id, fsm_state, fsm_draft, is_active) "
            "VALUES (?, 'NEW', '{}', 0)",
            (user_id,),
        )
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

        user_dict = dict(row)
        user_dict["fsm_draft"] = _loads(user_dict["fsm_draft"], {})
        return user_dict


# ==================== АККАУНТЫ И ВНЕШНИЕ ИДЕНТИФИКАТОРЫ ====================

def create_account() -> int:
    """Создаёт пустой аккаунт без VK (для веба) и возвращает его внутренний ID (от WEB_ID_START)."""
    with get_connection(immediate=True) as conn:
        row = conn.execute("SELECT MAX(user_id) FROM users WHERE user_id >= ?", (WEB_ID_START,)).fetchone()
        new_id = (row[0] + 1) if row and row[0] is not None else WEB_ID_START
        conn.execute(
            "INSERT INTO users (user_id, fsm_state, fsm_draft, is_active) VALUES (?, 'NEW', '{}', 0)", (new_id,)
        )
        return new_id


def resolve_vk_account(vk_id: int) -> int:
    """
    Внутренний ID аккаунта по VK ID; для нового человека создаёт аккаунт и привязывает к нему VK.
    У аккаунта, созданного через VK, внутренний ID равен VK ID (так же, как было до появления веба).
    """
    with get_connection(immediate=True) as conn:
        row = conn.execute(
            "SELECT user_id FROM identities WHERE provider = 'vk' AND external_id = ?", (str(vk_id),)
        ).fetchone()
        if row:
            return row["user_id"]
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id, fsm_state, fsm_draft, is_active) "
            "VALUES (?, 'NEW', '{}', 0)", (vk_id,),
        )
        conn.execute(
            "INSERT INTO identities (provider, external_id, user_id) VALUES ('vk', ?, ?)", (str(vk_id), vk_id)
        )
        return vk_id


def get_external_id(user_id: int, provider: str) -> Optional[str]:
    """Внешний ID аккаунта у провайдера (для VK — тот, кому писать сообщения) или None, если не привязан."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT external_id FROM identities WHERE user_id = ? AND provider = ?", (user_id, provider)
        ).fetchone()
        return row["external_id"] if row else None


def link_identity(user_id: int, provider: str, external_id: str) -> bool:
    """
    Привязывает внешний ID к аккаунту. False — если он уже принадлежит другому аккаунту
    или у этого аккаунта уже привязан другой ID того же провайдера. Повторная привязка того же — True.
    """
    external_id = str(external_id)
    with get_connection(immediate=True) as conn:
        owner = conn.execute(
            "SELECT user_id FROM identities WHERE provider = ? AND external_id = ?", (provider, external_id)
        ).fetchone()
        if owner:
            return owner["user_id"] == user_id
        if conn.execute(
            "SELECT 1 FROM identities WHERE user_id = ? AND provider = ?", (user_id, provider)
        ).fetchone():
            return False
        if not conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone():
            return False
        conn.execute(
            "INSERT INTO identities (provider, external_id, user_id) VALUES (?, ?, ?)",
            (provider, external_id, user_id),
        )
        return True


MESSAGE_RETENTION_DAYS = 180


def prune_messages(days: int = MESSAGE_RETENTION_DAYS) -> int:
    """Удаляет из истории переписки сообщения старше days дней (вместе с Word-файлами). Возвращает их число."""
    with get_connection() as conn:
        return conn.execute(
            "DELETE FROM messages WHERE created_at < datetime('now', ?)", (f"-{int(days)} days",)
        ).rowcount


FILE_REMOVED_NOTE = "\n(файл удалён по сроку хранения — запроси план заново)"


def file_retention_days() -> int:
    """Сколько дней хранить Word-файлы в истории: FILE_RETENTION_DAYS из .env, по умолчанию 14."""
    raw = os.getenv("FILE_RETENTION_DAYS", "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else 14


def prune_files(days: Optional[int] = None) -> int:
    """
    Убирает Word-файлы из старых сообщений (текст остаётся, к нему дописывается пояснение). Файл всегда можно получить
    заново («моя программа», «план на завтра»), а каждая копия весит ~37 КБ и попадает во все резервные копии базы.
    Возвращает, сколько файлов убрано.
    """
    days = file_retention_days() if days is None else days
    with get_connection() as conn:
        return conn.execute(
            "UPDATE messages SET file_data = NULL, text = text || ? "
            "WHERE file_data IS NOT NULL AND created_at < datetime('now', ?)",
            (FILE_REMOVED_NOTE, f"-{int(days)} days"),
        ).rowcount


# ==================== ВЕБ-СЕССИИ ====================

SESSION_DAYS = 90


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_id: int) -> str:
    """Новая веб-сессия аккаунта. Возвращает токен для cookie (в БД хранится только его хеш)."""
    token = secrets.token_urlsafe(32)
    with get_connection() as conn:
        conn.execute("INSERT INTO web_sessions (token_hash, user_id) VALUES (?, ?)", (_token_hash(token), user_id))
    return token


def get_session_user(token: Optional[str]) -> Optional[int]:
    """Аккаунт по токену из cookie; None — токена нет, он неверный или сессия старше SESSION_DAYS без активности."""
    if not token or len(token) > 200:
        return None
    with get_connection() as conn:
        row = conn.execute(
            "SELECT user_id FROM web_sessions WHERE token_hash = ? AND last_seen > datetime('now', ?)",
            (_token_hash(token), f"-{SESSION_DAYS} days"),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE web_sessions SET last_seen = CURRENT_TIMESTAMP WHERE token_hash = ? "
            "AND last_seen < datetime('now', '-1 hour')", (_token_hash(token),),
        )
        return row["user_id"]


def delete_session(token: Optional[str]) -> None:
    """Выход: сессия удаляется, токен перестаёт работать."""
    if token:
        with get_connection() as conn:
            conn.execute("DELETE FROM web_sessions WHERE token_hash = ?", (_token_hash(token),))


# ==================== СЛИЯНИЕ АККАУНТОВ И КОДЫ ПРИВЯЗКИ VK ====================

def account_has_data(user_id: int) -> bool:
    """Есть ли у аккаунта то, что жалко потерять: анкета, программа или отчёты о тренировках."""
    with get_connection() as conn:
        for table in ("profiles", "programs", "workout_logs"):
            if conn.execute(f"SELECT 1 FROM {table} WHERE user_id = ? LIMIT 1", (user_id,)).fetchone():
                return True
    return False


def delete_sessions_for_user(user_id: int) -> int:
    """Закрывает все веб-входы аккаунта. Возвращает, сколько сессий закрыто."""
    with get_connection() as conn:
        return conn.execute("DELETE FROM web_sessions WHERE user_id = ?", (user_id,)).rowcount


def merge_accounts(keep_id: int, drop_id: int) -> str:
    """
    Оставляет аккаунт keep_id, а drop_id удаляет вместе со всеми его данными (программы, отчёты, переписка).
    Привязка VK, логин и веб-сессии удаляемого аккаунта переходят к оставляемому.
    'ok' или причина отказа: 'same' | 'no_user' | 'both_vk' | 'both_login'. Всё в одной транзакции.
    """
    if keep_id == drop_id:
        return "same"
    with get_connection(immediate=True) as conn:
        for uid in (keep_id, drop_id):
            if not conn.execute("SELECT 1 FROM users WHERE user_id = ?", (uid,)).fetchone():
                return "no_user"
        def has(table: str, uid: int) -> bool:
            sql = f"SELECT 1 FROM {table} WHERE user_id = ?" + (" AND provider = 'vk'" if table == "identities" else "")
            return bool(conn.execute(sql, (uid,)).fetchone())
        if has("identities", keep_id) and has("identities", drop_id):
            return "both_vk"
        if has("web_credentials", keep_id) and has("web_credentials", drop_id):
            return "both_login"
        for table in ("identities", "web_credentials", "web_sessions"):
            conn.execute(f"UPDATE {table} SET user_id = ? WHERE user_id = ?", (keep_id, drop_id))
        conn.execute("DELETE FROM users WHERE user_id = ?", (drop_id,))  # остальное удалится каскадом
        return "ok"


CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # без похожих символов: I, O, 0, 1
CODE_TTL_SECONDS = 600


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def create_vk_code(kind: str, user_id: Optional[int], now: Optional[float] = None) -> Dict[str, str]:
    """
    Новый одноразовый код (показывается человеку, например 'ABCD-EFGH') и секрет браузера poll_token (по нему
    сайт узнаёт результат). У аккаунта одновременно один действующий код: старые удаляются.
    """
    import time as _time
    now = _time.time() if now is None else now
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    poll_token = secrets.token_urlsafe(24)
    with get_connection(immediate=True) as conn:
        conn.execute("DELETE FROM vk_codes WHERE expires_at < ?", (now - 3600,))
        if user_id is not None:
            conn.execute("DELETE FROM vk_codes WHERE user_id = ? AND status IN ('pending', 'conflict')", (user_id,))
        conn.execute(
            "INSERT INTO vk_codes (code_hash, poll_hash, kind, user_id, expires_at) VALUES (?, ?, ?, ?, ?)",
            (_token_hash(raw), _token_hash(poll_token), kind, user_id, now + CODE_TTL_SECONDS),
        )
    return {"code": f"{raw[:4]}-{raw[4:]}", "poll_token": poll_token}


def find_pending_code(code: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    import time as _time
    now = _time.time() if now is None else now
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM vk_codes WHERE code_hash = ? AND status = 'pending' AND expires_at > ?",
            (_token_hash(normalize_code(code)), now),
        ).fetchone()
    return dict(row) if row else None


def get_vk_code_by_poll(poll_token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not poll_token or len(poll_token) > 200:
        return None
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM vk_codes WHERE poll_hash = ?", (_token_hash(poll_token),)).fetchone()
    return dict(row) if row else None


def claim_confirmed_code(code_id: int) -> bool:
    """Помечает подтверждённый код использованным. True получает только один из параллельных запросов."""
    with get_connection(immediate=True) as conn:
        return conn.execute(
            "UPDATE vk_codes SET status = 'done' WHERE id = ? AND status = 'confirmed'", (code_id,)
        ).rowcount == 1


def set_vk_code_status(code_id: int, status: str, reason: Optional[str] = None,
                       vk_account_id: Optional[int] = None) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE vk_codes SET status = ?, reason = ?, vk_account_id = COALESCE(?, vk_account_id) WHERE id = ?",
            (status, reason, vk_account_id, code_id),
        )


# ==================== ЧАСОВОЙ ПОЯС ====================

def get_user_timezone(user_id: int) -> Optional[str]:
    """IANA-имя часового пояса аккаунта или None, если не задан (тогда действует пояс бота)."""
    with get_connection() as conn:
        row = conn.execute("SELECT timezone FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return row["timezone"] if row and row["timezone"] else None


def set_user_timezone(user_id: int, tz_name: Optional[str]) -> bool:
    """Сохраняет пояс аккаунта (имя уже проверено вызывающим кодом). False — аккаунта нет."""
    with get_connection() as conn:
        return conn.execute("UPDATE users SET timezone = ? WHERE user_id = ?", (tz_name, user_id)).rowcount == 1


def get_used_timezones() -> List[str]:
    """Все явно заданные пояса пользователей (без повторов)."""
    with get_connection() as conn:
        rows = conn.execute("SELECT DISTINCT timezone FROM users WHERE timezone IS NOT NULL").fetchall()
    return [r["timezone"] for r in rows]


def get_user_ids_in_timezone(tz_name: str, default_name: str) -> set:
    """Аккаунты с этим поясом; для пояса бота сюда же входят те, у кого пояс не задан."""
    with get_connection() as conn:
        if tz_name == default_name:
            rows = conn.execute(
                "SELECT user_id FROM users WHERE timezone IS NULL OR timezone = ?", (tz_name,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT user_id FROM users WHERE timezone = ?", (tz_name,)).fetchall()
    return {r["user_id"] for r in rows}


# ==================== ЛОГИН И ПАРОЛЬ ====================

def create_credentials(user_id: int, login: str, password_hash: str) -> str:
    """
    Задаёт аккаунту логин и пароль. 'ok' | 'login_taken' (логин занят, регистр не важен) |
    'has_credentials' (у аккаунта уже есть логин) | 'no_user'.
    """
    with get_connection(immediate=True) as conn:
        if not conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone():
            return "no_user"
        if conn.execute("SELECT 1 FROM web_credentials WHERE user_id = ?", (user_id,)).fetchone():
            return "has_credentials"
        if conn.execute("SELECT 1 FROM web_credentials WHERE login = ?", (login,)).fetchone():
            return "login_taken"
        conn.execute(
            "INSERT INTO web_credentials (user_id, login, password_hash) VALUES (?, ?, ?)",
            (user_id, login, password_hash),
        )
        return "ok"


def get_credentials_by_login(login: str) -> Optional[Dict[str, Any]]:
    """{'user_id', 'login', 'password_hash'} по логину (без учёта регистра) или None."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT user_id, login, password_hash FROM web_credentials WHERE login = ?", (login,)
        ).fetchone()
    return dict(row) if row else None


def get_login(user_id: int) -> Optional[str]:
    with get_connection() as conn:
        row = conn.execute("SELECT login FROM web_credentials WHERE user_id = ?", (user_id,)).fetchone()
    return row["login"] if row else None


def set_password_hash(login: str, password_hash: str) -> bool:
    """Меняет пароль существующего логина (используется командой сброса пароля). False — такого логина нет."""
    with get_connection() as conn:
        cur = conn.execute("UPDATE web_credentials SET password_hash = ? WHERE login = ?", (password_hash, login))
        if cur.rowcount:
            # после смены пароля старые входы перестают действовать
            conn.execute(
                "DELETE FROM web_sessions WHERE user_id = (SELECT user_id FROM web_credentials WHERE login = ?)",
                (login,),
            )
        return bool(cur.rowcount)


def delete_account_if_empty(user_id: int) -> None:
    """Удаляет только что созданный пустой аккаунт (например, если регистрация не удалась)."""
    with get_connection() as conn:
        conn.execute("DELETE FROM users WHERE user_id = ? AND fsm_state = 'NEW'", (user_id,))


# ==================== ИСТОРИЯ ПЕРЕПИСКИ ====================

def add_message(
    user_id: int, direction: str, text: str, keyboard: Optional[Dict[str, Any]] = None,
    file_name: Optional[str] = None, file_data: Optional[bytes] = None,
) -> int:
    """Сохраняет сообщение в историю и возвращает его id. direction: 'in' или 'out'."""
    if direction not in ("in", "out"):
        raise ValueError(f"Неизвестное направление сообщения: {direction}")
    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO messages (user_id, direction, text, keyboard, file_name, file_data) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, direction, text, json.dumps(keyboard, ensure_ascii=False) if keyboard else None,
             file_name, file_data),
        )
        return cur.lastrowid


def get_messages(user_id: int, after_id: int = 0, limit: int = 100) -> List[Dict[str, Any]]:
    """
    Сообщения аккаунта по возрастанию id. С after_id — только новые после него (для опроса веб-клиентом);
    без него — последние limit сообщений (для первой загрузки). Содержимое файла не отдаётся: только has_file.
    """
    limit = max(1, min(int(limit), 500))
    cols = "id, direction, text, keyboard, file_name, file_data IS NOT NULL AS has_file, created_at"
    with get_connection() as conn:
        if after_id:
            rows = conn.execute(
                f"SELECT {cols} FROM messages WHERE user_id = ? AND id > ? ORDER BY id LIMIT ?",
                (user_id, after_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT * FROM (SELECT {cols} FROM messages WHERE user_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id",
                (user_id, limit),
            ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["keyboard"] = _loads(item["keyboard"], None)
        item["has_file"] = bool(item["has_file"])
        result.append(item)
    return result


def get_message_file(user_id: int, message_id: int) -> Optional[Dict[str, Any]]:
    """Файл из сообщения ({'name', 'data'}); только для владельца сообщения. None — файла нет или он чужой."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT file_name, file_data FROM messages WHERE id = ? AND user_id = ? AND file_data IS NOT NULL",
            (message_id, user_id),
        ).fetchone()
    return {"name": row["file_name"], "data": bytes(row["file_data"])} if row else None


def update_fsm_state(user_id: int, new_state: str, draft_update: Optional[Dict[str, Any]] = None) -> bool:
    """
    Обновляет состояние FSM и опционально мержит новые поля в черновик ответов.
    Возвращает False, если пользователя не существует (раньше это молча игнорировалось).
    """
    with get_connection(immediate=True) as conn:
        row = conn.execute("SELECT fsm_draft FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            return False

        draft = _loads(row["fsm_draft"], {})
        if draft_update:
            draft.update(draft_update)

        conn.execute(
            "UPDATE users SET fsm_state = ?, fsm_draft = ? WHERE user_id = ?",
            (new_state, json.dumps(draft, ensure_ascii=False), user_id),
        )
        return True


def set_fsm(user_id: int, state: str, draft: Optional[Dict[str, Any]] = None) -> bool:
    """Ставит состояние и ЗАМЕНЯЕТ черновик целиком (update_fsm_state, наоборот, дописывает поверх старого)."""
    with get_connection() as conn:
        cursor = conn.execute(
            "UPDATE users SET fsm_state = ?, fsm_draft = ? WHERE user_id = ?",
            (state, json.dumps(draft or {}, ensure_ascii=False), user_id),
        )
        return cursor.rowcount > 0


def offer_refresh_state(user_id: int, draft: Dict[str, Any]) -> bool:
    """Переводит ACTIVE-пользователя в ожидание ответа на предложение обновить программу; иначе (идёт анкета и т. п.) False."""
    with get_connection(immediate=True) as conn:
        cursor = conn.execute(
            "UPDATE users SET fsm_state = 'CONFIRM_REFRESH', fsm_draft = ? WHERE user_id = ? AND fsm_state = 'ACTIVE'",
            (json.dumps(draft, ensure_ascii=False), user_id),
        )
        return cursor.rowcount > 0


def reset_fsm(user_id: int) -> None:
    """Полный сброс анкеты: состояние NEW и пустой черновик (профиль и программа не удаляются)."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE users SET fsm_state = 'NEW', fsm_draft = '{}' WHERE user_id = ?", (user_id,)
        )


def _clean_locations_by_day(raw: Any) -> Dict[str, str]:
    """{день недели: место} без мусора; ключи — строки (так их хранит JSON)."""
    result: Dict[str, str] = {}
    for day, location in (raw or {}).items():
        try:
            d = int(day)
        except (TypeError, ValueError):
            continue
        if 0 <= d <= 6 and location in _LOCATIONS:
            result[str(d)] = location
    return result


def finish_onboarding(user_id: int, profile_data: Dict[str, Any], equipment_tags: Iterable[str]):
    """Завершает онбординг, сохраняя профиль, инвентарь и переключая пользователя в активный режим."""
    injuries_json = json.dumps(profile_data.get("injuries") or [], ensure_ascii=False)
    base_lifts_json = json.dumps(profile_data.get("base_lifts") or {}, ensure_ascii=False)
    training_days_json = json.dumps(profile_data.get("training_days") or [], ensure_ascii=False)
    session_minutes_by_day_json = json.dumps(
        {str(k): v for k, v in (profile_data.get("session_minutes_by_day") or {}).items()}, ensure_ascii=False
    )
    session_ranges_json = json.dumps(
        {str(k): [int(v[0]), int(v[1])] for k, v in (profile_data.get("session_ranges_by_day") or {}).items()},
        ensure_ascii=False,
    )
    weights_range_json = json.dumps(profile_data.get("weights_range") or {}, ensure_ascii=False)
    muscle_focus_json = json.dumps(profile_data.get("muscle_focus") or [], ensure_ascii=False)
    muscle_skip_json = json.dumps(profile_data.get("muscle_skip") or [], ensure_ascii=False)
    tags = sorted({t.strip() for t in equipment_tags if t and t.strip()})  # без дублей и пустых

    with get_connection() as conn:
        # 0. Пользователь должен существовать, иначе INSERT в profiles упадёт на FOREIGN KEY
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id, fsm_state, fsm_draft, is_active) "
            "VALUES (?, 'NEW', '{}', 0)",
            (user_id,),
        )

        # 1. Сохраняем профиль (UPSERT вместо INSERT OR REPLACE:
        #    REPLACE удаляет и создаёт строку заново, а здесь нужно именно обновление)
        conn.execute("""
            INSERT INTO profiles
            (user_id, goal, height, weight, age, sex, training_exp, injuries, allow_axial,
             other_sports, supplements, location_type, days_per_week, session_minutes,
             training_days, session_minutes_by_day, split_preference, base_lifts, base_lifts_text,
             weights_range, weights_range_text, muscle_focus, muscle_skip, muscle_prefs_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                goal = excluded.goal,
                height = excluded.height,
                weight = excluded.weight,
                age = excluded.age,
                sex = excluded.sex,
                training_exp = excluded.training_exp,
                injuries = excluded.injuries,
                allow_axial = excluded.allow_axial,
                other_sports = excluded.other_sports,
                supplements = excluded.supplements,
                location_type = excluded.location_type,
                days_per_week = excluded.days_per_week,
                session_minutes = excluded.session_minutes,
                training_days = excluded.training_days,
                session_minutes_by_day = excluded.session_minutes_by_day,
                split_preference = excluded.split_preference,
                base_lifts = excluded.base_lifts,
                base_lifts_text = excluded.base_lifts_text,
                weights_range = excluded.weights_range,
                weights_range_text = excluded.weights_range_text,
                muscle_focus = excluded.muscle_focus,
                muscle_skip = excluded.muscle_skip,
                muscle_prefs_text = excluded.muscle_prefs_text,
                updated_at = CURRENT_TIMESTAMP
        """, (
            user_id,
            profile_data.get("goal"),
            profile_data.get("height"),
            profile_data.get("weight"),
            profile_data.get("age"),
            profile_data.get("sex"),
            profile_data.get("training_exp"),
            injuries_json,
            1 if profile_data.get("allow_axial", True) else 0,
            profile_data.get("other_sports") or "Нет",
            profile_data.get("supplements") or "Нет",
            profile_data.get("location_type") or "gym",
            profile_data.get("days_per_week"),
            profile_data.get("session_minutes"),
            training_days_json,
            session_minutes_by_day_json,
            profile_data.get("split_preference"),
            base_lifts_json,
            profile_data.get("raw_base_lifts"),
            weights_range_json,
            profile_data.get("raw_weights_range"),
            muscle_focus_json,
            muscle_skip_json,
            profile_data.get("raw_muscle_prefs"),
        ))

        # Анкета пройдена заново: «другие нагрузки» теперь описаны текстом, прежний структурный список спорта неактуален
        conn.execute("UPDATE profiles SET sports_load = '[]' WHERE user_id = ?", (user_id,))

        conn.execute("UPDATE profiles SET session_ranges_by_day = ? WHERE user_id = ?", (session_ranges_json, user_id))

        # Места по дням недели (смешанные программы); у анкеты с одним местом это просто «все дни — одно место»
        conn.execute(
            "UPDATE profiles SET locations_by_day = ? WHERE user_id = ?",
            (json.dumps(_clean_locations_by_day(profile_data.get("locations_by_day")), ensure_ascii=False), user_id),
        )

        # 2. Сохраняем оборудование
        conn.execute("DELETE FROM user_equipment WHERE user_id = ?", (user_id,))
        conn.executemany(
            "INSERT INTO user_equipment (user_id, equipment_tag) VALUES (?, ?)",
            [(user_id, tag) for tag in tags],
        )

        # 2b. Инвентарь по местам: {'gym': [...], 'street': [...]}; без него (старые данные) берётся общий список
        conn.execute("DELETE FROM location_equipment WHERE user_id = ?", (user_id,))
        for location, loc_tags in (profile_data.get("location_equipment") or {}).items():
            if location not in _LOCATIONS:
                continue
            clean = sorted({t.strip() for t in loc_tags if t and t.strip()})
            conn.executemany(
                "INSERT INTO location_equipment (user_id, location, equipment_tag) VALUES (?, ?, ?)",
                [(user_id, location, tag) for tag in clean],
            )

        # 3. Переводим юзера в статус ACTIVE
        conn.execute(
            "UPDATE users SET fsm_state = 'ACTIVE', fsm_draft = '{}', is_active = 1 WHERE user_id = ?",
            (user_id,),
        )


# ==================== ОПЕРАЦИИ С ПРОФИЛЕМ И ИНВЕНТАРЕМ ====================

def get_user_profile(user_id: int) -> Optional[Dict[str, Any]]:
    """Возвращает полный профиль пользователя вместе с ограничениями."""
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return None
        res = dict(row)
        res["injuries"] = _loads(res["injuries"], [])
        res["allow_axial"] = bool(res["allow_axial"])
        res["base_lifts"] = _loads(res.get("base_lifts"), {})
        res["raw_base_lifts"] = res.get("base_lifts_text")
        res["training_days"] = sorted({int(d) for d in _loads(res.get("training_days"), [])})
        minutes_by_day = _loads(res.get("session_minutes_by_day"), {})
        res["session_minutes_by_day"] = {int(k): int(v) for k, v in minutes_by_day.items()}
        res["session_ranges_by_day"] = {
            int(k): (int(v[0]), int(v[1])) for k, v in _loads(res.get("session_ranges_by_day"), {}).items()
        }
        res["locations_by_day"] = {int(k): v for k, v in _clean_locations_by_day(_loads(res.get("locations_by_day"), {})).items()}
        res["weights_range"] = _loads(res.get("weights_range"), {})
        res["raw_weights_range"] = res.get("weights_range_text")
        res["reminders_enabled"] = bool(res.get("reminders_enabled", 1))
        res["muscle_focus"] = _loads(res.get("muscle_focus"), [])
        res["muscle_skip"] = _loads(res.get("muscle_skip"), [])
        res["raw_muscle_prefs"] = res.get("muscle_prefs_text")
        sports = _loads(res.get("sports_load"), [])
        res["sports_load"] = [x for x in sports if isinstance(x, dict) and x.get("name")]
        return res


def get_user_equipment(user_id: int) -> List[str]:
    """Возвращает список тегов инвентаря пользователя."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT equipment_tag FROM user_equipment WHERE user_id = ? ORDER BY equipment_tag",
            (user_id,),
        ).fetchall()
        return [r["equipment_tag"] for r in rows]


def get_location_equipment(user_id: int) -> Dict[str, List[str]]:
    """
    Инвентарь по местам {'gym': [...], 'home': [...]}. Пусто, если анкета заполнена до смешанных программ
    (тогда у всех мест общий инвентарь из get_user_equipment).
    """
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT location, equipment_tag FROM location_equipment WHERE user_id = ? ORDER BY location, equipment_tag",
            (user_id,),
        ).fetchall()
    result: Dict[str, List[str]] = {}
    for r in rows:
        result.setdefault(r["location"], []).append(r["equipment_tag"])
    return result


def set_reminders_enabled(user_id: int, enabled: bool) -> None:
    """Включает/выключает напоминания о тренировках для пользователя."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE profiles SET reminders_enabled = ? WHERE user_id = ?",
            (1 if enabled else 0, user_id),
        )


_PROFILE_JSON_FIELDS = {"injuries", "base_lifts", "sports_load"}
_PROFILE_FIELDS = {
    "goal", "weight", "injuries", "allow_axial", "split_preference", "base_lifts",
    "sports_load", "other_sports", "refresh_next_offer",
}


def update_profile_fields(user_id: int, fields: Dict[str, Any]) -> None:
    """Точечно меняет поля профиля (только из белого списка); JSON-поля сериализуются сами."""
    unknown = set(fields) - _PROFILE_FIELDS
    if unknown:
        raise ValueError(f"Недопустимые поля профиля: {sorted(unknown)}")
    if not fields:
        return
    values = []
    for key, value in fields.items():
        if key in _PROFILE_JSON_FIELDS:
            value = json.dumps(value, ensure_ascii=False)
        elif key == "allow_axial":
            value = 1 if value else 0
        values.append(value)
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE profiles SET {assignments}, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (*values, user_id),
        )


def save_schedule(
    user_id: int,
    days: List[int],
    minutes_by_day: Dict[int, int],
    locations_by_day: Optional[Dict[int, str]] = None,
    ranges_by_day: Optional[Dict[int, Any]] = None,
) -> None:
    """
    Меняет расписание тренировок в уже существующем профиле (дни недели 0=Пн..6=Вс + минуты по дням).
    ranges_by_day — длительность диапазоном {день: (от, до)}. Если не передано, прежний диапазон дня сохраняется, пока
    не изменилось число минут этого дня; пустой словарь снимает все диапазоны.
    locations_by_day — место каждого дня. Если не передано, дни, которые уже были в расписании, сохраняют своё место,
    а новые получают самое частое место атлета.
    """
    days = sorted({int(d) for d in days})
    minutes = {str(d): int(minutes_by_day[d]) for d in days}
    avg = round(sum(minutes.values()) / len(minutes)) if minutes else None
    with get_connection() as conn:
        row = conn.execute(
            "SELECT location_type, locations_by_day, session_minutes_by_day, session_ranges_by_day "
            "FROM profiles WHERE user_id = ?", (user_id,)
        ).fetchone()
        if ranges_by_day is None:
            old_minutes = _loads(row["session_minutes_by_day"], {}) if row else {}
            old_ranges = _loads(row["session_ranges_by_day"], {}) if row else {}
            ranges = {d: r for d, r in old_ranges.items() if int(d) in days and old_minutes.get(d) == minutes.get(d)}
        else:
            ranges = {str(d): [int(r[0]), int(r[1])] for d, r in ranges_by_day.items() if int(d) in days}
        old_by_day = _clean_locations_by_day(_loads(row["locations_by_day"], {})) if row else {}
        if locations_by_day is not None:
            chosen = _clean_locations_by_day(locations_by_day)
        else:
            fallback = row["location_type"] if row and row["location_type"] in _LOCATIONS else None
            if not fallback and old_by_day:
                fallback = max(sorted(set(old_by_day.values())), key=list(old_by_day.values()).count)
            fallback = fallback or "gym"
            chosen = {str(d): old_by_day.get(str(d), fallback) for d in days}
        chosen = {d: loc for d, loc in chosen.items() if int(d) in days}
        used = sorted(set(chosen.values()), key=_LOCATIONS.index)
        location_type = "mixed" if len(used) > 1 else (used[0] if used else (row["location_type"] if row else None))
        conn.execute(
            "UPDATE profiles SET training_days = ?, session_minutes_by_day = ?, days_per_week = ?, "
            "session_minutes = ?, locations_by_day = ?, location_type = COALESCE(?, location_type), "
            "session_ranges_by_day = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (json.dumps(days), json.dumps(minutes), len(days), avg, json.dumps(chosen), location_type,
             json.dumps(ranges), user_id),
        )


# ==================== ИСКЛЮЧЁННЫЕ УПРАЖНЕНИЯ ====================

def exercise_key(exercise_id: Optional[str], name: Optional[str]) -> str:
    """Стабильный ключ упражнения: id из библиотеки, а для своих упражнений — нормализованное название."""
    if exercise_id:
        return str(exercise_id)
    return " ".join(str(name or "").lower().replace("ё", "е").split())


def add_exclusions(user_id: int, items: Iterable[Dict[str, Any]]) -> int:
    """
    Запоминает упражнения, которые нельзя ставить в программу. Элемент: {exercise_id, exercise_name, reason, expires_on}.
    Повторное исключение того же упражнения обновляет причину и срок. Возвращает число обработанных записей.
    """
    count = 0
    with get_connection(immediate=True) as conn:
        for item in items:
            name = str(item.get("exercise_name") or "").strip()
            key = exercise_key(item.get("exercise_id"), name)
            if not key or not name:
                continue
            conn.execute(
                """
                INSERT INTO exclusions (user_id, exercise_key, exercise_id, exercise_name, reason, expires_on)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, exercise_key) DO UPDATE SET
                    reason = excluded.reason, expires_on = excluded.expires_on, exercise_name = excluded.exercise_name
                """,
                (user_id, key, item.get("exercise_id"), name[:120], (item.get("reason") or "")[:200] or None,
                 item.get("expires_on")),
            )
            count += 1
    return count


def get_exclusions(user_id: int, today: Optional[str] = None) -> List[Dict[str, Any]]:
    """Действующие исключения (срок которых не истёк) в порядке добавления."""
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM exclusions WHERE user_id = ? ORDER BY id", (user_id,)).fetchall()
    result = [dict(r) for r in rows]
    if today:
        result = [r for r in result if not r["expires_on"] or r["expires_on"] >= today]
    return result


def remove_exclusion(user_id: int, exclusion_id: int) -> bool:
    with get_connection() as conn:
        return conn.execute(
            "DELETE FROM exclusions WHERE id = ? AND user_id = ?", (exclusion_id, user_id)
        ).rowcount > 0


# ==================== НАПОМИНАНИЯ О ТРЕНИРОВКАХ ====================

def get_users_for_reminder(weekday: int) -> List[int]:
    """
    user_id активных атлетов с включёнными напоминаниями, у которых в этот день недели
    (0=Пн ... 6=Вс) по расписанию стоит тренировка. Фильтрация по JSON-списку — в Python,
    чтобы не зависеть от сборки SQLite с поддержкой JSON1.
    """
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT u.user_id AS user_id, p.training_days AS training_days
            FROM users u
            JOIN profiles p ON p.user_id = u.user_id
            WHERE u.fsm_state = 'ACTIVE' AND u.is_active = 1
              AND COALESCE(p.reminders_enabled, 1) = 1
        """).fetchall()
    result = []
    for r in rows:
        days = {int(d) for d in _loads(r["training_days"], [])}
        if weekday in days:
            result.append(r["user_id"])
    return result


def claim_reminder(user_id: int, local_date: str, kind: str) -> bool:
    """
    Атомарно фиксирует факт отправки напоминания. True — ещё не отправляли (можно слать и слать сейчас),
    False — уже отправлено (дубль, например из-за перезапуска бота или повторной проверки).
    """
    with get_connection(immediate=True) as conn:
        try:
            conn.execute(
                "INSERT INTO reminder_log (user_id, local_date, kind) VALUES (?, ?, ?)",
                (user_id, local_date, kind),
            )
            return True
        except sqlite3.IntegrityError:
            return False


# ==================== ОПЕРАЦИИ С ПРОГРАММОЙ ТРЕНИРОВОК ====================

def _program_rows(days_data: List[Dict[str, Any]]) -> list:
    """Проверяет дни программы и превращает их в строки для program_exercises (ValueError до записи в БД)."""
    if not days_data:
        raise ValueError("days_data не может быть пустым")
    rows = []
    for d_idx, day in enumerate(days_data, start=1):
        day_name = day.get("day_name")
        exercises = day.get("exercises") or []
        if not day_name:
            raise ValueError(f"День #{d_idx}: отсутствует day_name")
        if not exercises:
            raise ValueError(f"День {day_name!r}: нет упражнений")
        day_order = day.get("day_order", d_idx)

        for e_idx, ex in enumerate(exercises, start=1):
            for key in ("exercise_name", "sets", "reps", "target_weight"):
                if ex.get(key) in (None, ""):
                    raise ValueError(f"День {day_name!r}, упражнение #{e_idx}: отсутствует поле {key!r}")
            rows.append((
                day_name,
                int(day_order),
                int(ex.get("exercise_order", e_idx)),
                ex.get("exercise_id"),
                ex["exercise_name"],
                int(ex["sets"]),
                str(ex["reps"]),
                float(ex["target_weight"]),
                ex.get("rir", 2),
                ex.get("rest_seconds", 90),
                ex.get("notes", ""),
                day.get("location") if day.get("location") in _LOCATIONS else None,
                ex.get("alt_exercise_id") or None,
                float(ex["alt_target_weight"]) if ex.get("alt_target_weight") else None,
            ))
    return rows


_INSERT_EXERCISES_SQL = """
    INSERT INTO program_exercises
    (program_id, day_name, day_order, exercise_order, exercise_id, exercise_name,
     sets, reps, target_weight, rir, rest_seconds, notes, location, alt_exercise_id, alt_target_weight)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def swap_program_variants(program_id: int, week_index: int, swaps: List[Dict[str, Any]]) -> None:
    """
    Меняет в упражнениях программы основной и второй вариант местами (смена недели) и запоминает номер недели.
    swaps — [{"id": id строки program_exercises, "exercise_id", "exercise_name", "target_weight",
              "alt_exercise_id", "alt_target_weight"}] — уже посчитанные значения (логика выбора — в core.variants).
    """
    with get_connection(immediate=True) as conn:
        for s in swaps:
            conn.execute(
                "UPDATE program_exercises SET exercise_id = ?, exercise_name = ?, target_weight = ?, "
                "alt_exercise_id = ?, alt_target_weight = ? WHERE id = ? AND program_id = ?",
                (s["exercise_id"], s["exercise_name"], float(s["target_weight"]),
                 s["alt_exercise_id"], float(s["alt_target_weight"]) if s.get("alt_target_weight") else None,
                 int(s["id"]), program_id),
            )
        conn.execute("UPDATE programs SET variant_week = ?, variant_cal = 1 WHERE id = ?", (int(week_index), program_id))


def save_program(
    user_id: int,
    title: str,
    source_type: str,
    days_data: List[Dict[str, Any]],
    overview: Optional[str] = None,
    parent_program_id: Optional[int] = None,
    change_reason: Optional[str] = None,
) -> int:
    """
    Сохраняет программу тренировок и делает её единственной активной.
    parent_program_id / change_reason — если это новая версия прежней программы (пересборка): по ним работает откат.
    days_data — список дней, каждый день содержит:
    {
       "day_name": "День 1 (Грудь/Спина)",
       "day_order": 1,                      # необязательно: по умолчанию порядковый номер в списке
       "exercises": [
           {
               "exercise_order": 1,         # необязательно: по умолчанию порядковый номер в списке
               "exercise_id": "bench_press_barbell",
               "exercise_name": "Жим штанги лёжа",
               "sets": 3,
               "reps": "8-10",
               "target_weight": 80.0,
               "rir": 2,
               "rest_seconds": 120,
               "notes": ""
           }, ...
       ]
    }
    overview — обзор программы (почему она такая), необязателен.
    Бросает ValueError при некорректных входных данных (до записи в БД).
    """
    if source_type not in VALID_SOURCE_TYPES:
        raise ValueError(f"source_type должен быть одним из {sorted(VALID_SOURCE_TYPES)}, получено: {source_type!r}")
    if not title or not title.strip():
        raise ValueError("title не может быть пустым")

    # Валидируем и нормализуем заранее, чтобы не оставлять в БД «пустую» программу
    rows = _program_rows(days_data)

    with get_connection(immediate=True) as conn:
        # Деактивируем предыдущие программы (частичный уникальный индекс гарантирует единственность активной)
        conn.execute("UPDATE programs SET is_active = 0 WHERE user_id = ? AND is_active = 1", (user_id,))

        cursor = conn.execute(
            "INSERT INTO programs (user_id, title, source_type, is_active, overview, parent_program_id, change_reason) "
            "VALUES (?, ?, ?, 1, ?, ?, ?)",
            (user_id, title.strip(), source_type, overview, parent_program_id, change_reason),
        )
        program_id = cursor.lastrowid

        conn.executemany(_INSERT_EXERCISES_SQL, [(program_id, *r) for r in rows])

        return program_id


def update_program_content(
    program_id: int,
    title: str,
    days_data: List[Dict[str, Any]],
    overview: Optional[str] = None,
) -> None:
    """
    Заменяет упражнения АКТИВНОЙ программы на месте (правка по пожеланию атлета): сама программа, её история
    отчётов и цикл дней сохраняются. Названия дней лучше оставлять прежними — по ним определяется следующий день.
    """
    if not title or not title.strip():
        raise ValueError("title не может быть пустым")
    rows = _program_rows(days_data)
    with get_connection(immediate=True) as conn:
        exists = conn.execute("SELECT 1 FROM programs WHERE id = ?", (program_id,)).fetchone()
        if not exists:
            raise ValueError("Программа не найдена")
        conn.execute("DELETE FROM program_exercises WHERE program_id = ?", (program_id,))
        conn.executemany(_INSERT_EXERCISES_SQL, [(program_id, *r) for r in rows])
        conn.execute(
            "UPDATE programs SET title = ?, overview = COALESCE(?, overview) WHERE id = ?",
            (title.strip(), overview, program_id),
        )


def get_active_program(user_id: int) -> Optional[Dict[str, Any]]:
    """Возвращает активную программу пользователя, сгруппированную по дням."""
    with get_connection() as conn:
        prog = conn.execute(
            "SELECT * FROM programs WHERE user_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if not prog:
            return None

        prog_data = dict(prog)
        rows = conn.execute(
            "SELECT * FROM program_exercises WHERE program_id = ? ORDER BY day_order, exercise_order, id",
            (prog["id"],),
        ).fetchall()

        # Ключ — (day_order, day_name): два разных дня с одинаковым названием не склеиваются
        days: Dict[Any, Dict[str, Any]] = {}
        for r in rows:
            key = (r["day_order"], r["day_name"])
            if key not in days:
                days[key] = {
                    "day_name": r["day_name"],
                    "day_order": r["day_order"],
                    "location": r["location"],
                    "exercises": [],
                }
            days[key]["exercises"].append(dict(r))

        prog_data["days"] = sorted(days.values(), key=lambda x: x["day_order"])
        return prog_data


def get_program(program_id: int) -> Optional[Dict[str, Any]]:
    """Программа по id (в том числе неактивная), сгруппированная по дням."""
    with get_connection() as conn:
        prog = conn.execute("SELECT * FROM programs WHERE id = ?", (program_id,)).fetchone()
        if not prog:
            return None
        rows = conn.execute(
            "SELECT * FROM program_exercises WHERE program_id = ? ORDER BY day_order, exercise_order, id",
            (program_id,),
        ).fetchall()
    data = dict(prog)
    days: Dict[Any, Dict[str, Any]] = {}
    for r in rows:
        key = (r["day_order"], r["day_name"])
        days.setdefault(key, {"day_name": r["day_name"], "day_order": r["day_order"], "location": r["location"], "exercises": []})
        days[key]["exercises"].append(dict(r))
    data["days"] = sorted(days.values(), key=lambda x: x["day_order"])
    return data


def rollback_program(user_id: int, parent_weights: Optional[Dict[int, float]] = None) -> Optional[int]:
    """
    Возвращает предыдущую версию программы: текущая становится неактивной, её «родитель» — активной.
    parent_weights {id строки program_exercises родителя: вес} — рабочие веса, накопленные с момента пересборки.
    Возвращает id возвращённой программы или None, если откатывать нечего.
    """
    with get_connection(immediate=True) as conn:
        cur = conn.execute(
            "SELECT id, parent_program_id FROM programs WHERE user_id = ? AND is_active = 1", (user_id,)
        ).fetchone()
        if not cur or not cur["parent_program_id"]:
            return None
        parent = conn.execute(
            "SELECT id FROM programs WHERE id = ? AND user_id = ?", (cur["parent_program_id"], user_id)
        ).fetchone()
        if not parent:
            return None
        conn.execute("UPDATE programs SET is_active = 0 WHERE id = ?", (cur["id"],))
        conn.execute("UPDATE programs SET is_active = 1 WHERE id = ?", (parent["id"],))
        for row_id, weight in (parent_weights or {}).items():
            conn.execute(
                "UPDATE program_exercises SET target_weight = ? WHERE id = ? AND program_id = ?",
                (float(weight), int(row_id), parent["id"]),
            )
        return parent["id"]


def clear_training_history(user_id: int, keep_program_id: int) -> None:
    """
    Начинает историю тренировок с нуля после новой анкеты (/reset): удаляет отчёты, пропуски, историю весов, дату последнего отчёта
    и прежние программы (они — часть старой истории), оставляя только новую keep_program_id. Профиль, инвентарь и список исключённых
    упражнений не трогаем: это настройки атлета, а не история.
    """
    with get_connection(immediate=True) as conn:
        conn.execute("DELETE FROM workout_logs WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM skipped_workouts WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM weight_history WHERE user_id = ?", (user_id,))
        conn.execute("UPDATE users SET last_submission_date = NULL WHERE user_id = ?", (user_id,))
        conn.execute("UPDATE programs SET parent_program_id = NULL, change_reason = NULL WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM programs WHERE user_id = ? AND id != ?", (user_id, keep_program_id))


def first_program_date(user_id: int) -> Optional[str]:
    """Дата (YYYY-MM-DD, UTC) самой первой программы пользователя: раньше неё тренировок по программе быть не могло."""
    with get_connection() as conn:
        row = conn.execute("SELECT MIN(created_at) AS first FROM programs WHERE user_id = ?", (user_id,)).fetchone()
    return str(row["first"])[:10] if row and row["first"] else None


def count_logs(user_id: int, program_id: Optional[int] = None) -> int:
    query, params = "SELECT COUNT(*) AS n FROM workout_logs WHERE user_id = ?", [user_id]
    if program_id is not None:
        query += " AND program_id = ?"
        params.append(program_id)
    with get_connection() as conn:
        return conn.execute(query, params).fetchone()["n"]


# ==================== ОТЧЁТЫ О ТРЕНИРОВКАХ ====================

def has_submitted_on(user_id: int, date_str: str) -> bool:
    """Был ли уже принят отчёт за указанную дату (YYYY-MM-DD)."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT last_submission_date FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row and row["last_submission_date"] == date_str:
            return True
        return conn.execute(
            "SELECT 1 FROM workout_logs WHERE user_id = ? AND workout_date = ? LIMIT 1", (user_id, date_str)
        ).fetchone() is not None


def get_cycle_log(user_id: int, prog: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Последний отчёт ИЛИ пропуск, от которого считается следующий день цикла: по этой программе, а у новой версии
    программы без отчётов — по её предшественнице (цикл тренировок не должен сбрасываться на «День 1» при каждой
    пересборке). Пропуск возвращается в том же виде, что и отчёт (day_name, workout_date), с пометкой skipped=True;
    он важнее отчёта, только если тренировка по расписанию была позже последнего отчёта.
    """
    log_row = get_last_log(user_id, program_id=prog["id"])
    chain, parent_id, hops = [prog["id"]], prog.get("parent_program_id"), 0
    while parent_id and hops < 5:
        chain.append(parent_id)
        if log_row is None:
            log_row = get_last_log(user_id, program_id=parent_id)
        with get_connection() as conn:
            parent = conn.execute("SELECT parent_program_id FROM programs WHERE id = ?", (parent_id,)).fetchone()
        parent_id, hops = (parent["parent_program_id"] if parent else None), hops + 1
    skip = get_last_skip(user_id, chain)
    if skip and (log_row is None or skip["slot_date"] > str(log_row["workout_date"])):
        return {"day_name": skip["day_name"], "workout_date": skip["slot_date"], "program_id": skip["program_id"],
                "skipped": True}
    return log_row


# ==================== ПРОПУЩЕННЫЕ ТРЕНИРОВКИ ====================

def add_skip(user_id: int, program_id: Optional[int], slot_date: str, day_name: str, recorded_on: str) -> bool:
    """Записывает пропуск тренировки по расписанию (slot_date). False — этот слот уже записан или по нему есть отчёт."""
    with get_connection(immediate=True) as conn:
        if conn.execute(
            "SELECT 1 FROM workout_logs WHERE user_id = ? AND workout_date = ? LIMIT 1", (user_id, slot_date)
        ).fetchone():
            return False
        cur = conn.execute(
            "INSERT OR IGNORE INTO skipped_workouts (user_id, program_id, slot_date, day_name, recorded_on) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, program_id, slot_date, day_name, recorded_on),
        )
        return cur.rowcount > 0


def has_skipped_on(user_id: int, date_str: str) -> bool:
    with get_connection() as conn:
        return conn.execute(
            "SELECT 1 FROM skipped_workouts WHERE user_id = ? AND slot_date = ? LIMIT 1", (user_id, date_str)
        ).fetchone() is not None


def has_skip_recorded_on(user_id: int, date_str: str) -> bool:
    """Узнавал ли бот о пропуске в этот день (дата записи, а не дата тренировки)."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT 1 FROM skipped_workouts WHERE user_id = ? AND recorded_on = ? LIMIT 1", (user_id, date_str)
        ).fetchone() is not None


def get_last_skip(user_id: int, program_ids: List[int]) -> Optional[Dict[str, Any]]:
    """Самый поздний пропуск (по дате тренировки) среди программ из program_ids."""
    if not program_ids:
        return None
    marks = ",".join("?" for _ in program_ids)
    with get_connection() as conn:
        row = conn.execute(
            f"SELECT * FROM skipped_workouts WHERE user_id = ? AND program_id IN ({marks}) "
            "ORDER BY slot_date DESC, id DESC LIMIT 1", [user_id, *program_ids],
        ).fetchone()
    return dict(row) if row else None


def get_reminder_users() -> List[int]:
    """Активные атлеты с включёнными напоминаниями (любой день недели)."""
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT u.user_id AS user_id FROM users u JOIN profiles p ON p.user_id = u.user_id
            WHERE u.fsm_state = 'ACTIVE' AND u.is_active = 1 AND COALESCE(p.reminders_enabled, 1) = 1
        """).fetchall()
    return [r["user_id"] for r in rows]


def _log_row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    res = dict(row)
    raw = _loads(res.get("weights_before"), {})
    res["weights_before"] = {int(k): float(v) for k, v in raw.items()}
    return res


def get_recent_logs(user_id: int, limit: int = 3, program_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Последние отчёты пользователя (новые — первыми), опционально только по одной программе."""
    query = "SELECT * FROM workout_logs WHERE user_id = ?"
    params: list = [user_id]
    if program_id is not None:
        query += " AND program_id = ?"
        params.append(program_id)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with get_connection() as conn:
        return [_log_row_to_dict(r) for r in conn.execute(query, params).fetchall()]


def get_last_log(user_id: int, program_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    logs = get_recent_logs(user_id, limit=1, program_id=program_id)
    return logs[0] if logs else None


def apply_report(
    user_id: int,
    program_id: int,
    date_str: str,
    day_name: str,
    report: str,
    reply: str,
    updates: Dict[int, float],
    weights_before: Dict[int, float],
    replace_log_id: Optional[int] = None,
    day_weights: Optional[Dict[int, float]] = None,
    missed_ids: Optional[Iterable[int]] = None,
) -> bool:
    """
    Атомарно (одной транзакцией) принимает отчёт (missed_ids — id строк упражнений, где норма не выполнена):
      • проверяет защиту от дублей за дату (для новой записи);
      • при исправлении сначала откатывает веса к состоянию до исходного отчёта;
      • применяет новые веса (updates: {id строки program_exercises: вес});
      • пишет или перезаписывает запись в workout_logs.
    weights_before — снимок весов всей программы ДО отчёта (нужен для будущего исправления).
    day_weights — {id строки program_exercises: вес} упражнений ЭТОГО дня после отчёта: пишутся в историю весов.
    Возвращает False, если отчёт за эту дату уже принят (или исправляемой записи нет).
    """
    for w in list(updates.values()) + list(weights_before.values()):
        if w is None or w < 0:
            raise ValueError("вес должен быть неотрицательным числом")

    snapshot = json.dumps({str(k): float(v) for k, v in weights_before.items()})

    with get_connection(immediate=True) as conn:
        if replace_log_id is None:
            user_row = conn.execute("SELECT last_submission_date FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if user_row is None or user_row["last_submission_date"] == date_str:
                return False
            if conn.execute(
                "SELECT 1 FROM workout_logs WHERE user_id = ? AND workout_date = ? LIMIT 1", (user_id, date_str)
            ).fetchone():
                return False  # за эту дату (в том числе «задним числом») отчёт уже есть
            conn.execute("DELETE FROM skipped_workouts WHERE user_id = ? AND slot_date = ?", (user_id, date_str))
            # отчёт за прошедшую тренировку не должен «откатывать» дату последнего отчёта назад
            conn.execute(
                "UPDATE users SET last_submission_date = ? WHERE user_id = ? "
                "AND (last_submission_date IS NULL OR last_submission_date < ?)",
                (date_str, user_id, date_str),
            )
        else:
            old = conn.execute(
                "SELECT weights_before FROM workout_logs WHERE id = ? AND user_id = ?",
                (replace_log_id, user_id),
            ).fetchone()
            if old is None:
                return False
            for ex_id, w in _loads(old["weights_before"], {}).items():
                conn.execute(
                    "UPDATE program_exercises SET target_weight = ? WHERE id = ? AND program_id = ?",
                    (float(w), int(ex_id), program_id),
                )

        for ex_id, w in updates.items():
            conn.execute(
                "UPDATE program_exercises SET target_weight = ? WHERE id = ? AND program_id = ?",
                (float(w), int(ex_id), program_id),
            )

        if replace_log_id is None:
            log_id = conn.execute(
                """
                INSERT INTO workout_logs
                (user_id, workout_date, day_name, user_report, coach_reply, program_id, weights_before)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, date_str, day_name, report, reply, program_id, snapshot),
            ).lastrowid
        else:
            log_id = replace_log_id
            conn.execute(
                """
                UPDATE workout_logs
                SET day_name = ?, user_report = ?, coach_reply = ?, program_id = ?, weights_before = ?
                WHERE id = ? AND user_id = ?
                """,
                (day_name, report, reply, program_id, snapshot, replace_log_id, user_id),
            )
            conn.execute("DELETE FROM weight_history WHERE log_id = ?", (replace_log_id,))

        missed = {int(i) for i in (missed_ids or ())}
        for row_id, weight in (day_weights or {}).items():
            ex = conn.execute(
                "SELECT exercise_id, exercise_name FROM program_exercises WHERE id = ? AND program_id = ?",
                (int(row_id), program_id),
            ).fetchone()
            if ex is None:
                continue
            conn.execute(
                """
                INSERT INTO weight_history
                (user_id, program_id, log_id, workout_date, exercise_key, exercise_id, exercise_name, weight, missed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, program_id, log_id, date_str, exercise_key(ex["exercise_id"], ex["exercise_name"]),
                 ex["exercise_id"], ex["exercise_name"], float(weight), 1 if int(row_id) in missed else 0),
            )
        return True


def get_weight_history(user_id: int, since: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    """История рабочих весов {exercise_key: [{date, weight, name, exercise_id, log_id}, ...]} по возрастанию даты."""
    query = "SELECT * FROM weight_history WHERE user_id = ?"
    params: list = [user_id]
    if since:
        query += " AND workout_date >= ?"
        params.append(since)
    query += " ORDER BY workout_date, id"
    result: Dict[str, List[Dict[str, Any]]] = {}
    with get_connection() as conn:
        for r in conn.execute(query, params).fetchall():
            result.setdefault(r["exercise_key"], []).append(
                {"date": r["workout_date"], "weight": r["weight"], "name": r["exercise_name"], "exercise_id": r["exercise_id"],
                 "log_id": r["log_id"], "missed": bool(r["missed"])}
            )
    return result


# ==================== ПРЕДЛОЖЕНИЕ ОБНОВИТЬ ПРОГРАММУ ====================

def get_refresh_candidates(today: str) -> List[int]:
    """Активные атлеты с программой, которым сегодня уже можно (не слишком рано) предложить обновление."""
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT u.user_id AS user_id
            FROM users u
            JOIN profiles p ON p.user_id = u.user_id
            JOIN programs g ON g.user_id = u.user_id AND g.is_active = 1
            WHERE u.fsm_state = 'ACTIVE' AND u.is_active = 1
              AND (p.refresh_next_offer IS NULL OR p.refresh_next_offer <= ?)
        """, (today,)).fetchall()
    return [r["user_id"] for r in rows]
