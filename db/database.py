# db.py
"""
Модуль для работы с базой данных SQLite.
Хранит профили пользователей, состояние FSM-онбординга,
доступный инвентарь, программы тренировок и историю отчётов.

Все метки времени created_at / updated_at хранятся в UTC (CURRENT_TIMESTAMP).
"""

import json
import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fitness_bot.db")

VALID_SOURCE_TYPES = {"custom", "ai_generated"}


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
            location_type TEXT,                    -- 'gym', 'home', 'street'
            days_per_week INTEGER,                 -- Сколько дней в неделю готов тренироваться (1-7)
            session_minutes INTEGER,               -- Желаемая длительность одной тренировки, минут
            split_preference TEXT,                 -- 'full_body' | 'upper_lower' | 'ppl' | 'bro_split' | NULL
            base_lifts TEXT DEFAULT '{}',          -- JSON с известными рабочими весами/повторами ключевых движений
            base_lifts_text TEXT,                  -- Как атлет описал свои показатели своими словами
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

        # 4. Программа тренировок
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS programs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,                   -- Название программы (например, "Full Body 3 дня")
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
            FOREIGN KEY (program_id) REFERENCES programs(id) ON DELETE CASCADE
        );
        """)

        # 6. Логи тренировок и отчётов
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

        # --- Миграция старых баз: добавляем недостающие колонки ---
        _ensure_column(cursor, "profiles", "sex", "TEXT")
        _ensure_column(cursor, "profiles", "days_per_week", "INTEGER")
        _ensure_column(cursor, "profiles", "session_minutes", "INTEGER")
        _ensure_column(cursor, "profiles", "split_preference", "TEXT")
        _ensure_column(cursor, "profiles", "base_lifts", "TEXT DEFAULT '{}'")
        _ensure_column(cursor, "profiles", "base_lifts_text", "TEXT")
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


def reset_fsm(user_id: int) -> None:
    """Полный сброс анкеты: состояние NEW и пустой черновик (профиль и программа не удаляются)."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE users SET fsm_state = 'NEW', fsm_draft = '{}' WHERE user_id = ?", (user_id,)
        )


def finish_onboarding(user_id: int, profile_data: Dict[str, Any], equipment_tags: Iterable[str]):
    """Завершает онбординг, сохраняя профиль, инвентарь и переключая пользователя в активный режим."""
    injuries_json = json.dumps(profile_data.get("injuries") or [], ensure_ascii=False)
    base_lifts_json = json.dumps(profile_data.get("base_lifts") or {}, ensure_ascii=False)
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
             split_preference, base_lifts, base_lifts_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                split_preference = excluded.split_preference,
                base_lifts = excluded.base_lifts,
                base_lifts_text = excluded.base_lifts_text,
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
            profile_data.get("split_preference"),
            base_lifts_json,
            profile_data.get("raw_base_lifts"),
        ))

        # 2. Сохраняем оборудование
        conn.execute("DELETE FROM user_equipment WHERE user_id = ?", (user_id,))
        conn.executemany(
            "INSERT INTO user_equipment (user_id, equipment_tag) VALUES (?, ?)",
            [(user_id, tag) for tag in tags],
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
        return res


def get_user_equipment(user_id: int) -> List[str]:
    """Возвращает список тегов инвентаря пользователя."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT equipment_tag FROM user_equipment WHERE user_id = ? ORDER BY equipment_tag",
            (user_id,),
        ).fetchall()
        return [r["equipment_tag"] for r in rows]


# ==================== ОПЕРАЦИИ С ПРОГРАММОЙ ТРЕНИРОВОК ====================

def save_program(user_id: int, title: str, source_type: str, days_data: List[Dict[str, Any]]) -> int:
    """
    Сохраняет программу тренировок и делает её единственной активной.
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
    Бросает ValueError при некорректных входных данных (до записи в БД).
    """
    if source_type not in VALID_SOURCE_TYPES:
        raise ValueError(f"source_type должен быть одним из {sorted(VALID_SOURCE_TYPES)}, получено: {source_type!r}")
    if not title or not title.strip():
        raise ValueError("title не может быть пустым")
    if not days_data:
        raise ValueError("days_data не может быть пустым")

    # Валидируем и нормализуем заранее, чтобы не оставлять в БД «пустую» программу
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
            ))

    with get_connection(immediate=True) as conn:
        # Деактивируем предыдущие программы (частичный уникальный индекс гарантирует единственность активной)
        conn.execute("UPDATE programs SET is_active = 0 WHERE user_id = ? AND is_active = 1", (user_id,))

        cursor = conn.execute(
            "INSERT INTO programs (user_id, title, source_type, is_active) VALUES (?, ?, ?, 1)",
            (user_id, title.strip(), source_type),
        )
        program_id = cursor.lastrowid

        conn.executemany("""
            INSERT INTO program_exercises
            (program_id, day_name, day_order, exercise_order, exercise_id, exercise_name,
             sets, reps, target_weight, rir, rest_seconds, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [(program_id, *r) for r in rows])

        return program_id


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
                    "exercises": [],
                }
            days[key]["exercises"].append(dict(r))

        prog_data["days"] = sorted(days.values(), key=lambda x: x["day_order"])
        return prog_data


# ==================== ОТЧЁТЫ О ТРЕНИРОВКАХ ====================

def has_submitted_on(user_id: int, date_str: str) -> bool:
    """Был ли уже принят отчёт за указанную дату (YYYY-MM-DD)."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT last_submission_date FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        return bool(row and row["last_submission_date"] == date_str)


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
) -> bool:
    """
    Атомарно (одной транзакцией) принимает отчёт:
      • проверяет защиту от дублей за дату (для новой записи);
      • при исправлении сначала откатывает веса к состоянию до исходного отчёта;
      • применяет новые веса (updates: {id строки program_exercises: вес});
      • пишет или перезаписывает запись в workout_logs.
    weights_before — снимок весов всей программы ДО отчёта (нужен для будущего исправления).
    Возвращает False, если отчёт за эту дату уже принят (или исправляемой записи нет).
    """
    for w in list(updates.values()) + list(weights_before.values()):
        if w is None or w < 0:
            raise ValueError("вес должен быть неотрицательным числом")

    snapshot = json.dumps({str(k): float(v) for k, v in weights_before.items()})

    with get_connection(immediate=True) as conn:
        if replace_log_id is None:
            cursor = conn.execute(
                "UPDATE users SET last_submission_date = ? "
                "WHERE user_id = ? AND (last_submission_date IS NULL OR last_submission_date != ?)",
                (date_str, user_id, date_str),
            )
            if cursor.rowcount == 0:
                return False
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
            conn.execute(
                """
                INSERT INTO workout_logs
                (user_id, workout_date, day_name, user_report, coach_reply, program_id, weights_before)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, date_str, day_name, report, reply, program_id, snapshot),
            )
        else:
            conn.execute(
                """
                UPDATE workout_logs
                SET day_name = ?, user_report = ?, coach_reply = ?, program_id = ?, weights_before = ?
                WHERE id = ? AND user_id = ?
                """,
                (day_name, report, reply, program_id, snapshot, replace_log_id, user_id),
            )
        return True
