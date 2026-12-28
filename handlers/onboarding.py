# onboarding.py
"""
Машина состояний (FSM) онбординга новых атлетов ВКонтакте.
Собирает анамнез, инвентарь (с учетом нестандартных залов)
и маршрутизирует между загрузкой своей программы и составлением новой.
"""

import re
from typing import Dict, Optional, Tuple

from core.ui import Color, Keyboard

from core import locations
from db import database as db

# Результат диспетчера: (текст ответа, JSON клавиатуры VK или None).
# Особые "тексты-команды" для вызывающего кода (значения сохранены как раньше):
ACTION_GENERATE_PROGRAM = "GENERATE_PROGRAM"
ACTION_PARSE_CUSTOM_PROGRAM = "PARSE_CUSTOM_PROGRAM"

Response = Tuple[str, Optional[str]]

# Базовый список инвентаря для зала и дома
EQUIPMENT_CATALOG = {
    "1": ("Штанга и блины", "barbell"),
    "2": ("Стойки для приседа / Рама", "squat_rack"),
    "3": ("Горизонтальная скамья", "flat_bench"),
    "4": ("Наклонная скамья (регулируемая)", "incline_bench"),
    "5": ("Гантели (гантельный ряд)", "dumbbells"),
    "6": ("Турник", "pullup_bar"),
    "7": ("Брусья", "dip_bars"),
    "8": ("Кроссовер (двойной блочный)", "cable_crossover"),
    "9": ("Верхний блок для тяги к груди", "lat_pulldown_machine"),
    "10": ("Горизонтальный блок (тяга к поясу)", "seated_cable_row_machine"),
    "11": ("Жим ногами (платформа)", "leg_press_machine"),
    "12": ("Сгибание ног в тренажере", "leg_curl_machine"),
    "13": ("Разгибание ног в тренажере", "leg_extension_machine"),
    "14": ("Хаммер / тренажер на грудь", "chest_machine"),
    "15": ("Резиновые петли / эспандеры", "resistance_band"),
    "16": ("Тренажёр для жима от плеч", "shoulder_press_machine"),
    "17": ("Т-гриф / рычажная тяга с упором грудью", "t_bar_machine"),
    "18": ("Гакк-тренажёр (гакк-присед)", "hack_squat_machine"),
    "19": ("Z-гриф (изогнутая штанга для бицепса) и блины", "ez_bar"),
}

ALL_EQUIPMENT_TAGS = {tag for _, tag in EQUIPMENT_CATALOG.values()}

JOINT_LABELS = {
    "lower_back": "поясница",
    "knees": "колени",
    "shoulders": "плечи",
    "elbows": "локти",
    "wrists": "кисти",
}

# Порядок важен: более специфичные ключи — раньше
GOAL_KEYWORDS = [
    ("гипертроф", "hypertrophy"),
    ("набор масс", "hypertrophy"),
    ("сил", "strength"),
    ("пауэрлифтинг", "strength"),
    ("сброс", "fat_loss"),
    ("рельеф", "fat_loss"),
    ("поддержан", "recomp"),
    ("офп", "recomp"),
]

# Опыт тренировок: порядок важен (новичок проверяется первым — при сомнении выбираем более безопасный вариант)
EXPERIENCE_KEYWORDS = [
    ("новичок", "beginner"),
    ("начина", "beginner"),
    ("никогда", "beginner"),
    ("средн", "intermediate"),
    ("опытн", "advanced"),
    ("продвин", "advanced"),
]

SPLIT_LABELS = {
    "full_body": "Фулбоди (все группы мышц за тренировку)",
    "upper_lower": "Верх/Низ",
    "ppl": "Push/Pull/Legs (жим/тяга/ноги)",
    "bro_split": "Классический сплит по группам мышц",
}

FREQUENCY_WORDS = {
    "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
    "пять": 5, "шесть": 6, "семь": 7,
}

# Дни недели: 0 = понедельник ... 6 = воскресенье
WEEKDAY_ABBR = {"пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6}
WEEKDAY_PREFIX = {"поне": 0, "втор": 1, "сред": 2, "четв": 3, "пятн": 4, "субб": 5, "воск": 6}
WEEKDAY_RE = re.compile(
    r"\b(пн|вт|ср|чт|пт|сб|вс)\b|\b(понедельник\w*|вторник\w*|сред[ауы]\b|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)"
)
WEEKDAY_NAMES_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
WEEKDAY_SHORT_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

# Если атлет назвал только количество дней (без конкретных дат) — разносим их равномерно по неделе,
# чтобы были реальные дни для напоминаний и восстановление между тренировками было логичным.
AUTO_SCHEDULE_DAYS = {
    1: [2], 2: [1, 4], 3: [0, 2, 4], 4: [0, 1, 3, 4],
    5: [0, 1, 2, 3, 4], 6: [0, 1, 2, 3, 4, 5], 7: [0, 1, 2, 3, 4, 5, 6],
}

MAX_FREE_TEXT = 500
MIN_PROGRAM_LEN = 20
MIN_BASE_LIFTS_LEN = 2
DEFAULT_SESSION_MINUTES = 60


# ======================================================================
# Вспомогательные функции
# ======================================================================

def _norm(text: str) -> str:
    """Нижний регистр, ё -> е, схлопывание пробелов."""
    return re.sub(r"\s+", " ", text.lower().replace("ё", "е")).strip()


def _save(user_id: int, state: str, draft: dict) -> None:
    """
    Всегда передаём в БД ПОЛНЫЙ черновик (update_fsm_state дописывает его поверх старого).
    """
    db.update_fsm_state(user_id, state, draft)


def build_keyboard(buttons: list, one_time: bool = True) -> Keyboard:
    """Собирает нейтральную клавиатуру из списка строк кнопок (VK и веб рисуют её каждый по-своему)."""
    return Keyboard.build(buttons, one_time)


def get_step_keyboard(state: str, draft: dict) -> Optional[Keyboard]:
    """Возвращает клавиатуру под конкретный шаг анкеты."""
    if state == "STEP_GOAL":
        return build_keyboard([
            [("Набор массы (гипертрофия)", Color.PRIMARY)],
            [("Сила (пауэрлифтинг)", Color.PRIMARY)],
            [("Сброс веса / Рельеф", Color.PRIMARY)],
            [("Поддержание формы / ОФП", Color.SECONDARY)],
        ])

    if state == "STEP_EXPERIENCE":
        return build_keyboard([
            [("Новичок (до 6 месяцев)", Color.PRIMARY)],
            [("Средний (от 6 месяцев до 2 лет)", Color.PRIMARY)],
            [("Опытный (больше 2 лет)", Color.PRIMARY)],
        ])

    if state == "STEP_INJURIES":
        return build_keyboard([
            [("Все суставы здоровы ✅", Color.POSITIVE)],
            [("Колени", Color.NEGATIVE), ("Поясница", Color.NEGATIVE)],
            [("Плечи", Color.NEGATIVE), ("Локти / Кисти", Color.NEGATIVE)],
            [("Готово (продолжить) ➡️", Color.PRIMARY)],
        ])

    if state == "STEP_LOCATION":
        return build_keyboard([
            [("Тренажерный зал 🏋️", Color.PRIMARY)],
            [("Дома 🏠", Color.SECONDARY)],
            [("Уличная площадка / Турники 🌳", Color.SECONDARY)],
            [("Зал + улица", Color.PRIMARY), ("Зал + дом", Color.PRIMARY)],
            [("Улица + дом", Color.PRIMARY), ("Зал + улица + дом", Color.PRIMARY)],
        ])

    if state in ("STEP_DAY_LOCATIONS", "EDIT_DAY_LOCATIONS"):
        return build_keyboard([[(AUTO_LOCATIONS_LABEL, Color.POSITIVE)]])

    if state in ("STEP_SCHEDULE", "EDIT_SCHEDULE"):
        return build_keyboard([
            [("Пн, Ср, Пт — 60 мин", Color.PRIMARY)],
            [("Вт, Чт, Сб — 60 мин", Color.PRIMARY)],
            [("Пн-Пт — 45 мин", Color.SECONDARY)],
        ])

    if state == "STEP_WEIGHTS_RANGE":
        return build_keyboard([
            [("Стандартный набор ✅", Color.POSITIVE)],
        ])

    if state == "STEP_SPLIT":
        return build_keyboard([
            [(SPLIT_LABELS["full_body"], Color.PRIMARY)],
            [(SPLIT_LABELS["upper_lower"], Color.PRIMARY)],
            [(SPLIT_LABELS["ppl"], Color.PRIMARY)],
            [(SPLIT_LABELS["bro_split"], Color.SECONDARY)],
        ])

    if state == "STEP_MUSCLE_PREFS":
        return build_keyboard([
            [(NO_MUSCLE_PREFS_LABEL, Color.POSITIVE)],
            [("Упор на спину и плечи", Color.PRIMARY), ("Упор на ноги", Color.PRIMARY)],
            [("Упор на грудь и руки", Color.PRIMARY)],
        ])

    if state == "STEP_PROGRAM_CHOICE":
        return build_keyboard([
            [("У меня есть своя программа 📋", Color.PRIMARY)],
            [("Составить мне с нуля 🤖", Color.POSITIVE)],
        ])

    return None


NO_MUSCLE_PREFS_LABEL = "Без предпочтений — сбалансированно ✅"

MUSCLE_PREFS_PROMPT = (
    "💪 Есть ли предпочтения по группам мышц?\n"
    "Напиши, на какие хочешь сделать упор (грудь, спина, плечи, ноги/ягодицы, руки, пресс) "
    "и какие качать не хочешь — если такие есть.\n"
    "Например: «Упор на спину и плечи, ноги не люблю».\n"
    "Если предпочтений нет — жми «Без предпочтений». Программа в любом случае будет сбалансированной: "
    "я постараюсь задействовать все группы мышц, а твои пожелания учту дополнительным объёмом."
)

INJURIES_PROMPT = (
    "⚠️ Теперь важнейший вопрос о здоровье суставов и позвоночника:\n"
    "Есть ли старые травмы или боли в суставах?\n"
    "Нажимай на кнопки суставов, которые беспокоят, или нажми «Все суставы здоровы ✅».\n"
    "Если есть острая боль или диагноз — сначала лучше обратиться к врачу."
)

SCHEDULE_PROMPT = (
    "📅 В какие дни недели ты хочешь или планируешь тренироваться и сколько минут есть на каждую тренировку?\n"
    "• Время одинаковое: «Пн, Ср, Пт по 60 минут»\n"
    "• По-разному: «Пн 90, Ср 60, Пт 45»\n"
    "• Дни пока не знаешь: «3 дня в неделю, 60 минут» — разнесу по неделе сам.\n"
    "По этим дням буду присылать напоминания."
)

AUTO_LOCATIONS_LABEL = "Распредели сам ✅"

LOCATION_PROMPT = (
    "Где ты хочешь или планируешь тренироваться? Выбери одно место или совмести несколько — например, «Зал + улица»: "
    "тогда дальше уточню, в какие дни где ты будешь и сколько дней проводить в каждом месте."
)

SCHEDULE_MIXED_HINT = (
    "\n\n📍 Ты выбрал несколько мест ({places}). Следом спрошу, где ты хочешь тренироваться в каждый из этих дней. "
    "Если уже знаешь — можно сразу указать место у дня: «Пн зал 60, Ср улица 45, Пт дом 60», "
    "или количество: «2 дня зал, 1 день улица, по 60 минут»."
)


def schedule_prompt(place_list: Optional[list] = None) -> str:
    """Вопрос про расписание; для нескольких мест добавляется подсказка про место по дням."""
    if place_list and len(place_list) > 1:
        names = ", ".join(locations.LOCATION_LABELS[loc].lower() for loc in place_list)
        return SCHEDULE_PROMPT + SCHEDULE_MIXED_HINT.format(places=names)
    return SCHEDULE_PROMPT


def schedule_prompt_for_user(user_id: int) -> str:
    """Для /schedule: те же подсказки, если у атлета несколько мест тренировок."""
    return schedule_prompt(locations.ordered(db.get_location_equipment(user_id)))


def _days_word(n: int) -> str:
    return f"{n} {'день' if n % 10 == 1 and n % 100 != 11 else 'дня' if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 'дней'}"


def day_locations_prompt(days: list, place_list: list) -> str:
    """Вопрос «где ты тренируешься в каждый из этих дней» с примерами из его же дней и мест."""
    names = [locations.LOCATION_LABELS[loc].lower() for loc in place_list]
    ds = [WEEKDAY_SHORT_RU[d] for d in days]
    per_day = ", ".join(f"{d} {names[i % len(names)]}" for i, d in enumerate(ds[:3]))
    shares = [len(days) // len(names) + (1 if i < len(days) % len(names) else 0) for i in range(len(names))]
    per_count = ", ".join(f"{_days_word(c)} {n}" for c, n in zip(shares, names) if c)
    return (
        f"📍 Где ты хочешь тренироваться в каждый из этих дней ({', '.join(ds)})? Места: {', '.join(names)}.\n"
        f"• По дням: «{per_day}»\n"
        f"• По количеству: «{per_count}» — разнесу по неделе сам\n"
        f"• С пожеланиями: «{names[0]} в будни, {names[-1]} в выходные» или «{names[-1]} по сб»\n"
        "Не хочешь выбирать — жми «Распредели сам ✅»: поделю дни поровну."
    )


GOAL_QUESTION = "Выбери свою главную цель:"

STATS_PROMPT = (
    "Отлично! Теперь укажи твои физические параметры в одном сообщении:\n\n"
    "👉 Пол, Возраст, Рост (см) и текущий Вес (кг).\n"
    "Пример: «Мужской, 27 лет, 182 см, 84 кг»"
)

EXPERIENCE_QUESTION = (
    "🏋️ Какой у тебя опыт силовых тренировок? От этого зависит, какую программу и нагрузку я составлю."
)

BASE_LIFTS_PROMPT = (
    "💪 Раз у тебя уже есть опыт — укажи ТЕКУЩИЕ рабочие веса (в кг) одним сообщением, "
    "чтобы я считал программу под твою реальную силу, а не писал «подбери вес сам»:\n"
    "жим лёжа, присед, становая тяга, жим стоя (если делаешь) и сколько раз ты подтягиваешься.\n\n"
    "Пример: «Жим 80, присед 100, становая 120, подтягивания 10».\n"
    "Если какого-то движения нет в опыте — просто не указывай его. Если совсем не знаешь веса — напиши «Не знаю»."
)

OTHER_SPORTS_PROMPT = (
    "🏃‍♂️ Есть ли другие нагрузки (спорт, тяжёлая работа) или добавки/фарма, которые влияют на восстановление?\n"
    "Например: бег 2 раза в неделю, работа на ногах, креатин. Если ничего нет — напиши «Нет»."
)

SPLIT_QUESTION = "🧩 У тебя богатый опыт — выбери желаемый формат сплита:"

CUSTOM_PROGRAM_PROMPT = (
    "Отлично! Пришли свою программу одним сообщением.\n\n"
    "Формат может быть любым понятным, например:\n"
    "День 1:\n"
    "- Жим штанги лежа: 3х8 (80 кг)\n"
    "- Тяга верхнего блока: 3х10 (60 кг)\n"
    "- Разводка гантелей: 3х12 (10 кг)\n\n"
    "День 2:\n"
    "- Присед: 3х8 (90 кг)..."
)


def weights_range_prompt(draft: dict, ack: str = "") -> str:
    """Вопрос про диапазон гантелей и блинов (ack — подтверждение предыдущего шага, если нужно)."""
    equip = set(draft.get("equipment") or [])
    parts = []
    if "dumbbells" in equip:
        parts.append("гантели — диапазон и шаг (например: «Гантели 4-32 кг, шаг 2»)")
    if "barbell" in equip:
        parts.append("блины для штанги — минимальный вес одного блина (например: «Блины от 1.25 кг»)")
    several = ""
    if len(draft_places(draft)) > 1:
        several = (
            "\nУ тебя несколько мест, а диапазон один на все: если в разных местах наборы разные, "
            "напиши тот, что есть везде (обычно — самый скромный, например домашний)."
        )
    head = f"{ack}\n\n" if ack else ""
    return (
        f"{head}"
        f"⚖️ Последний технический момент: укажи {' и '.join(parts)}.\n"
        "Это поможет не предлагать веса, которых у тебя физически нет, и которые нельзя собрать "
        "с таким шагом. Если всё стандартное или не знаешь — жми «Стандартный набор ✅»."
        f"{several}"
    )


PROGRAM_CHOICE_PROMPT = (
    "Финальный шаг: как мы поступим с программой тренировок?\n\n"
    "1️⃣ «У меня есть своя программа 📋» — ты пришлешь свои упражнения, подходы и веса, "
    "а я начну вести тебя по ним и планировать веса.\n"
    "2️⃣ «Составить мне с нуля 🤖» — я подберу безопасный сплит под твои цели и инвентарь."
)


# Подсказки при непонятном вводе: что именно ждём на текущем шаге
REPROMPTS = {
    "STEP_GOAL": "Не распознал цель. Выбери вариант кнопкой ниже 👇",
    "STEP_STATS": (
        "Не смог разобрать параметры. Напиши пол, возраст, рост и вес с единицами, например:\n"
        "«Мужской, 27 лет, 182 см, 84 кг»"
    ),
    "STEP_EXPERIENCE": "Выбери свой опыт тренировок кнопкой ниже 👇",
    "STEP_BASE_LIFTS": (
        "Не получилось разобрать. Напиши рабочие веса (в кг) для жима лёжа, приседа, становой тяги "
        "и/или сколько раз ты подтягиваешься, одним сообщением. Если не знаешь — напиши «Не знаю»."
    ),
    "STEP_INJURIES": "Нажми на кнопку сустава, «Все суставы здоровы ✅» или «Готово (продолжить) ➡️».",
    "STEP_OTHER_SPORTS": "Напиши текстом, какие ещё нагрузки у тебя есть, или «Нет».",
    "STEP_SUPPLEMENTS": "Напиши текстом, что принимаешь, или «Нет».",
    "STEP_LOCATION": "Не понял, где ты хочешь тренироваться. Выбери кнопкой ниже 👇 или напиши, например: «зал + улица».",
    "STEP_EQUIPMENT": (
        "Не нашёл в сообщении номеров из списка. Пришли номера через пробел или запятую "
        "(можно диапазоном: 1-5), «Все», «Все, кроме 7, 9» или «Нет», если инвентаря нет."
    ),
    "STEP_SCHEDULE": (
        "Не разобрал расписание. Напиши дни недели и, если время разное, минуты у каждого "
        "(например: «Пн 60, Ср 45, Пт 90») или просто «3 дня в неделю, 60 минут»."
    ),
    "STEP_DAY_LOCATIONS": "",   # текст строится по дням из черновика (см. _reprompt)
    "EDIT_DAY_LOCATIONS": "",
    "EDIT_SCHEDULE": (
        "Не разобрал расписание. Напиши дни недели и минуты, например «Пн 60, Ср 45, Пт 90», "
        "или «отмена», чтобы оставить как было."
    ),
    "STEP_WEIGHTS_RANGE": (
        "Не получилось разобрать. Напиши диапазон и шаг гантелей/блинов (например: «Гантели 4-32 кг шаг 2, "
        "блины от 1.25 кг») или нажми «Стандартный набор ✅»."
    ),
    "STEP_SPLIT": "Выбери желаемый формат сплита кнопкой ниже 👇",
    "STEP_MUSCLE_PREFS": (
        "Не понял. Напиши, на какие группы мышц сделать упор (грудь, спина, плечи, ноги, руки, пресс) "
        "и какие не качать, например: «Упор на ноги, руки не нужны». Или нажми «Без предпочтений»."
    ),
    "STEP_PROGRAM_CHOICE": "Выбери вариант кнопкой ниже 👇",
    "WAIT_CUSTOM_PROGRAM": (
        "Сообщение слишком короткое для программы. Пришли упражнения, подходы и веса "
        "одним сообщением (как в примере выше)."
    ),
}


def _reprompt(state: str, draft: dict) -> Response:
    if state in ("STEP_DAY_LOCATIONS", "EDIT_DAY_LOCATIONS"):
        days = [int(d) for d in (draft.get("training_days") if state == "STEP_DAY_LOCATIONS" else draft.get("edit_days")) or []]
        places = draft_places(draft) if state == "STEP_DAY_LOCATIONS" else None
        if places is None:
            places = locations.ordered(draft.get("locations") or []) or list(locations.LOCATIONS)
        return (
            f"Не получилось разобрать места. Дней в расписании {len(days)}: названные тобой места и дни должны "
            f"совпадать с ними.\n\n{day_locations_prompt(days, places)}"
        ), get_step_keyboard(state, draft)
    msg = REPROMPTS.get(state, "Не совсем понял ответ. Пожалуйста, воспользуйся кнопками.")
    return msg, get_step_keyboard(state, draft)


def minutes_label(minutes: int, rng: Optional[tuple] = None) -> str:
    """«90–120» для диапазона, «60» для обычного времени."""
    return f"{rng[0]}–{rng[1]}" if rng else str(minutes)


def format_schedule_short(schedule: dict) -> str:
    """«Пн, Ср, Пт (~60 мин)», «Пн, Ср (90–120 мин)» или «Пн 90–120 мин, Ср 60 мин», если время по дням разное."""
    by_day = schedule["minutes_by_day"]
    ranges = schedule.get("ranges_by_day") or {}
    labels = {d: minutes_label(m, ranges.get(d)) for d, m in by_day.items()}
    if len(set(labels.values())) > 1:
        return ", ".join(f"{WEEKDAY_SHORT_RU[d]} {labels[d]} мин" for d in sorted(by_day))
    first = next(iter(by_day))
    approx = "" if ranges.get(first) else "~"
    return f"{', '.join(WEEKDAY_SHORT_RU[d] for d in schedule['days'])} ({approx}{labels[first]} мин)"


def _after_schedule(user_id: int, draft: dict, ack: str) -> Response:
    """Общее продолжение после того, как расписание (и, если нужно, диапазон весов) собраны."""
    if draft.get("training_exp") == "advanced":
        _save(user_id, "STEP_SPLIT", draft)
        msg = f"{ack}\n\n{SPLIT_QUESTION}"
        return msg, get_step_keyboard("STEP_SPLIT", draft)

    _save(user_id, "STEP_PROGRAM_CHOICE", draft)
    msg = f"{ack}\n\n{PROGRAM_CHOICE_PROMPT}"
    return msg, get_step_keyboard("STEP_PROGRAM_CHOICE", draft)


def draft_places(draft: dict) -> list:
    """Места из черновика анкеты (анкета, начатая до смешанных программ, знает только location_type)."""
    places = locations.ordered(draft.get("locations") or [])
    if places:
        return places
    single = draft.get("location_type")
    return [single] if single in locations.LOCATIONS else ["gym"]


def _set_day_locations(draft: dict, by_day: Dict[int, str]) -> None:
    """Записывает места по дням в черновик; location_type = место или 'mixed'."""
    draft["locations_by_day"] = {str(d): loc for d, loc in sorted(by_day.items())}
    draft["location_type"] = locations.location_type_for(by_day, default=(draft_places(draft) or ["gym"])[0])


def equipment_prompt(places: list, index: int) -> str:
    """Список оборудования для места №index (для одного места — как раньше, для нескольких — с названием места)."""
    catalog_lines = [f"{k}. {v[0]}" for k, v in EQUIPMENT_CATALOG.items()]
    where = ""
    if len(places) > 1:
        where = (f"📍 {locations.label(places[index])} (место {index + 1} из {len(places)}). "
                 f"Что из этого есть {locations.place(places[index])}?\n")
    return (
        where +
        "⚠️ Важнейший пункт: залы и домашние условия бывают совершенно разными!\n"
        "Не надейся на 'стандарт'. Отметь, какое оборудование ТОЧНО есть у тебя в доступе.\n\n"
        "Отправь номера позиций через пробел или запятую (например: 1, 2, 3, 5, 8, 9, 11 "
        "или диапазоном: 1-5):\n\n"
        + "\n".join(catalog_lines) +
        "\n\nЕсли есть ВСЁ из списка — напиши «Все», если почти всё — «Все, кроме 7, 9». "
        "Если инвентаря нет (только свой вес) — «Нет»."
    )


def _after_equipment_and_schedule(user_id: int, draft: dict, ack: str) -> Response:
    """После расписания и мест по дням: диапазон гантелей/блинов (если есть что мерить) или следующий шаг анкеты."""
    equip = set(draft.get("equipment") or [])
    if equip & {"barbell", "dumbbells"}:
        _save(user_id, "STEP_WEIGHTS_RANGE", draft)
        msg = weights_range_prompt(draft, ack)
        return msg, get_step_keyboard("STEP_WEIGHTS_RANGE", draft)
    return _after_schedule(user_id, draft, ack)


# ======================================================================
# Парсеры пользовательского ввода
# ======================================================================

def parse_goal(text: str) -> Optional[str]:
    low = _norm(text)
    for key, goal in GOAL_KEYWORDS:
        if key in low:
            return goal
    return None


def parse_experience(text: str) -> Optional[str]:
    low = _norm(text)
    for key, level in EXPERIENCE_KEYWORDS:
        if key in low:
            return level
    return None


def parse_stats(text: str) -> Optional[dict]:
    """
    Разбирает «пол, возраст, рост, вес». Сначала ищет значения по единицам
    (см / кг / лет), чтобы не зависеть от порядка и запятых в дробях.
    Возвращает None, если данные не распознаны или вне разумных границ.
    """
    low = _norm(text).replace(",", ".")

    h = re.search(r"(\d{2,3}(?:\.\d+)?)\s*(?:см|cm)\b", low)
    w = re.search(r"(\d{2,3}(?:\.\d+)?)\s*(?:кг|kg)\b", low)
    a = re.search(r"(\d{1,2})\s*(?:лет|года|год|y)\b", low)

    age = int(a.group(1)) if a else None
    height = float(h.group(1)) if h else None
    weight = float(w.group(1)) if w else None

    # Запасной вариант: три числа без единиц — по порядку «возраст, рост, вес»
    if age is None and height is None and weight is None:
        nums = re.findall(r"\d+(?:\.\d+)?", low)
        if len(nums) == 3:
            age, height, weight = int(float(nums[0])), float(nums[1]), float(nums[2])

    if age is None or height is None or weight is None:
        return None
    if not (14 <= age <= 90 and 120 <= height <= 230 and 30 <= weight <= 300):
        return None

    sex = None
    if "жен" in low or re.search(r"\bf\b", low):
        sex = "female"
    elif "муж" in low or re.search(r"\bm\b", low):
        sex = "male"

    return {"age": age, "height": height, "weight": weight, "sex": sex}


def _numbers_to_tags(s: str) -> set:
    """Номера позиций каталога (с поддержкой диапазонов 1-5) -> теги оборудования."""
    tags = set()
    max_n = len(EQUIPMENT_CATALOG)
    range_re = r"(\d+)\s*[-–—]\s*(\d+)"
    for a, b in re.findall(range_re, s):
        for n in range(int(a), min(int(b), max_n) + 1):
            if str(n) in EQUIPMENT_CATALOG:
                tags.add(EQUIPMENT_CATALOG[str(n)][1])
    rest = re.sub(range_re, " ", s)
    for n in re.findall(r"\d+", rest):
        if n in EQUIPMENT_CATALOG:
            tags.add(EQUIPMENT_CATALOG[n][1])
    return tags


BASE_LIFT_PATTERNS = [
    ("overhead_press", r"(?:жим\s+стоя|армейск\w*\s+жим\w*|жим\s+над\s+головой)\D{0,10}(\d+(?:[.,]\d+)?)"),
    ("bench_press", r"жим(?!\s*(?:стоя|над|ногами))\w*(?:\s+(?:лёжа|лежа|штанги))?\D{0,10}(\d+(?:[.,]\d+)?)"),
    ("squat", r"присед\w*\D{0,10}(\d+(?:[.,]\d+)?)"),
    ("deadlift", r"станов\w*\D{0,10}(\d+(?:[.,]\d+)?)"),
    ("pullups", r"подтяг\w*\D{0,10}(\d+(?:[.,]\d+)?)"),
]

BASE_LIFT_LABELS = {
    "bench_press": "жим лёжа",
    "squat": "присед",
    "deadlift": "становая тяга",
    "overhead_press": "жим стоя",
    "pullups": "подтягивания (повторы)",
}


def parse_base_lifts(text: str) -> dict:
    """Лучшая попытка вытащить числа базовых упражнений из свободного текста. Может вернуть {}."""
    low = _norm(text)
    result: dict = {}
    for key, pattern in BASE_LIFT_PATTERNS:
        m = re.search(pattern, low)
        if m:
            try:
                result[key] = float(m.group(1).replace(",", "."))
            except ValueError:
                continue
    return result


def is_base_lifts_skip(text: str) -> bool:
    low = _norm(text)
    return bool(re.fullmatch(r"(?:не знаю|нет данных|не помню|нет|skip|пропустить)[.!\s]*", low))


def parse_frequency(text: str) -> Optional[int]:
    low = _norm(text)
    m = re.search(r"\b([1-7])\b", low)
    if m:
        return int(m.group(1))
    for word, n in FREQUENCY_WORDS.items():
        if word in low:
            return n
    return None


def parse_duration(text: str) -> Optional[int]:
    low = _norm(text).replace(",", ".")
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", low)]
    if not nums:
        return None
    if re.search(r"час", low):
        nums = [n * 60 for n in nums]
    minutes = (nums[0] + nums[1]) / 2 if len(nums) >= 2 else nums[0]
    minutes = int(round(minutes))
    if not (15 <= minutes <= 240):
        return None
    return minutes


_DURATION_RANGE_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|–|—|−|до)\s*(\d+(?:\.\d+)?)(?![\d.])")


def parse_duration_range(text: str) -> Optional[Tuple[int, int]]:
    """
    Длительность диапазоном: «90-120 мин», «от 90 до 120», «1-1.5 часа» -> (90, 120) / (60, 90).
    Диапазон должен быть минутами: не меньше 15 и не больше 240, верхняя граница больше нижней хотя бы на 5
    (так «18-20» — время суток, а «3-4 дня» — частота — диапазоном длительности не считаются).
    """
    low = re.sub(r"(?<=\d),(?=\d)", ".", _norm(text))   # «1,5» -> «1.5»; запятая-разделитель («90-120, Ср 60») остаётся
    hours = bool(re.search(r"час", low))
    for m in _DURATION_RANGE_RE.finditer(low):
        a, b = float(m.group(1)), float(m.group(2))
        if hours:
            a, b = a * 60, b * 60
        lo, hi = int(round(a)), int(round(b))
        if 15 <= lo and hi <= 240 and hi - lo >= 5:
            return lo, hi
    return None


def parse_duration_info(text: str) -> Optional[Tuple[int, Optional[Tuple[int, int]]]]:
    """(минуты, диапазон | None): для диапазона минуты — его середина (для расчётов), сам диапазон сохраняется отдельно."""
    rng = parse_duration_range(text)
    if rng:
        return int(round((rng[0] + rng[1]) / 2)), rng
    minutes = parse_duration(text)
    return (minutes, None) if minutes else None


def _weekday_of(match: "re.Match") -> int:
    word = match.group(0)
    return WEEKDAY_ABBR[word] if word in WEEKDAY_ABBR else WEEKDAY_PREFIX[word[:4]]


def parse_schedule(text: str) -> Optional[dict]:
    """
    Разбирает расписание одним сообщением. Возвращает
    {"days": [0, 2, 4], "minutes_by_day": {0: 90, 2: 60, 4: 45}} или None, если не распознано.

    Понимает: «Пн 90, Ср 60, Пт 45» (у каждого дня своё время, запятые не обязательны),
    «Пн, Ср, Пт по 60 минут», «Пн-Пт 45 мин», «по часу: вт, чт» и — если дни не названы —
    просто количество: «3 дня в неделю, 60 минут» (дни разносятся по неделе автоматически).
    Если время не указано нигде, ставится 60 минут. Время можно указать диапазоном («Пн, Ср по 90-120 минут»): тогда в
    результате есть "ranges_by_day": {день: (от, до)}, а в minutes_by_day — середина диапазона.
    """
    low = _norm(text)

    # Диапазон «Пн-Пт» — одна длительность на все дни
    range_m = re.search(r"\b(пн|вт|ср|чт|пт|сб|вс)\s*[-–—]\s*(пн|вт|ср|чт|пт|сб|вс)\b", low)
    if range_m:
        start, end = WEEKDAY_ABBR[range_m.group(1)], WEEKDAY_ABBR[range_m.group(2)]
        days = sorted(set(range(start, end + 1) if end >= start else list(range(start, 7)) + list(range(0, end + 1))))
        info = parse_duration_info(low[range_m.end():]) or parse_duration_info(low[:range_m.start()])
        minutes, rng = info if info else (DEFAULT_SESSION_MINUTES, None)
        result = {"days": days, "minutes_by_day": {d: minutes for d in days}}
        if rng:
            result["ranges_by_day"] = {d: rng for d in days}
        return result

    # Перечисление дней: время каждого дня — число сразу после него (до следующего дня недели)
    tokens = list(WEEKDAY_RE.finditer(low))
    if tokens:
        loose = parse_duration_info(low[:tokens[0].start()])  # «по 60 минут: пн, ср»
        own: Dict[int, Optional[tuple]] = {}
        for i, m in enumerate(tokens):
            seg_end = tokens[i + 1].start() if i + 1 < len(tokens) else len(low)
            own[_weekday_of(m)] = parse_duration_info(low[m.end():seg_end])
        days = sorted(own)
        minutes_by_day: Dict[int, int] = {}
        ranges_by_day: Dict[int, Tuple[int, int]] = {}
        for i, d in enumerate(days):
            right = next((own[x] for x in days[i + 1:] if own[x]), None)  # «Пн, Ср, Пт по 60» -> 60 всем
            left = next((own[x] for x in reversed(days[:i]) if own[x]), None)
            info = own[d] or loose or right or left
            if info:
                minutes_by_day[d] = info[0]
                if info[1]:
                    ranges_by_day[d] = info[1]
            else:
                minutes_by_day[d] = DEFAULT_SESSION_MINUTES
        result = {"days": days, "minutes_by_day": minutes_by_day}
        if ranges_by_day:
            result["ranges_by_day"] = ranges_by_day
        return result

    # Дни не названы: «3 дня в неделю, 60 минут»
    freq = parse_frequency(low)
    if freq:
        without_freq = re.sub(r"\d+\s*(?:[-–—]|до)\s*\d+\s*(?:дн|раз)\w*|\d+\s*(?:дн|раз)\w*", " ", low)   # и «3-4 дня»
        info = parse_duration_info(without_freq)
        minutes, rng = info if info else (DEFAULT_SESSION_MINUTES, None)
        days = AUTO_SCHEDULE_DAYS[freq]
        result = {"days": days, "minutes_by_day": {d: minutes for d in days}}
        if rng:
            result["ranges_by_day"] = {d: rng for d in days}
        return result

    return None


# ======================================================================
# Места тренировок: зал / дом / улица, в том числе несколько сразу
# ======================================================================

LOCATION_PATTERNS = [
    ("gym", r"\bзал\w*|тренажер\w*"),
    ("home", r"\bдом\w*|квартир\w*"),
    ("street", r"улиц\w*|уличн\w*|турник\w*|площадк\w*|воркаут\w*|\bдвор\w*"),
]
ALL_PLACES_RE = re.compile(r"\bвсе\s+три\b|\bвсе\s+места\b|\bвезде\b")
AUTO_LOCATIONS_RE = re.compile(
    r"распредели|сам\b|на\s+твой\s+выбор|на\s+твое\s+усмотрение|как\s+удобно|как\s+лучше|поровну|авто|не\s+важно|без\s+разницы"
)
REST_LOCATION_RE = re.compile(r"остальн\w*|прочие|остаток")

_LOC_RE = re.compile("|".join(f"(?P<{loc}>{pat})" for loc, pat in LOCATION_PATTERNS))
_DAYSET_RE = re.compile(
    r"\b(?P<r1>пн|вт|ср|чт|пт|сб|вс)\s*[-–—]\s*(?P<r2>пн|вт|ср|чт|пт|сб|вс)\b"
    r"|(?P<wd>будн\w*)|(?P<we>выходн\w*)"
    r"|\b(?P<ab>пн|вт|ср|чт|пт|сб|вс)\b"
    r"|\b(?P<full>понедельник\w*|вторник\w*|сред[ауы]\b|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)"
)
_NUM = rf"(\d|{'|'.join(FREQUENCY_WORDS)})"
_UNIT = r"(?:дн\w*|ден\w*|раз\w*|трен\w*)"
_LOCW = r"(зал\w*|тренажер\w*|дом\w*|улиц\w*|уличн\w*|площадк\w*|турник\w*|квартир\w*)"
_COUNT_BEFORE = re.compile(rf"{_NUM}\s*{_UNIT}\s*(?:(?:в|на|во)\s+)?{_LOCW}")           # «2 дня зал», «3 раза в зале»
_COUNT_AFTER = re.compile(rf"{_LOCW}\s*[-–—:=]?\s*(?:(?:по|ровно|примерно)\s+)?{_NUM}\s*{_UNIT}")  # «зал 2 раза», «улица — 1 день»
_COUNT_BARE_BEFORE = re.compile(rf"(?<![\d.,]){_NUM}\s+(?:(?:в|на|во)\s+)?{_LOCW}")                    # «1 в зале, 2 на улице», «2 зал 1 улица»
_COUNT_BARE = re.compile(rf"{_LOCW}\s*[-–—:=]?\s*(?:(?:по|ровно)\s+)?{_NUM}\b(?!\d)(?![.,]\d)(?!\s*(?:мин|ч\b|час))")  # «зал 2, улица 1»


def parse_locations(text: str) -> list:
    """Места тренировок из ответа: «Зал + улица», «зал и дом», «все три»... Порядок канонический: зал, дом, улица."""
    low = _norm(text)
    found = {loc for loc, pat in LOCATION_PATTERNS if re.search(pat, low)}
    if ALL_PLACES_RE.search(low):
        found = set(locations.LOCATIONS)
    return locations.ordered(found)


def _loc_of_word(word: str) -> Optional[str]:
    return next((loc for loc, pat in LOCATION_PATTERNS if re.search(pat, word)), None)


def _count_value(word: str) -> Optional[int]:
    return int(word) if word.isdigit() else FREQUENCY_WORDS.get(word)


class _Tok:
    """Слово из ответа про места: группа дней недели («пн», «будни», «пн-пт») или место."""
    __slots__ = ("pos", "kind", "value", "single")

    def __init__(self, pos: int, kind: str, value, single: bool = False):
        self.pos, self.kind, self.value, self.single = pos, kind, value, single


def _tokens(low: str) -> list:
    toks = []
    for m in _DAYSET_RE.finditer(low):
        single = False
        if m.group("r1"):
            a, b = WEEKDAY_ABBR[m.group("r1")], WEEKDAY_ABBR[m.group("r2")]
            days = set(range(a, b + 1)) if b >= a else set(range(a, 7)) | set(range(0, b + 1))
        elif m.group("wd"):
            days = {0, 1, 2, 3, 4}
        elif m.group("we"):
            days = {5, 6}
        else:
            word = m.group("ab") or m.group("full")
            days, single = {WEEKDAY_ABBR[word] if word in WEEKDAY_ABBR else WEEKDAY_PREFIX[word[:4]]}, True
        toks.append(_Tok(m.start(), "days", days, single))
    for m in _LOC_RE.finditer(low):
        toks.append(_Tok(m.start(), "loc", m.lastgroup))
    return sorted(toks, key=lambda t: t.pos)


def _location_wishes(toks: list) -> Dict[str, set]:
    """«Зал в будни, улица по сб»: к месту относятся дни, названные после него и до следующего места."""
    wishes: Dict[str, set] = {}
    current = None
    for t in toks:
        if t.kind == "loc":
            current = t.value
        elif current:
            wishes.setdefault(current, set()).update(t.value)
    return wishes


def parse_location_counts(low: str, bare: bool = False) -> Tuple[Dict[str, int], str]:
    """
    Сколько дней в каком месте: «2 дня зал, 1 день улица», «зал 3 раза, дом 2». Возвращает ({место: число}, текст без этих фраз).
    bare=True разрешает числа без слов «дня/раза» («зал 2, улица 1») — только там, где нет путаницы с минутами.
    """
    counts: Dict[str, int] = {}
    spans: list = []
    regexes = [(_COUNT_BEFORE, 1, 2), (_COUNT_AFTER, 2, 1)] + ([(_COUNT_BARE_BEFORE, 1, 2), (_COUNT_BARE, 2, 1)] if bare else [])
    for rx, num_group, loc_group in regexes:
        for m in rx.finditer(low):
            if any(m.start() < end and start < m.end() for start, end in spans):
                continue
            loc, n = _loc_of_word(m.group(loc_group)), _count_value(m.group(num_group))
            if loc and n and 1 <= n <= 7:
                counts[loc] = counts.get(loc, 0) + n
                spans.append(m.span())
    cleaned = low
    for start, end in sorted(spans, reverse=True):
        cleaned = cleaned[:start] + " " + cleaned[end:]
    return counts, cleaned


def _even_counts(n_days: int, place_list: list) -> Dict[str, int]:
    """Поровну; лишние дни достаются первым местам (зал, дом, улица)."""
    k = len(place_list)
    return {loc: n_days // k + (1 if i < n_days % k else 0) for i, loc in enumerate(place_list)}


def _spread(items, k: int) -> list:
    """k элементов, равномерно разбросанных по отсортированному списку (для «зал 3 раза в будни» -> Пн, Ср, Пт)."""
    items = sorted(items)
    if k <= 0:
        return []
    if k >= len(items):
        return items
    if k == 1:
        return [items[len(items) // 2]]
    return [items[round(i * (len(items) - 1) / (k - 1))] for i in range(k)]


def _assign_by_counts(days: list, counts: Dict[str, int], wishes: Optional[Dict[str, set]] = None) -> Optional[Dict[int, str]]:
    """
    Раздаёт места по дням: сначала дни, которые атлет пожелал для места, потом остальные — по очереди и так, чтобы
    соседние тренировки по возможности проходили в разных местах. None — если сумма дней не сходится.
    """
    days = sorted(days)
    if sum(counts.values()) != len(days):
        return None
    wishes = wishes or {}
    assigned: Dict[int, str] = {}
    remaining = {loc: counts.get(loc, 0) for loc in locations.LOCATIONS}
    for loc in locations.LOCATIONS:
        cand = [d for d in days if d in wishes.get(loc, ()) and d not in assigned]
        take = min(remaining[loc], len(cand))
        for d in _spread(cand, take):
            assigned[d] = loc
        remaining[loc] -= take
    prev = None
    for d in days:
        if d not in assigned:
            options = [loc for loc in locations.LOCATIONS if remaining[loc] > 0]
            if not options:
                return None
            top = [loc for loc in options if remaining[loc] == max(remaining[o] for o in options)]
            assigned[d] = next((loc for loc in top if loc != prev), top[0])
            remaining[assigned[d]] -= 1
        prev = assigned[d]
    return dict(sorted(assigned.items()))


def _days_for_counts(counts: Dict[str, int], wishes: Dict[str, set]) -> list:
    """Дни недели под «зал 3 раза, улица 2»: сначала пожелания, остальное — обычная раскладка по неделе."""
    total = sum(counts.values())
    chosen: set = set()
    for loc in locations.LOCATIONS:
        wished = sorted(wishes.get(loc, set()) - chosen)
        chosen |= set(_spread(wished, min(counts.get(loc, 0), len(wished))))
    for d in AUTO_SCHEDULE_DAYS[total]:
        if len(chosen) < total:
            chosen.add(d)
    for d in range(7):
        if len(chosen) < total:
            chosen.add(d)
    return sorted(chosen)


def parse_day_locations(text: str, days: list, place_list: list, auto_ok: bool = True) -> Optional[Dict[int, str]]:
    """
    Где проходит каждая тренировка. days — дни расписания, place_list — места, которые выбрал атлет. Понимает:
      • по дням: «Пн зал, Ср улица, Пт дом», «зал: пн, ср; улица: пт», «Пн, Ср — зал, остальные дом»;
      • по количеству: «2 дня зал, 1 день улица», «зал 3, дом 2» — дни раскладываются по неделе;
      • пожелания: «зал в будни, улица в выходные», «зал 2 раза, улица 1 раз по сб»;
      • одно место на все дни («везде зал») и «распредели сам» (поровну).
    Возвращает {день недели: место} для каждого дня расписания или None, если не удалось (тогда спросим ещё раз).
    """
    low = _norm(text)
    days, place_list = sorted(days), locations.ordered(place_list)
    if not days or not place_list:
        return None
    if auto_ok and AUTO_LOCATIONS_RE.search(low):
        return _assign_by_counts(days, _even_counts(len(days), place_list))

    toks = _tokens(low)
    has_days = any(t.kind == "days" for t in toks)
    counts, _ = parse_location_counts(low, bare=not has_days)
    if counts:
        if set(counts) - set(place_list):
            return None
        return _assign_by_counts(days, counts, _location_wishes(toks))

    if not has_days:
        mentioned = locations.ordered(t.value for t in toks if t.kind == "loc")
        if not mentioned or set(mentioned) - set(place_list):
            return None
        if len(mentioned) == 1:
            return {d: mentioned[0] for d in days}
        return _assign_by_counts(days, _even_counts(len(days), mentioned))

    mapping: Dict[int, str] = {}
    if toks[0].kind == "loc":            # «зал: пн, ср; улица: пт»
        current = None
        for t in toks:
            if t.kind == "loc":
                current = t.value
            elif current:
                for d in t.value:
                    mapping.setdefault(d, current)
    else:                                # «Пн зал, Ср улица», «Пн, Ср — зал»: место закрывает накопленные дни
        pending: set = set()
        for t in toks:
            if t.kind == "days":
                pending |= t.value
            else:
                for d in pending:
                    mapping.setdefault(d, t.value)
                pending = set()
    if any(t.single and not t.value <= set(days) for t in toks if t.kind == "days"):
        return None                      # назван день, которого нет в расписании
    rest = REST_LOCATION_RE.search(low)
    rest_loc = next((t.value for t in toks if t.kind == "loc" and rest and t.pos > rest.start()), None)
    result: Dict[int, str] = {}
    for d in days:
        loc = mapping.get(d) or rest_loc
        if loc is None:
            return None
        result[d] = loc
    return result if not set(result.values()) - set(place_list) else None


def parse_mixed_schedule(text: str, place_list: list) -> Optional[dict]:
    """
    Расписание для нескольких мест одним сообщением. Как parse_schedule, плюс "locations_by_day": {день: место},
    если атлет сразу назвал места («Пн зал 60, Ср улица 45» или «2 дня зал, 1 день улица по 60 минут»);
    иначе "locations_by_day" = None и места спрашиваются отдельным шагом. None — расписание не распознано.
    """
    low = _norm(text)
    counts, cleaned = parse_location_counts(low, bare=False)
    if not counts:
        # «2 зал, 1 улица» без слов «дня/раза»: считаем это количеством, только если названы хотя бы два места с числами
        # (одно число рядом с местом может быть и минутами, и днями)
        bare_counts, bare_cleaned = parse_location_counts(low, bare=True)
        if len(bare_counts) >= 2:
            counts, cleaned = bare_counts, bare_cleaned
    if counts:
        total = sum(counts.values())
        if not 1 <= total <= 7 or set(counts) - set(place_list):
            return None
        wishes = _location_wishes(_tokens(low))
        days = _days_for_counts(counts, wishes)
        by_day = _assign_by_counts(days, counts, wishes)
        cleaned = _LOC_RE.sub(" ", _DAYSET_RE.sub(" ", cleaned))
        # «4 дня в неделю» — это число дней, а не минуты: убираем, иначе оно усредняется с настоящей длительностью
        cleaned = re.sub(rf"{_NUM}\s*{_UNIT}(?:\s+в\s+недел\w*)?", " ", cleaned)
        info = parse_duration_info(cleaned)
        minutes, rng = info if info else (DEFAULT_SESSION_MINUTES, None)
        result = {"days": days, "minutes_by_day": {d: minutes for d in days}, "locations_by_day": by_day}
        if rng:
            result["ranges_by_day"] = {d: rng for d in days}
        return result
    schedule = parse_schedule(text)
    if schedule is None:
        return None
    schedule["locations_by_day"] = parse_day_locations(text, schedule["days"], place_list, auto_ok=False)
    return schedule


def format_day_locations(by_day: Dict[int, str]) -> str:
    """«Пн — 🏋️ Зал, Ср — 🌳 Улица»."""
    return ", ".join(f"{WEEKDAY_SHORT_RU[d]} — {locations.label(loc)}" for d, loc in sorted(by_day.items()))


def format_location_split(by_day: Dict[int, str]) -> str:
    """«🏋️ Зал — 2 дня, 🌳 Улица — 1 день»."""
    counts = {loc: list(by_day.values()).count(loc) for loc in locations.LOCATIONS}
    return ", ".join(f"{locations.label(loc)} — {_days_word(n)}" for loc, n in counts.items() if n)


def _num(m: "re.Match", i: int) -> float:
    return float(m.group(i).replace(",", "."))


def parse_weights_range(text: str, need_dumbbells: bool = True, need_barbell: bool = True) -> Optional[dict]:
    """
    Ряд гантелей и минимальный блин. Возвращает:
      {}   — «стандартный набор» / «не знаю» (ограничений не накладываем),
      dict — распознанные значения (dumbbell_min / dumbbell_max / dumbbell_step / plate_min_kg),
      None — ничего не поняли.
    Если спрашивали про один снаряд, ключевое слово не обязательно: «2-40 шаг 2» или просто «1.25».
    """
    low = _norm(text).replace(",", ".")
    if re.search(r"станд|не знаю|не помню|обычн|нет данных|не важно", low):
        return {}

    result: dict = {}
    num = r"(\d+(?:\.\d+)?)"
    dumb = re.search(rf"гантел\w*\D{{0,12}}{num}\D{{1,6}}{num}", low)
    if not dumb and need_dumbbells and not need_barbell:
        dumb = re.search(rf"{num}\s*(?:-|–|—|до)\s*{num}", low)
    if dumb:
        lo, hi = sorted((_num(dumb, 1), _num(dumb, 2)))
        if 0.5 <= lo and hi <= 200 and lo < hi:
            result["dumbbell_min"], result["dumbbell_max"] = lo, hi
            step = re.search(rf"(?:шаг\w*|через)\D{{0,8}}{num}", low)
            if step and 0.25 <= _num(step, 1) <= 25:
                result["dumbbell_step"] = _num(step, 1)

    plate = re.search(rf"(?:блин\w*|диск\w*)\D{{0,12}}{num}", low)
    if not plate and need_barbell and not need_dumbbells:
        plate = re.search(num, low)
    if plate and 0.25 <= _num(plate, 1) <= 10:
        result["plate_min_kg"] = _num(plate, 1)

    return result or None


def parse_split(text: str) -> Optional[str]:
    low = _norm(text)
    if "фулбод" in low or "фулл боди" in low or "full body" in low:
        return "full_body"
    if "ppl" in low or re.search(r"push.*pull.*legs", low) or re.search(r"пуш.{0,3}пул", low):
        return "ppl"
    if ("верх" in low and "низ" in low) or ("upper" in low and "lower" in low):
        return "upper_lower"
    if "бро" in low or "сплит по групп" in low or "по мышечн" in low or "класс" in low:
        return "bro_split"
    return None


# Что атлет называет словами -> группа анкеты (см. core.balance.USER_GROUPS)
MUSCLE_KEYWORDS = [
    ("chest", r"груд\w*|пекторал\w*"),
    ("back", r"спин\w*|широчайш\w*|лопатк\w*"),
    ("shoulders", r"плеч\w*|дельт\w*"),
    ("legs", r"\bног\w*|квадр\w*|ягодиц\w*|бедр\w*|ляжк\w*|икр\w*"),
    ("arms", r"\bрук\w*|бицепс\w*|трицепс\w*|предплеч\w*"),
    ("core", r"пресс\w*|\bкор\b|живот\w*"),
]
MUSCLE_NEGATION_RE = re.compile(r"\bне\b|\bбез\b|исключ|убер|убра|пропуст|нельзя|надоел")
NO_MUSCLE_PREFS_RE = re.compile(
    r"без предпочт|нет|любые|не важно|все равно|на твой выбор|на твое усмотрен|сбалансир|не знаю|равномерн|\bвсе\b"
)


def parse_muscle_prefs(text: str) -> Optional[dict]:
    """
    Пожелания по группам мышц: {"focus": [...], "skip": [...]} (оба списка пустые — «без предпочтений»),
    None — ничего не поняли. Группа с отрицанием («ноги не люблю», «без рук») попадает в skip, остальные в focus.
    """
    low = _norm(text)
    # «бицепс бедра» — это ноги, а не руки
    low = re.sub(r"бицепс\w*\s+бедр\w*", "бедро", low)

    focus: list = []
    skip: list = []
    for clause in re.split(r"[,;.!\n]|\s(?:но|а|зато)\s", low):
        parts = [clause]
        if MUSCLE_NEGATION_RE.search(clause):
            parts = re.split(r"\sи\s", clause)  # «упор на спину и ноги не хочу» — отрицание относится к ногам
        for part in parts:
            target = skip if MUSCLE_NEGATION_RE.search(part) else focus
            for group, pattern in MUSCLE_KEYWORDS:
                if re.search(pattern, part) and group not in target:
                    target.append(group)

    focus = [g for g in focus if g not in skip]
    if focus or skip:
        return {"focus": focus, "skip": skip}
    if NO_MUSCLE_PREFS_RE.search(low):
        return {"focus": [], "skip": []}
    return None


def parse_equipment(text: str) -> Optional[set]:
    """
    Возвращает набор тегов (может быть пустым — «нет инвентаря»)
    или None, если ввод не распознан.
    """
    low = _norm(text)

    # «Все, кроме 7, 9» (и «кроме 7, 9» без слова «все» — тоже значит «всё, кроме»)
    if "кроме" in low:
        before, after = low.split("кроме", 1)
        if not re.search(r"\d", before):
            return ALL_EQUIPMENT_TAGS - _numbers_to_tags(after)

    if re.search(r"\bвсе\b", low) and not re.search(r"\d", low):
        return set(ALL_EQUIPMENT_TAGS)

    if re.fullmatch(r"(?:нет|ничего|без инвентаря)[.!\s]*", low):
        return set()

    tags = _numbers_to_tags(low)
    return tags or None


# ======================================================================
# Основной диспетчер
# ======================================================================

def _step_new(user_id: int, draft: dict) -> Response:
    """1. ПРИВЕТСТВИЕ И СТАРТ"""
    _save(user_id, "STEP_GOAL", draft)
    msg = (
        "Привет, атлет! Я твой персональный AI-тренер по силовой подготовке. 🏋️‍♂️\n\n"
        "Я веду прогрессию нагрузок, слежу за объемами, рассчитываю рабочие веса "
        "и учитываю твои ограничения по суставам.\n\n"
        "Давай настроим твой профиль. Выбери свою главную цель:"
    )
    return msg, get_step_keyboard("STEP_GOAL", draft)


def _step_goal(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """2. ЦЕЛЬ"""
    goal = parse_goal(clean_text)
    if goal is None:
        return _reprompt(state, draft)

    draft["goal"] = goal
    _save(user_id, "STEP_STATS", draft)
    return STATS_PROMPT, None


def _step_stats(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """3. ЗАМЕРЫ (РОСТ, ВЕС, ВОЗРАСТ)"""
    stats = parse_stats(clean_text)
    if stats is None:
        return _reprompt(state, draft)

    draft.update(stats)
    draft["raw_stats"] = clean_text[:MAX_FREE_TEXT]
    _save(user_id, "STEP_EXPERIENCE", draft)
    msg = (
        f"Зафиксировал: {stats['age']} лет, рост {stats['height']:g} см, вес {stats['weight']:g} кг.\n\n"
        f"{EXPERIENCE_QUESTION}"
    )
    return msg, get_step_keyboard("STEP_EXPERIENCE", draft)


def _step_experience(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """3.1. ОПЫТ ТРЕНИРОВОК"""
    level = parse_experience(clean_text)
    if level is None:
        return _reprompt(state, draft)

    draft["training_exp"] = level
    draft["injuries"] = []

    if level == "beginner":
        _save(user_id, "STEP_INJURIES", draft)
        msg = f"Принял!\n\n{INJURIES_PROMPT}"
        return msg, get_step_keyboard("STEP_INJURIES", draft)

    _save(user_id, "STEP_BASE_LIFTS", draft)
    return f"Принял!\n\n{BASE_LIFTS_PROMPT}", None


def _step_base_lifts(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """3.2. БАЗОВЫЕ ПОКАЗАТЕЛИ (для не новичков)"""
    if len(clean_text) < MIN_BASE_LIFTS_LEN:
        return _reprompt(state, draft)

    if is_base_lifts_skip(clean_text):
        draft["base_lifts"] = {}
        draft["raw_base_lifts"] = "Атлет не знает текущие рабочие веса"
    else:
        lifts = parse_base_lifts(clean_text)
        draft["base_lifts"] = lifts
        draft["raw_base_lifts"] = clean_text[:MAX_FREE_TEXT]

    _save(user_id, "STEP_INJURIES", draft)
    msg = f"Рабочие веса записал!\n\n{INJURIES_PROMPT}"
    return msg, get_step_keyboard("STEP_INJURIES", draft)


def _step_injuries(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """4. ТРАВМЫ И СУСТАВЫ"""
    injuries = list(draft.get("injuries", []))

    if "здоровы" in low:
        draft["injuries"] = []
        draft["allow_axial"] = True
        _save(user_id, "STEP_OTHER_SPORTS", draft)
        return f"Отлично, никаких ограничений по технике!\n\n{OTHER_SPORTS_PROMPT}", None

    if "готово" in low or "продолжить" in low:
        draft["injuries"] = injuries
        # Осевая нагрузка запрещена при проблемах с поясницей (фикс: ключ мог отсутствовать)
        draft["allow_axial"] = "lower_back" not in injuries
        _save(user_id, "STEP_OTHER_SPORTS", draft)
        if injuries:
            head = "Травмы учтены при фильтрации упражнений!"
        else:
            head = "Хорошо, ограничений нет."
        return f"{head}\n\n{OTHER_SPORTS_PROMPT}", None

    # Выбор конкретных суставов
    recognized = False
    if "поясниц" in low or "спин" in low:
        recognized = True
        if "lower_back" not in injuries:
            injuries.append("lower_back")
    if "колен" in low:
        recognized = True
        if "knees" not in injuries:
            injuries.append("knees")
    if "плеч" in low:
        recognized = True
        if "shoulders" not in injuries:
            injuries.append("shoulders")
    if "локт" in low or "кист" in low:
        recognized = True
        for tag in ("elbows", "wrists"):
            if tag not in injuries:
                injuries.append(tag)

    if not recognized:
        return _reprompt(state, draft)

    draft["injuries"] = injuries
    draft["allow_axial"] = "lower_back" not in injuries
    _save(user_id, "STEP_INJURIES", draft)
    labels = ", ".join(JOINT_LABELS.get(j, j) for j in injuries)
    return (
        f"Отмечено: {labels}.\n"
        "Добавь еще или нажми «Готово (продолжить) ➡️»",
        get_step_keyboard("STEP_INJURIES", draft),
    )


def _step_other_sports(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """5. ДРУГИЕ НАГРУЗКИ И ДОБАВКИ (один вопрос)"""
    draft["other_sports"] = clean_text[:MAX_FREE_TEXT]
    _save(user_id, "STEP_LOCATION", draft)
    return (
        f"Принято, учту это при расчёте объёма!\n\n{LOCATION_PROMPT}",
        get_step_keyboard("STEP_LOCATION", draft),
    )


def _step_supplements(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """6. ДОБАВКИ (для анкет, начатых до объединения вопросов)"""
    draft["supplements"] = clean_text[:MAX_FREE_TEXT]
    _save(user_id, "STEP_LOCATION", draft)
    return LOCATION_PROMPT, get_step_keyboard("STEP_LOCATION", draft)


def _step_location(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """7. МЕСТО ТРЕНИРОВОК (одно или несколько)"""
    places = parse_locations(clean_text)
    if not places:
        return _reprompt(state, draft)

    draft["locations"] = places
    draft["location_type"] = places[0] if len(places) == 1 else locations.MIXED
    draft["location_equipment"] = {}
    draft["equipment_index"] = 0
    draft["equipment"] = ["bodyweight"]
    _save(user_id, "STEP_EQUIPMENT", draft)

    head = ""
    if len(places) > 1:
        names = ", ".join(locations.LOCATION_LABELS[loc].lower() for loc in places)
        head = (f"Понял, будешь тренироваться в нескольких местах: {names}. "
                "Инвентарь у них разный, поэтому спрошу про каждое место отдельно.\n\n")
    return head + equipment_prompt(places, 0), None


def _step_equipment(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """8. ЧЕК-ЛИСТ ОБОРУДОВАНИЯ (для каждого места)"""
    tags = parse_equipment(clean_text)
    if tags is None:
        return _reprompt(state, draft)

    places = draft_places(draft)
    index = min(int(draft.get("equipment_index") or 0), len(places) - 1)
    loc_equipment = dict(draft.get("location_equipment") or {})
    # Собственный вес доступен всегда; порядок детерминирован
    loc_equipment[places[index]] = ["bodyweight"] + sorted(tags)
    draft["location_equipment"] = loc_equipment

    if index + 1 < len(places):
        draft["equipment_index"] = index + 1
        _save(user_id, "STEP_EQUIPMENT", draft)
        saved_line = f"✅ {locations.label(places[index])}: сохранил (позиций из списка: {len(tags)})."
        return f"{saved_line}\n\n{equipment_prompt(places, index + 1)}", None

    # Общий инвентарь атлета — объединение по местам (по нему считаются диапазоны весов и т. п.)
    draft["equipment"] = ["bodyweight"] + sorted({t for tags_ in loc_equipment.values() for t in tags_} - {"bodyweight"})
    _save(user_id, "STEP_SCHEDULE", draft)
    if len(places) == 1:
        saved_line = f"✅ Инвентарь сохранен (позиций из списка: {len(tags)})."
    else:
        saved_line = f"✅ {locations.label(places[index])}: сохранил (позиций из списка: {len(tags)}). Инвентарь по всем местам записан."
    return f"{saved_line}\n\n{schedule_prompt(places)}", get_step_keyboard("STEP_SCHEDULE", draft)


def _step_schedule(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """8.1. РАСПИСАНИЕ: ДНИ НЕДЕЛИ + ДЛИТЕЛЬНОСТЬ (+ МЕСТО ПО ДНЯМ)"""
    places = draft_places(draft)
    schedule = parse_mixed_schedule(clean_text, places) if len(places) > 1 else parse_schedule(clean_text)
    if schedule is None:
        return _reprompt(state, draft)

    draft["training_days"] = schedule["days"]
    draft["session_minutes_by_day"] = {str(d): m for d, m in schedule["minutes_by_day"].items()}
    draft["session_ranges_by_day"] = {str(d): list(r) for d, r in (schedule.get("ranges_by_day") or {}).items()}
    draft["days_per_week"] = len(schedule["days"])
    avg_minutes = round(sum(schedule["minutes_by_day"].values()) / len(schedule["minutes_by_day"]))
    draft["session_minutes"] = avg_minutes

    ack = (
        f"Принял расписание: {format_schedule_short(schedule)}.\n"
        "🔔 Напомню вечером накануне и утром в день тренировки (отключить — /reminders_off)."
    )

    if len(places) == 1:
        _set_day_locations(draft, {d: places[0] for d in schedule["days"]})
        return _after_equipment_and_schedule(user_id, draft, ack)

    by_day = schedule.get("locations_by_day")
    if by_day:
        _set_day_locations(draft, by_day)
        return _after_equipment_and_schedule(user_id, draft, f"{ack}\n📍 {format_day_locations(by_day)}.")

    _save(user_id, "STEP_DAY_LOCATIONS", draft)
    return f"{ack}\n\n{day_locations_prompt(schedule['days'], places)}", get_step_keyboard("STEP_DAY_LOCATIONS", draft)


def _step_day_locations(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """8.1b. МЕСТО ПО ДНЯМ (если выбрано несколько мест)"""
    places = draft_places(draft)
    days = [int(d) for d in draft.get("training_days") or []]
    by_day = parse_day_locations(clean_text, days, places)
    if by_day is None:
        return _reprompt(state, draft)
    _set_day_locations(draft, by_day)
    ack = f"📍 Места по дням: {format_day_locations(by_day)}.\n({format_location_split(by_day)})"
    return _after_equipment_and_schedule(user_id, draft, ack)


def _step_weights_range(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """8.2. ДИАПАЗОН ВЕСОВ ГАНТЕЛЕЙ / БЛИНОВ (если есть)"""
    equip = set(draft.get("equipment") or [])
    weights_range = parse_weights_range(
        clean_text, need_dumbbells="dumbbells" in equip, need_barbell="barbell" in equip
    )
    if weights_range is None:
        return _reprompt(state, draft)

    draft["weights_range"] = weights_range
    draft["raw_weights_range"] = clean_text[:MAX_FREE_TEXT]
    ack = (
        "Ряд весов записал: программа и прогрессия будут строиться только из того, что у тебя реально есть."
        if weights_range else
        "Принял, считаю набор весов стандартным."
    )
    return _after_schedule(user_id, draft, ack)


def _step_edit_schedule(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """СМЕНА РАСПИСАНИЯ ПО КОМАНДЕ /schedule (анкета заново не проходится)"""
    if low in ("отмена", "/cancel", "cancel"):
        db.update_fsm_state(user_id, "ACTIVE", {})
        return "Ок, расписание не менял.", None
    places = locations.ordered(db.get_location_equipment(user_id))

    if state == "EDIT_SCHEDULE":
        schedule = parse_mixed_schedule(clean_text, places) if len(places) > 1 else parse_schedule(clean_text)
        if schedule is None:
            return _reprompt(state, draft)
        if len(places) > 1 and not schedule.get("locations_by_day"):
            # дни приняты, но где тренироваться в каждый из них — спросим отдельно (расписание пока не записываем)
            db.set_fsm(user_id, "EDIT_DAY_LOCATIONS", {
                "edit_days": schedule["days"],
                "edit_minutes": {str(d): m for d, m in schedule["minutes_by_day"].items()},
                "edit_ranges": {str(d): list(r) for d, r in (schedule.get("ranges_by_day") or {}).items()},
                "locations": places,
            })
            return day_locations_prompt(schedule["days"], places), get_step_keyboard("EDIT_DAY_LOCATIONS", {})
        by_day = schedule.get("locations_by_day")
    else:
        days = [int(d) for d in draft.get("edit_days") or []]
        by_day = parse_day_locations(clean_text, days, places)
        if by_day is None:
            return _reprompt(state, draft)
        schedule = {"days": days, "minutes_by_day": {int(k): int(v) for k, v in (draft.get("edit_minutes") or {}).items()}}
        if draft.get("edit_ranges"):
            schedule["ranges_by_day"] = {int(k): (int(v[0]), int(v[1])) for k, v in draft["edit_ranges"].items()}

    old = db.get_user_profile(user_id) or {}
    # Одно место — все дни там; места, в которых атлет бывает, закреплены анкетой
    if not by_day:
        by_day = {d: (places[0] if places else locations.primary_location(locations.locations_by_day(old))) for d in schedule["days"]}
    old_locations = locations.day_locations(old)
    db.save_schedule(user_id, schedule["days"], schedule["minutes_by_day"], by_day, schedule.get("ranges_by_day") or {})
    db.update_fsm_state(user_id, "ACTIVE", {})
    msg = f"✅ Расписание обновлено: {format_schedule_short(schedule)}.\n🔔 Напоминания придут по новым дням."
    if len(set(by_day.values())) > 1 or len(places) > 1:
        msg += f"\n📍 {format_day_locations(by_day)}."
    new_locations = [by_day[d] for d in sorted(by_day)]
    if old.get("days_per_week") and old["days_per_week"] != len(schedule["days"]):
        msg += "\nЧисло тренировок в неделю изменилось — чтобы программа это учла, пересобери её: /generate да"
    elif old_locations != new_locations and len(places) > 1:
        msg += "\nМеста тренировок по дням изменились — чтобы программа под них подстроилась, пересобери её: /generate да"
    return msg, None


def _step_split(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """8.3. ЖЕЛАЕМЫЙ СПЛИТ (только опытные)"""
    split = parse_split(clean_text)
    if split is None:
        return _reprompt(state, draft)

    draft["split_preference"] = split
    _save(user_id, "STEP_PROGRAM_CHOICE", draft)
    msg = f"Записал формат сплита: {SPLIT_LABELS[split]}.\n\n{PROGRAM_CHOICE_PROMPT}"
    return msg, get_step_keyboard("STEP_PROGRAM_CHOICE", draft)


def _step_program_choice(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """9. ВЫБОР: СВОЯ ПРОГРАММА ИЛИ AI-ГЕНЕРАЦИЯ"""
    # Сначала проверяем «с нуля» / «нет», иначе фразы вроде «нет своей программы» уйдут не туда
    wants_generate = bool(re.search(r"с нуля|состав|\bнет\b", low))
    wants_custom = bool(re.search(r"своя|свою|есть", low))

    if wants_generate:
        if draft.get("training_exp") != "beginner":
            # у новичка приоритетов нет — программа просто сбалансированная; остальных спрашиваем об упоре
            _save(user_id, "STEP_MUSCLE_PREFS", draft)
            return MUSCLE_PREFS_PROMPT, get_step_keyboard("STEP_MUSCLE_PREFS", draft)
        db.finish_onboarding(user_id, draft, draft.get("equipment", []))
        return ACTION_GENERATE_PROGRAM, None

    if wants_custom:
        _save(user_id, "WAIT_CUSTOM_PROGRAM", draft)
        return CUSTOM_PROGRAM_PROMPT, None

    return _reprompt(state, draft)


def _step_muscle_prefs(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """9.1. ПРЕДПОЧТЕНИЯ ПО ГРУППАМ МЫШЦ (не новички, перед генерацией)"""
    prefs = parse_muscle_prefs(clean_text)
    if prefs is None:
        return _reprompt(state, draft)

    draft["muscle_focus"] = prefs["focus"]
    draft["muscle_skip"] = prefs["skip"]
    draft["raw_muscle_prefs"] = clean_text[:MAX_FREE_TEXT] if (prefs["focus"] or prefs["skip"]) else None
    db.finish_onboarding(user_id, draft, draft.get("equipment", []))
    return ACTION_GENERATE_PROGRAM, None


def _step_custom_program(user_id: int, clean_text: str, low: str, draft: dict, state: str) -> Response:
    """10. ПАРСИНГ СВОЕЙ ПРОГРАММЫ"""
    if len(clean_text) < MIN_PROGRAM_LEN:
        return _reprompt(state, draft)

    draft["raw_program_text"] = clean_text
    db.finish_onboarding(user_id, draft, draft.get("equipment", []))
    return ACTION_PARSE_CUSTOM_PROGRAM, None


_STEP_HANDLERS = {
    "STEP_GOAL": _step_goal,
    "STEP_STATS": _step_stats,
    "STEP_EXPERIENCE": _step_experience,
    "STEP_BASE_LIFTS": _step_base_lifts,
    "STEP_INJURIES": _step_injuries,
    "STEP_OTHER_SPORTS": _step_other_sports,
    "STEP_SUPPLEMENTS": _step_supplements,
    "STEP_LOCATION": _step_location,
    "STEP_EQUIPMENT": _step_equipment,
    "STEP_SCHEDULE": _step_schedule,
    "STEP_DAY_LOCATIONS": _step_day_locations,
    "STEP_WEIGHTS_RANGE": _step_weights_range,
    "EDIT_SCHEDULE": _step_edit_schedule,
    "EDIT_DAY_LOCATIONS": _step_edit_schedule,
    "STEP_SPLIT": _step_split,
    "STEP_PROGRAM_CHOICE": _step_program_choice,
    "STEP_MUSCLE_PREFS": _step_muscle_prefs,
    "WAIT_CUSTOM_PROGRAM": _step_custom_program,
}


def _handle_step(user_id: int, text: str, user_data: dict) -> Response:
    """
    Основной диспетчер FSM (один шаг вперёд). Снаружи его вызывает handle_onboarding_step, которая добавляет «Назад».
    Принимает user_id, текст сообщения и текущую запись пользователя из БД.
    Возвращает: (текст_ответа, Keyboard | None)
    """
    state = user_data["fsm_state"]
    draft = dict(user_data.get("fsm_draft") or {})
    clean_text = (text or "").strip()
    low = _norm(clean_text)

    if state == "NEW":
        return _step_new(user_id, draft)

    # Анкета, начатая до объединения вопросов о частоте и длительности в один шаг
    if state in ("STEP_FREQUENCY", "STEP_SESSION_DURATION"):
        _save(user_id, "STEP_SCHEDULE", draft)
        return SCHEDULE_PROMPT, get_step_keyboard("STEP_SCHEDULE", draft)

    # Пустое сообщение (стикер, фото и т.п.) на любом шаге анкеты
    if not clean_text:
        return _reprompt(state, draft)

    handler = _STEP_HANDLERS.get(state)
    if handler is None:
        return _reprompt(state, draft)
    return handler(user_id, clean_text, low, draft, state)

# ======================================================================
# «Назад»: возврат к предыдущему шагу анкеты
# ======================================================================

HISTORY_KEY = "_history"     # в черновике: стопка пройденных шагов [{"state", "draft"}] — черновик на входе в шаг
HISTORY_LIMIT = 20
BACK_LABEL = "⬅️ Назад"
BACK_NOTE = "↩️ Вернулся на шаг назад — ответь заново."

# шаги, на которых есть кнопка «Назад» (на первом шаге возвращаться некуда)
BACK_STATES = (
    "STEP_STATS", "STEP_EXPERIENCE", "STEP_BASE_LIFTS", "STEP_INJURIES", "STEP_OTHER_SPORTS", "STEP_LOCATION",
    "STEP_EQUIPMENT", "STEP_SCHEDULE", "STEP_DAY_LOCATIONS", "STEP_WEIGHTS_RANGE", "STEP_SPLIT",
    "STEP_PROGRAM_CHOICE", "STEP_MUSCLE_PREFS", "WAIT_CUSTOM_PROGRAM",
)
_QUESTION_STATES = ("STEP_GOAL",) + BACK_STATES   # шаги, ответ на которые запоминаем в истории

# Предыдущий шаг для анкет, начатых до появления «Назад» (истории ещё нет): только однозначные переходы
_LINEAR_PREV = {
    "STEP_STATS": "STEP_GOAL", "STEP_EXPERIENCE": "STEP_STATS", "STEP_OTHER_SPORTS": "STEP_INJURIES",
    "STEP_LOCATION": "STEP_OTHER_SPORTS", "STEP_EQUIPMENT": "STEP_LOCATION", "STEP_SCHEDULE": "STEP_EQUIPMENT",
    "STEP_MUSCLE_PREFS": "STEP_PROGRAM_CHOICE", "WAIT_CUSTOM_PROGRAM": "STEP_PROGRAM_CHOICE",
}

_BACK_RE = re.compile(
    r"^(?:назад|вернуться(?: назад)?|вернись|шаг назад|на шаг назад|предыдущий (?:шаг|вопрос)|/back|back)$"
)


def is_back_request(text: str) -> bool:
    """«Назад», «⬅️ Назад», «/назад», «вернуться», «на шаг назад»."""
    low = _norm(re.sub(r"[^\w\s/]", " ", text or ""))   # эмодзи и знаки препинания не мешают: «⬅️ Назад» -> «назад»
    return bool(_BACK_RE.match(low))


def _with_back(kb: Optional[Keyboard], state: str) -> Optional[Keyboard]:
    """Добавляет кнопку «Назад» отдельной строкой (шагам без кнопок — клавиатуру из одной «Назад»)."""
    if state not in BACK_STATES:
        return kb
    rows = [list(row) for row in kb.rows] if kb else []
    if any(label == BACK_LABEL for row in rows for label, _ in row):
        return kb
    rows.append([(BACK_LABEL, Color.SECONDARY)])
    return Keyboard.build(rows, kb.one_time if kb else True)


def _step_prompt(state: str, draft: dict) -> str:
    """Вопрос шага — те же слова, что при обычном прохождении анкеты."""
    places = draft_places(draft)
    if state == "STEP_GOAL":
        return GOAL_QUESTION
    if state == "STEP_STATS":
        return STATS_PROMPT
    if state == "STEP_EXPERIENCE":
        return EXPERIENCE_QUESTION
    if state == "STEP_BASE_LIFTS":
        return BASE_LIFTS_PROMPT
    if state == "STEP_INJURIES":
        return INJURIES_PROMPT
    if state == "STEP_OTHER_SPORTS":
        return OTHER_SPORTS_PROMPT
    if state == "STEP_LOCATION":
        return LOCATION_PROMPT
    if state == "STEP_EQUIPMENT":
        return equipment_prompt(places, min(int(draft.get("equipment_index") or 0), len(places) - 1))
    if state == "STEP_SCHEDULE":
        return schedule_prompt(places)
    if state == "STEP_DAY_LOCATIONS":
        return day_locations_prompt([int(d) for d in draft.get("training_days") or []], places)
    if state == "STEP_WEIGHTS_RANGE":
        return weights_range_prompt(draft)
    if state == "STEP_SPLIT":
        return SPLIT_QUESTION
    if state == "STEP_PROGRAM_CHOICE":
        return PROGRAM_CHOICE_PROMPT
    if state == "STEP_MUSCLE_PREFS":
        return MUSCLE_PREFS_PROMPT
    return CUSTOM_PROGRAM_PROMPT   # WAIT_CUSTOM_PROGRAM


def _go_back(user_id: int, state: str, draft: dict) -> Response:
    """Возвращает на предыдущий шаг: ответ на него и всё, что было дальше, забывается, вопрос задаётся заново."""
    # Несколько мест: внутри вопросов об инвентаре «Назад» — к предыдущему месту
    if state == "STEP_EQUIPMENT" and int(draft.get("equipment_index") or 0) > 0:
        draft["equipment_index"] = int(draft["equipment_index"]) - 1
        _save(user_id, state, draft)
        return f"{BACK_NOTE}\n\n{_step_prompt(state, draft)}", _with_back(None, state)

    history = list(draft.get(HISTORY_KEY) or [])
    if history:
        entry = history.pop()
        prev, restored = entry["state"], dict(entry["draft"])
    elif state in _LINEAR_PREV:
        prev, restored = _LINEAR_PREV[state], {k: v for k, v in draft.items() if k != HISTORY_KEY}
    else:
        return (
            "Отсюда вернуться на шаг назад не получится. Ответь на вопрос или начни анкету заново: /reset.",
            _with_back(get_step_keyboard(state, draft), state),
        )

    if prev == "STEP_INJURIES":
        restored["injuries"] = []   # выбор суставов — заново, а не дописывать к прежнему
    restored[HISTORY_KEY] = history
    db.set_fsm(user_id, prev, restored)
    return f"{BACK_NOTE}\n\n{_step_prompt(prev, restored)}", _with_back(get_step_keyboard(prev, restored), prev)


def handle_onboarding_step(user_id: int, text: str, user_data: dict) -> Response:
    """
    Диспетчер анкеты: один шаг вперёд (_handle_step) или «Назад».
    Помнит пройденные шаги в черновике и добавляет кнопку «Назад» к вопросам.
    Возвращает: (текст_ответа, Keyboard | None)
    """
    state = user_data["fsm_state"]
    draft = dict(user_data.get("fsm_draft") or {})

    if is_back_request(text):
        if state == "STEP_GOAL":
            return "Это первый вопрос — возвращаться некуда. Выбери цель 👇", get_step_keyboard(state, draft)
        if state in BACK_STATES:
            return _go_back(user_id, state, draft)

    response = _handle_step(user_id, text, user_data)

    after = db.get_or_create_user(user_id)
    new_state = after["fsm_state"]
    if state in _QUESTION_STATES and new_state != state and new_state in BACK_STATES:
        history = list((after.get("fsm_draft") or {}).get(HISTORY_KEY) or [])
        history.append({"state": state, "draft": {k: v for k, v in draft.items() if k != HISTORY_KEY}})
        db.update_fsm_state(user_id, new_state, {HISTORY_KEY: history[-HISTORY_LIMIT:]})

    message, keyboard = response
    return message, _with_back(keyboard, new_state)


# ======================================================================
# Конец анкеты: что я записал
# ======================================================================

def completion_summary(profile: Optional[dict]) -> str:
    """Короткая сводка ответов анкеты перед составлением программы: человек видит, что понял бот, и конец анкеты очевиден."""
    from core import prompt   # здесь: prompt тянет много лишнего, а сводка нужна один раз в конце

    profile = profile or {}
    lines = ["📋 Анкета заполнена. Вот что я записал:"]
    if profile.get("goal"):
        lines.append(f"• Цель: {prompt.GOAL_LABELS.get(profile['goal'], profile['goal'])}")
    body = [prompt.SEX_LABELS.get(profile.get("sex"), "")]
    if profile.get("age"):
        body.append(f"{profile['age']} лет")
    if profile.get("height"):
        body.append(f"{profile['height']:g} см")
    if profile.get("weight"):
        body.append(f"{profile['weight']:g} кг")
    body = [b for b in body if b]
    if body:
        lines.append(f"• Параметры: {', '.join(body)}")
    if profile.get("training_exp"):
        lines.append(f"• Опыт: {prompt.EXPERIENCE_LABELS.get(profile['training_exp'], profile['training_exp'])}")
    injuries = [JOINT_LABELS.get(j, j) for j in profile.get("injuries") or []]
    lines.append(f"• Проблемные суставы: {', '.join(injuries) if injuries else 'нет'}")
    days = sorted(profile.get("training_days") or [])
    if days:
        schedule = {"days": days, "minutes_by_day": {d: (profile.get("session_minutes_by_day") or {}).get(d)
                                                      or profile.get("session_minutes") or DEFAULT_SESSION_MINUTES for d in days},
                    "ranges_by_day": profile.get("session_ranges_by_day") or {}}
        lines.append(f"• Тренировки: {format_schedule_short(schedule)}")
    elif profile.get("days_per_week"):
        lines.append(f"• Тренировки: {profile['days_per_week']} дн. в неделю")
    places = []
    for loc in locations.day_locations(profile) if days else [profile.get("location_type")]:
        name = locations.label(loc, emoji=False)
        if name and name not in places:
            places.append(name)
    if places:
        lines.append(f"• Где: {', '.join(places)}")
    return "\n".join(lines)
