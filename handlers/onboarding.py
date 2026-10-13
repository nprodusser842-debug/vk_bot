# onboarding.py
"""
Машина состояний (FSM) онбординга новых атлетов ВКонтакте.
Собирает анамнез, инвентарь (с учетом нестандартных залов)
и маршрутизирует между загрузкой своей программы и составлением новой.
"""

import re
from typing import Optional, Tuple

from vk_api.keyboard import VkKeyboard, VkKeyboardColor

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

MAX_FREE_TEXT = 500
MIN_PROGRAM_LEN = 20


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


def build_keyboard(buttons: list, one_time: bool = True) -> str:
    """Генерирует клавиатуру VK из списка строк/кнопок."""
    kb = VkKeyboard(one_time=one_time)
    for i, row in enumerate(buttons):
        if i > 0:
            kb.add_line()
        for label, color in row:
            kb.add_button(label, color=color)
    return kb.get_keyboard()


def get_step_keyboard(state: str, draft: dict) -> Optional[str]:
    """Возвращает клавиатуру под конкретный шаг анкеты."""
    if state == "STEP_GOAL":
        return build_keyboard([
            [("Набор массы (гипертрофия)", VkKeyboardColor.PRIMARY)],
            [("Сила (пауэрлифтинг)", VkKeyboardColor.PRIMARY)],
            [("Сброс веса / Рельеф", VkKeyboardColor.PRIMARY)],
            [("Поддержание формы / ОФП", VkKeyboardColor.SECONDARY)],
        ])

    if state == "STEP_EXPERIENCE":
        return build_keyboard([
            [("Новичок (до 6 месяцев)", VkKeyboardColor.PRIMARY)],
            [("Средний (от 6 месяцев до 2 лет)", VkKeyboardColor.PRIMARY)],
            [("Опытный (больше 2 лет)", VkKeyboardColor.PRIMARY)],
        ])

    if state == "STEP_INJURIES":
        return build_keyboard([
            [("Все суставы здоровы ✅", VkKeyboardColor.POSITIVE)],
            [("Колени", VkKeyboardColor.NEGATIVE), ("Поясница", VkKeyboardColor.NEGATIVE)],
            [("Плечи", VkKeyboardColor.NEGATIVE), ("Локти / Кисти", VkKeyboardColor.NEGATIVE)],
            [("Готово (продолжить) ➡️", VkKeyboardColor.PRIMARY)],
        ])

    if state == "STEP_LOCATION":
        return build_keyboard([
            [("Тренажерный зал 🏋️", VkKeyboardColor.PRIMARY)],
            [("Дома 🏠", VkKeyboardColor.SECONDARY)],
            [("Уличная площадка / Турники 🌳", VkKeyboardColor.SECONDARY)],
        ])

    if state == "STEP_PROGRAM_CHOICE":
        return build_keyboard([
            [("У меня есть своя программа 📋", VkKeyboardColor.PRIMARY)],
            [("Составить мне с нуля 🤖", VkKeyboardColor.POSITIVE)],
        ])

    return None


# Подсказки при непонятном вводе: что именно ждём на текущем шаге
REPROMPTS = {
    "STEP_GOAL": "Не распознал цель. Выбери вариант кнопкой ниже 👇",
    "STEP_STATS": (
        "Не смог разобрать параметры. Напиши пол, возраст, рост и вес с единицами, например:\n"
        "«Мужской, 27 лет, 182 см, 84 кг»"
    ),
    "STEP_EXPERIENCE": "Выбери свой опыт тренировок кнопкой ниже 👇",
    "STEP_INJURIES": "Нажми на кнопку сустава, «Все суставы здоровы ✅» или «Готово (продолжить) ➡️».",
    "STEP_OTHER_SPORTS": "Напиши текстом, какие ещё нагрузки у тебя есть, или «Нет».",
    "STEP_SUPPLEMENTS": "Напиши текстом, что принимаешь, или «Нет».",
    "STEP_LOCATION": "Выбери место тренировок кнопкой ниже 👇",
    "STEP_EQUIPMENT": (
        "Не нашёл в сообщении номеров из списка. Пришли номера через пробел или запятую "
        "(можно диапазоном: 1-5), «Все», «Все, кроме 7, 9» или «Нет», если инвентаря нет."
    ),
    "STEP_PROGRAM_CHOICE": "Выбери вариант кнопкой ниже 👇",
    "WAIT_CUSTOM_PROGRAM": (
        "Сообщение слишком короткое для программы. Пришли упражнения, подходы и веса "
        "одним сообщением (как в примере выше)."
    ),
}


def _reprompt(state: str, draft: dict) -> Response:
    msg = REPROMPTS.get(state, "Не совсем понял ответ. Пожалуйста, воспользуйся кнопками.")
    return msg, get_step_keyboard(state, draft)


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

def handle_onboarding_step(user_id: int, text: str, user_data: dict) -> Response:
    """
    Основной диспетчер FSM.
    Принимает user_id, текст сообщения и текущую запись пользователя из БД.
    Возвращает: (текст_ответа, vk_keyboard_json | None)
    """
    state = user_data["fsm_state"]
    draft = dict(user_data.get("fsm_draft") or {})
    clean_text = (text or "").strip()
    low = _norm(clean_text)

    # ---------------- 1. ПРИВЕТСТВИЕ И СТАРТ ----------------
    if state == "NEW":
        _save(user_id, "STEP_GOAL", draft)
        msg = (
            "Привет, атлет! Я твой персональный AI-тренер по силовой подготовке. 🏋️‍♂️\n\n"
            "Я веду прогрессию нагрузок, слежу за объемами, рассчитываю рабочие веса "
            "и учитываю твои ограничения по суставам.\n\n"
            "Давай настроим твой профиль. Выбери свою главную цель:"
        )
        return msg, get_step_keyboard("STEP_GOAL", draft)

    # Пустое сообщение (стикер, фото и т.п.) на любом шаге анкеты
    if not clean_text:
        return _reprompt(state, draft)

    # ---------------- 2. ЦЕЛЬ ----------------
    if state == "STEP_GOAL":
        goal = parse_goal(clean_text)
        if goal is None:
            return _reprompt(state, draft)

        draft["goal"] = goal
        _save(user_id, "STEP_STATS", draft)
        msg = (
            "Отлично! Теперь укажи твои физические параметры в одном сообщении:\n\n"
            "👉 Пол, Возраст, Рост (см) и текущий Вес (кг).\n"
            "Пример: «Мужской, 27 лет, 182 см, 84 кг»"
        )
        return msg, None

    # ---------------- 3. ЗАМЕРЫ (РОСТ, ВЕС, ВОЗРАСТ) ----------------
    if state == "STEP_STATS":
        stats = parse_stats(clean_text)
        if stats is None:
            return _reprompt(state, draft)

        draft.update(stats)
        draft["raw_stats"] = clean_text[:MAX_FREE_TEXT]
        _save(user_id, "STEP_EXPERIENCE", draft)
        msg = (
            f"Зафиксировал: {stats['age']} лет, рост {stats['height']:g} см, вес {stats['weight']:g} кг.\n\n"
            "🏋️ Какой у тебя опыт силовых тренировок? От этого зависит, какую программу и нагрузку я составлю."
        )
        return msg, get_step_keyboard("STEP_EXPERIENCE", draft)

    # ---------------- 3.1. ОПЫТ ТРЕНИРОВОК ----------------
    if state == "STEP_EXPERIENCE":
        level = parse_experience(clean_text)
        if level is None:
            return _reprompt(state, draft)

        draft["training_exp"] = level
        draft["injuries"] = []
        _save(user_id, "STEP_INJURIES", draft)
        msg = (
            "Принял!\n\n"
            "⚠️ Теперь важнейший вопрос о здоровье суставов и позвоночника:\n"
            "Есть ли старые травмы или боли в суставах?\n"
            "Нажимай на кнопки суставов, которые беспокоят, или нажми «Все суставы здоровы ✅».\n"
            "Если есть острая боль или диагноз — сначала лучше обратиться к врачу."
        )
        return msg, get_step_keyboard("STEP_INJURIES", draft)

    # ---------------- 4. ТРАВМЫ И СУСТАВЫ ----------------
    if state == "STEP_INJURIES":
        injuries = list(draft.get("injuries", []))

        if "здоровы" in low:
            draft["injuries"] = []
            draft["allow_axial"] = True
            _save(user_id, "STEP_OTHER_SPORTS", draft)
            msg = (
                "Отлично, никаких ограничений по технике!\n\n"
                "🏃‍♂️ Занимаешься ли ты другими видами спорта или имеешь тяжелую работу?\n"
                "(Например: бег 2 раза в неделю, борьба, футбол, работа на ногах весь день).\n"
                "Если других нагрузок нет, просто напиши «Нет»."
            )
            return msg, None

        if "готово" in low or "продолжить" in low:
            draft["injuries"] = injuries
            # Осевая нагрузка запрещена при проблемах с поясницей (фикс: ключ мог отсутствовать)
            draft["allow_axial"] = "lower_back" not in injuries
            _save(user_id, "STEP_OTHER_SPORTS", draft)
            if injuries:
                head = "Травмы учтены при фильтрации упражнений!"
            else:
                head = "Хорошо, ограничений нет."
            msg = (
                f"{head}\n\n"
                "🏃‍♂️ Занимаешься ли ты другими видами спорта или имеешь тяжелую физическую работу?\n"
                "Если других нагрузок нет, напиши «Нет»."
            )
            return msg, None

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

    # ---------------- 5. ДРУГОЙ СПОРТ ----------------
    if state == "STEP_OTHER_SPORTS":
        draft["other_sports"] = clean_text[:MAX_FREE_TEXT]
        _save(user_id, "STEP_SUPPLEMENTS", draft)
        msg = (
            "Принято, учту это при расчете тренировочного объема!\n\n"
            "💊 Принимаешь ли какие-то добавки или спортпит?\n"
            "(Креатин, протеин, витамины, предтрены, терапия/фарма).\n"
            "Если ничего не принимаешь, напиши «Нет»."
        )
        return msg, None

    # ---------------- 6. ДОБАВКИ ----------------
    if state == "STEP_SUPPLEMENTS":
        draft["supplements"] = clean_text[:MAX_FREE_TEXT]
        _save(user_id, "STEP_LOCATION", draft)
        return "Где ты планируешь тренироваться чаще всего?", get_step_keyboard("STEP_LOCATION", draft)

    # ---------------- 7. ФОРМАТ ЛОКАЦИИ ----------------
    if state == "STEP_LOCATION":
        if "зал" in low or "тренажер" in low:
            loc = "gym"
        elif "дом" in low:
            loc = "home"
        elif "улиц" in low or "турник" in low or "площадк" in low:
            loc = "street"
        else:
            return _reprompt(state, draft)

        draft["location_type"] = loc
        draft["equipment"] = ["bodyweight"]
        _save(user_id, "STEP_EQUIPMENT", draft)

        catalog_lines = [f"{k}. {v[0]}" for k, v in EQUIPMENT_CATALOG.items()]
        msg = (
            "⚠️ Важнейший пункт: залы и домашние условия бывают совершенно разными!\n"
            "Не надейся на 'стандарт'. Отметь, какое оборудование ТОЧНО есть у тебя в доступе.\n\n"
            "Отправь номера позиций через пробел или запятую (например: 1, 2, 3, 5, 8, 9, 11 "
            "или диапазоном: 1-5):\n\n"
            + "\n".join(catalog_lines) +
            "\n\nЕсли есть ВСЁ из списка — напиши «Все», если почти всё — «Все, кроме 7, 9». "
            "Если инвентаря нет — «Нет»."
        )
        return msg, None

    # ---------------- 8. ЧЕК-ЛИСТ ОБОРУДОВАНИЯ ----------------
    if state == "STEP_EQUIPMENT":
        tags = parse_equipment(clean_text)
        if tags is None:
            return _reprompt(state, draft)

        # Собственный вес доступен всегда; порядок детерминирован
        draft["equipment"] = ["bodyweight"] + sorted(tags)
        _save(user_id, "STEP_PROGRAM_CHOICE", draft)

        msg = (
            f"✅ Инвентарь сохранен (позиций из списка: {len(tags)}).\n\n"
            "Финальный шаг: как мы поступим с программой тренировок?\n\n"
            "1️⃣ «У меня есть своя программа 📋» — ты пришлешь свои упражнения, подходы и веса, "
            "а я начну вести тебя по ним и планировать веса.\n"
            "2️⃣ «Составить мне с нуля 🤖» — я подберу безопасный сплит под твои цели и инвентарь."
        )
        return msg, get_step_keyboard("STEP_PROGRAM_CHOICE", draft)

    # ---------------- 9. ВЫБОР: СВОЯ ПРОГРАММА ИЛИ AI-ГЕНЕРАЦИЯ ----------------
    if state == "STEP_PROGRAM_CHOICE":
        # Сначала проверяем «с нуля» / «нет», иначе фразы вроде «нет своей программы» уйдут не туда
        wants_generate = bool(re.search(r"с нуля|состав|\bнет\b", low))
        wants_custom = bool(re.search(r"своя|свою|есть", low))

        if wants_generate:
            db.finish_onboarding(user_id, draft, draft.get("equipment", []))
            return ACTION_GENERATE_PROGRAM, None

        if wants_custom:
            _save(user_id, "WAIT_CUSTOM_PROGRAM", draft)
            msg = (
                "Отлично! Пришли свою программу одним сообщением.\n\n"
                "Формат может быть любым понятным, например:\n"
                "День 1:\n"
                "- Жим штанги лежа: 3х8 (80 кг)\n"
                "- Тяга верхнего блока: 3х10 (60 кг)\n"
                "- Разводка гантелей: 3х12 (10 кг)\n\n"
                "День 2:\n"
                "- Присед: 3х8 (90 кг)..."
            )
            return msg, None

        return _reprompt(state, draft)

    # ---------------- 10. ПАРСИНГ СВОЕЙ ПРОГРАММЫ ----------------
    if state == "WAIT_CUSTOM_PROGRAM":
        if len(clean_text) < MIN_PROGRAM_LEN:
            return _reprompt(state, draft)

        draft["raw_program_text"] = clean_text
        db.finish_onboarding(user_id, draft, draft.get("equipment", []))
        return ACTION_PARSE_CUSTOM_PROGRAM, None

    return _reprompt(state, draft)