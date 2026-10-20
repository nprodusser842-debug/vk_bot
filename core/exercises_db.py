"""
exercises_db.py — База упражнений с требованиями к инвентарю,
паттернами движений, осевой нагрузкой и безопасными альтернативами.

Договорённости по полям:
  equipment    — ВСЁ оборудование, необходимое для упражнения. "bodyweight" — псевдо-инвентарь,
                 он считается доступным всегда и может сочетаться с другим оборудованием.
  axial_load   — True, если упражнение даёт существенную компрессию/нагрузку на позвоночник
                 (отсекается флагом allow_axial=False, например при болях в пояснице).
  joint_stress — суставы/зоны, которые упражнение заметно нагружает (отсекается по injuries).
  variant_group — (необязательно) общий ключ упражнений-вариантов одного движения (прямой/Z-гриф, прямая/канатная
                 рукоять). Это РАЗНЫЕ упражнения: у каждого свои вес и прогрессия, вариант всегда указан в названии.
  alternatives — id других упражнений из этой же библиотеки (целостность проверяется
                 при импорте функцией validate_library()).
"""

from typing import Dict, Iterable, List, Optional

from core import locations

# Допустимые значения для joint_stress / injuries
KNOWN_JOINTS = {"shoulders", "wrists", "elbows", "knees", "lower_back"}

PATTERN_LABELS = {
    "horizontal_push": "Горизонтальный жим (грудь / трицепс)",
    "vertical_push": "Вертикальный жим (плечи)",
    "isolation_delts": "Дельты (изоляция)",
    "vertical_pull": "Вертикальная тяга (широчайшие)",
    "horizontal_pull": "Горизонтальная тяга (толщина спины)",
    "knee_dominant": "Ноги: квадрицепс / приседания",
    "hip_dominant": "Ноги: бицепс бедра / ягодицы",
    "isolation_arms": "Руки (изоляция)",
    "core": "Пресс / кор",
}

EXERCISE_LIBRARY = [
    # ==================== 1. ГОРИЗОНТАЛЬНЫЙ ЖИМ (ГРУДЬ / ПЕРЕДНЯЯ ДЕЛЬТА / ТРИЦЕПС) ====================
    {
        "id": "bench_press_barbell",
        "name": "Жим штанги лёжа на горизонтальной скамье",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь",
        "equipment": ["barbell", "flat_bench"],
        "axial_load": False,
        "joint_stress": ["shoulders", "wrists"],
        "alternatives": ["bench_press_dumbbells", "pushups_weighted", "chest_press_machine"],
    },
    {
        "id": "incline_barbell_press",
        "name": "Жим штанги на наклонной скамье (30-45°)",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь (верхняя часть)",
        "equipment": ["barbell", "incline_bench"],
        "axial_load": False,
        "joint_stress": ["shoulders", "wrists"],
        "alternatives": ["incline_dumbbell_press", "pushups_feet_elevated", "low_to_high_cable_fly"],
    },
    {
        "id": "incline_dumbbell_press",
        "name": "Жим гантелей на наклонной скамье (30-45°)",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь (верхняя часть)",
        "equipment": ["dumbbells", "incline_bench"],
        "axial_load": False,
        "joint_stress": ["shoulders"],
        "alternatives": ["incline_barbell_press", "pushups_feet_elevated", "low_to_high_cable_fly"],
    },
    {
        "id": "bench_press_dumbbells",
        "name": "Жим гантелей лёжа на скамье",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь",
        "equipment": ["dumbbells", "flat_bench"],
        "axial_load": False,
        "joint_stress": [],  # Мягче для плеч за счёт естественного вращения кистей
        "alternatives": ["bench_press_barbell", "pushups_floor", "chest_press_machine"],
    },
    {
        "id": "dips_chest",
        "name": "Отжимания на брусьях (с наклоном вперёд)",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь / Трицепс",
        "equipment": ["dip_bars"],
        "axial_load": False,
        "joint_stress": ["shoulders", "elbows"],
        "alternatives": ["bench_press_dumbbells", "pushups_weighted"],
    },
    {
        "id": "pushups_floor",
        "name": "Отжимания от пола",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь",
        "equipment": ["bodyweight"],
        "axial_load": False,
        "joint_stress": ["wrists"],
        "alternatives": ["pushups_weighted", "bench_press_dumbbells", "bench_press_barbell"],
    },
    {
        "id": "pushups_weighted",
        "name": "Отжимания от пола с отягощением (рюкзак / блин на спине / резина)",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь",
        "equipment": ["bodyweight"],
        "axial_load": False,
        "joint_stress": ["wrists", "shoulders"],
        "alternatives": ["pushups_floor", "bench_press_dumbbells", "chest_press_machine"],
    },
    {
        "id": "pushups_feet_elevated",
        "name": "Отжимания с ногами на скамье",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь (верхняя часть)",
        "equipment": ["flat_bench"],
        "axial_load": False,
        "joint_stress": ["wrists", "shoulders"],
        "alternatives": ["incline_dumbbell_press", "pushups_floor"],
    },
    {
        "id": "chest_press_machine",
        "name": "Жим в тренажёре на грудь (Хаммер или блочный)",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь",
        "equipment": ["chest_machine"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["bench_press_dumbbells", "bench_press_barbell"],
    },
    {
        "id": "low_to_high_cable_fly",
        "name": "Сведение рук в кроссовере снизу вверх (на верх груди)",
        "pattern": "horizontal_push",
        "muscle_group": "Грудь (верхняя часть, изоляция)",
        "equipment": ["cable_crossover"],
        "axial_load": False,
        "joint_stress": ["shoulders"],
        "alternatives": ["incline_dumbbell_press", "pushups_feet_elevated"],
    },

    # ==================== 2. ВЕРТИКАЛЬНЫЙ ЖИМ (ПЛЕЧИ) ====================
    {
        "id": "overhead_press_barbell",
        "name": "Армейский жим штанги стоя",
        "pattern": "vertical_push",
        "muscle_group": "Плечи",
        "equipment": ["barbell"],
        "axial_load": True,  # Высокая нагрузка на позвоночник!
        "joint_stress": ["lower_back", "shoulders"],
        "alternatives": ["seated_dumbbell_press", "shoulder_press_machine"],
    },
    {
        "id": "seated_dumbbell_press",
        "name": "Жим гантелей сидя с упором в скамью",
        "pattern": "vertical_push",
        "muscle_group": "Плечи",
        "equipment": ["dumbbells", "incline_bench"],
        "axial_load": False,  # Безопасно для поясницы благодаря упору
        "joint_stress": ["shoulders"],
        "alternatives": ["overhead_press_barbell", "shoulder_press_machine", "pike_pushups"],
    },
    {
        "id": "shoulder_press_machine",
        "name": "Жим от плеч в тренажёре",
        "pattern": "vertical_push",
        "muscle_group": "Плечи",
        "equipment": ["shoulder_press_machine"],
        "axial_load": False,
        "joint_stress": ["shoulders"],
        "alternatives": ["seated_dumbbell_press", "pike_pushups"],
    },
    {
        "id": "pike_pushups",
        "name": "Отжимания «щучкой» (пайк-отжимания)",
        "pattern": "vertical_push",
        "muscle_group": "Плечи",
        "equipment": ["bodyweight"],
        "axial_load": False,
        "joint_stress": ["shoulders", "wrists"],
        "alternatives": ["seated_dumbbell_press", "shoulder_press_machine"],
    },
    {
        "id": "lateral_raises_dumbbells",
        "name": "Разведения гантелей в стороны (махи)",
        "pattern": "isolation_delts",
        "muscle_group": "Средняя дельта",
        "equipment": ["dumbbells"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["lateral_raises_cable", "lateral_raises_resistance_band"],
    },
    {
        "id": "lateral_raises_cable",
        "name": "Разведения рук в стороны на нижнем блоке кроссовера",
        "pattern": "isolation_delts",
        "muscle_group": "Средняя дельта",
        "equipment": ["cable_crossover"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["lateral_raises_dumbbells", "lateral_raises_resistance_band"],
    },
    {
        "id": "lateral_raises_resistance_band",
        "name": "Разведения рук в стороны с резиновой петлёй",
        "pattern": "isolation_delts",
        "muscle_group": "Средняя дельта",
        "equipment": ["resistance_band"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["lateral_raises_dumbbells", "lateral_raises_cable"],
    },
    {
        "id": "rear_delt_cable_fly",
        "name": "Разведения в кроссовере на заднюю дельту",
        "pattern": "isolation_delts",
        "muscle_group": "Задняя дельта",
        "equipment": ["cable_crossover"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["rear_delt_dumbbell_fly", "face_pull_cable"],
    },
    {
        "id": "rear_delt_dumbbell_fly",
        "name": "Разведения гантелей в наклоне на заднюю дельту",
        "pattern": "isolation_delts",
        "muscle_group": "Задняя дельта",
        "equipment": ["dumbbells"],
        "axial_load": False,
        "joint_stress": ["lower_back"],  # Наклон корпуса статически нагружает поясницу
        "alternatives": ["rear_delt_cable_fly", "face_pull_cable"],
    },
    {
        "id": "face_pull_cable",
        "name": "Тяга каната к лицу на блоке (Face pull)",
        "pattern": "isolation_delts",
        "muscle_group": "Задняя дельта / Ротаторы",
        "equipment": ["cable_crossover"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["rear_delt_cable_fly", "rear_delt_dumbbell_fly"],
    },

    # ==================== 3. ВЕРТИКАЛЬНАЯ ТЯГА (ШИРОЧАЙШИЕ СПИНЫ) ====================
    {
        "id": "lat_pulldown",
        "name": "Тяга верхнего блока к груди",
        "pattern": "vertical_pull",
        "muscle_group": "Спина (широчайшие)",
        "equipment": ["lat_pulldown_machine"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["pullups", "lat_pulldown_band"],
    },
    {
        "id": "lat_pulldown_band",
        "name": "Тяга резины от турника к груди (имитация верхнего блока)",
        "pattern": "vertical_pull",
        "muscle_group": "Спина (широчайшие)",
        "equipment": ["resistance_band", "pullup_bar"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["lat_pulldown", "pullups"],
    },
    {
        "id": "pullups",
        "name": "Подтягивания на турнике (своим весом или с отягощением)",
        "pattern": "vertical_pull",
        "muscle_group": "Спина (широчайшие)",
        "equipment": ["pullup_bar"],
        "axial_load": False,
        "joint_stress": ["shoulders", "elbows"],
        "alternatives": ["lat_pulldown", "lat_pulldown_band", "inverted_rows"],
    },

    # ==================== 4. ГОРИЗОНТАЛЬНАЯ ТЯГА (ТОЛЩИНА СПИНЫ) ====================
    {
        "id": "seated_cable_row",
        "name": "Горизонтальная тяга блока к поясу сидя",
        "pattern": "horizontal_pull",
        "muscle_group": "Спина (середина / ромбовидные)",
        "equipment": ["seated_cable_row_machine"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["dumbbell_row_bench", "t_bar_row_supported", "chest_supported_row"],
    },
    {
        "id": "barbell_row",
        "name": "Тяга штанги в наклоне к поясу",
        "pattern": "horizontal_pull",
        "muscle_group": "Спина",
        "equipment": ["barbell"],
        "axial_load": True,  # Нагрузка на поясницу в наклоне
        "joint_stress": ["lower_back"],
        "alternatives": ["dumbbell_row_bench", "seated_cable_row", "chest_supported_row"],
    },
    {
        "id": "dumbbell_row_bench",
        "name": "Тяга гантели к поясу одной рукой с упором о скамью",
        "pattern": "horizontal_pull",
        "muscle_group": "Спина",
        "equipment": ["dumbbells", "flat_bench"],
        "axial_load": False,  # Упор снимает нагрузку со спины
        "joint_stress": [],
        "alternatives": ["seated_cable_row", "chest_supported_row", "barbell_row"],
    },
    {
        "id": "chest_supported_row",
        "name": "Тяга гантелей лёжа грудью на наклонной скамье",
        "pattern": "horizontal_pull",
        "muscle_group": "Спина (середина / ромбовидные)",
        "equipment": ["dumbbells", "incline_bench"],
        "axial_load": False,  # Грудь на опоре — поясница разгружена
        "joint_stress": [],
        "alternatives": ["dumbbell_row_bench", "seated_cable_row", "t_bar_row_supported"],
    },
    {
        "id": "t_bar_row_supported",
        "name": "Тяга в Т-грифе / рычажном тренажёре с упором грудью",
        "pattern": "horizontal_pull",
        "muscle_group": "Спина",
        "equipment": ["t_bar_machine"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["seated_cable_row", "chest_supported_row"],
    },
    {
        "id": "inverted_rows",
        "name": "Австралийские подтягивания (тяга к низкой штанге)",
        "pattern": "horizontal_pull",
        "muscle_group": "Спина",
        "equipment": ["barbell", "squat_rack"],
        "axial_load": False,
        "joint_stress": ["shoulders", "elbows"],
        "alternatives": ["pullups", "dumbbell_row_bench"],
    },

    # ==================== 5. КОЛЕННО-ДОМИНАНТНЫЕ (КВАДРИЦЕПС / НОГИ) ====================
    {
        "id": "back_squat",
        "name": "Присед со штангой на спине",
        "pattern": "knee_dominant",
        "muscle_group": "Квадрицепсы / Ягодицы",
        "equipment": ["barbell", "squat_rack"],
        "axial_load": True,  # Высокая компрессия позвоночника
        "joint_stress": ["lower_back", "knees"],
        "alternatives": ["leg_press", "hack_squat", "goblet_squat", "bulgarian_split_squat", "sumo_squat_barbell"],
    },
    {
        "id": "sumo_squat_barbell",
        "name": "Присед сумо со штангой (широкая стойка)",
        "pattern": "knee_dominant",
        "muscle_group": "Квадрицепсы / Ягодицы / Приводящие",
        "equipment": ["barbell", "squat_rack"],
        "axial_load": True,
        "joint_stress": ["lower_back", "knees"],
        "alternatives": ["back_squat", "sumo_squat_dumbbell", "leg_press", "goblet_squat"],
    },
    {
        "id": "sumo_squat_dumbbell",
        "name": "Присед сумо с гантелью (широкая стойка)",
        "pattern": "knee_dominant",
        "muscle_group": "Квадрицепсы / Ягодицы / Приводящие",
        "equipment": ["dumbbells"],
        "axial_load": False,
        "joint_stress": ["knees"],
        "alternatives": ["goblet_squat", "sumo_squat_barbell", "bulgarian_split_squat", "leg_press"],
    },
    {
        "id": "leg_press",
        "name": "Жим ногами в тренажёре (платформа)",
        "pattern": "knee_dominant",
        "muscle_group": "Квадрицепсы / Ягодицы",
        "equipment": ["leg_press_machine"],
        "axial_load": False,  # Поясница прижата к спинке, без компрессии
        "joint_stress": ["knees"],
        "alternatives": ["hack_squat", "goblet_squat", "bulgarian_split_squat"],
    },
    {
        "id": "hack_squat",
        "name": "Гакк-присед в тренажёре",
        "pattern": "knee_dominant",
        "muscle_group": "Квадрицепсы",
        "equipment": ["hack_squat_machine"],
        "axial_load": False,  # Спина зафиксирована упором
        "joint_stress": ["knees"],
        "alternatives": ["leg_press", "goblet_squat", "bulgarian_split_squat"],
    },
    {
        "id": "goblet_squat",
        "name": "Кубковый присед с гантелью у груди (Goblet squat)",
        "pattern": "knee_dominant",
        "muscle_group": "Квадрицепсы",
        "equipment": ["dumbbells"],
        "axial_load": False,  # Умеренный вес перед собой; при больших весах нагрузка растёт
        "joint_stress": ["knees"],
        "alternatives": ["bulgarian_split_squat", "leg_press", "back_squat"],
    },
    {
        "id": "bulgarian_split_squat",
        "name": "Болгарские сплит-приседания с гантелями на скамье",
        "pattern": "knee_dominant",
        "muscle_group": "Квадрицепсы / Ягодицы",
        "equipment": ["dumbbells", "flat_bench"],
        "axial_load": False,
        "joint_stress": ["knees"],
        "alternatives": ["goblet_squat", "leg_press"],
    },
    {
        "id": "leg_extension",
        "name": "Разгибание ног в тренажёре сидя",
        "pattern": "knee_dominant",
        "muscle_group": "Квадрицепсы (изоляция)",
        "equipment": ["leg_extension_machine"],
        "axial_load": False,
        "joint_stress": ["knees"],
        "alternatives": ["leg_press", "goblet_squat"],
    },

    # ==================== 6. ТАЗОВО-ДОМИНАНТНЫЕ (БИЦЕПС БЕДРА / ЯГОДИЦЫ) ====================
    {
        "id": "romanian_deadlift_barbell",
        "name": "Румынская тяга со штангой",
        "pattern": "hip_dominant",
        "muscle_group": "Бицепс бедра / Ягодицы",
        "equipment": ["barbell"],
        "axial_load": True,  # Нагрузка на поясницу
        "joint_stress": ["lower_back"],
        "alternatives": ["romanian_deadlift_dumbbells", "leg_curl_machine", "glute_bridge"],
    },
    {
        "id": "romanian_deadlift_dumbbells",
        "name": "Румынская тяга с гантелями",
        "pattern": "hip_dominant",
        "muscle_group": "Бицепс бедра / Ягодицы",
        "equipment": ["dumbbells"],
        # Было False при joint_stress=["lower_back"] — противоречие: наклон с весом
        # всё равно нагружает позвоночник, поэтому упражнение отсекается при allow_axial=False.
        "axial_load": True,
        "joint_stress": ["lower_back"],
        "alternatives": ["leg_curl_machine", "glute_bridge", "nordic_curl"],
    },
    {
        "id": "leg_curl_machine",
        "name": "Сгибание ног в тренажёре лёжа или сидя",
        "pattern": "hip_dominant",
        "muscle_group": "Бицепс бедра (изоляция)",
        "equipment": ["leg_curl_machine"],
        "axial_load": False,  # Изоляция без осевой нагрузки
        "joint_stress": [],
        "alternatives": ["romanian_deadlift_dumbbells", "nordic_curl", "glute_bridge"],
    },
    {
        "id": "glute_bridge",
        "name": "Ягодичный мостик (с гантелью или резиной на бёдрах)",
        "pattern": "hip_dominant",
        "muscle_group": "Ягодицы / Бицепс бедра",
        "equipment": ["bodyweight"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["leg_curl_machine", "romanian_deadlift_dumbbells"],
    },
    {
        "id": "nordic_curl",
        "name": "Нордическое сгибание ног (с фиксацией стоп)",
        "pattern": "hip_dominant",
        "muscle_group": "Бицепс бедра",
        "equipment": ["bodyweight"],
        "axial_load": False,
        "joint_stress": ["knees"],  # Нагрузка на колени при упоре в коленном положении
        "alternatives": ["leg_curl_machine", "glute_bridge"],
    },

    # ==================== 7. РУКИ И КОР (БИЦЕПС / ТРИЦЕПС / ПРЕСС) ====================
    {
        "id": "biceps_curl_barbell",
        "variant_group": "biceps_curl",
        "name": "Сгибание рук на бицепс со штангой стоя (прямой гриф)",
        "pattern": "isolation_arms",
        "muscle_group": "Бицепс",
        "equipment": ["barbell"],
        "axial_load": False,
        "joint_stress": ["wrists", "elbows"],
        "alternatives": ["biceps_curl_ez_bar", "biceps_curl_dumbbells", "biceps_curl_cable"],
    },
    {
        # Вариант с Z-грифом: другой хват, мягче для запястий и локтей, веса и повторы отличаются от прямого грифа.
        # Это ОТДЕЛЬНОЕ упражнение: прогрессия у него своя, вес с прямым грифом не переносится.
        "id": "biceps_curl_ez_bar",
        "variant_group": "biceps_curl",
        "name": "Сгибание рук на бицепс со штангой стоя (Z-гриф)",
        "pattern": "isolation_arms",
        "muscle_group": "Бицепс",
        "equipment": ["ez_bar"],
        "axial_load": False,
        "joint_stress": ["elbows"],
        "alternatives": ["biceps_curl_barbell", "biceps_curl_dumbbells", "biceps_curl_cable"],
    },
    {
        "id": "biceps_curl_dumbbells",
        "name": "Сгибание рук с гантелями с супинацией стоя или сидя",
        "pattern": "isolation_arms",
        "muscle_group": "Бицепс",
        "equipment": ["dumbbells"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["biceps_curl_barbell", "biceps_curl_ez_bar", "hammer_curls_dumbbells", "biceps_curl_cable"],
    },
    {
        "id": "hammer_curls_dumbbells",
        "name": "Молотковые сгибания рук с гантелями",
        "pattern": "isolation_arms",
        "muscle_group": "Бицепс / Брахиалис",
        "equipment": ["dumbbells"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["biceps_curl_dumbbells", "biceps_curl_cable"],
    },
    {
        "id": "biceps_curl_cable",
        "name": "Сгибание рук на нижнем блоке кроссовера",
        "pattern": "isolation_arms",
        "muscle_group": "Бицепс",
        "equipment": ["cable_crossover"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["biceps_curl_dumbbells", "hammer_curls_dumbbells"],
    },
    {
        "id": "triceps_pushdown_cable",
        "variant_group": "triceps_pushdown",
        "name": "Разгибание рук на верхнем блоке на трицепс (прямая рукоять)",
        "pattern": "isolation_arms",
        "muscle_group": "Трицепс",
        "equipment": ["cable_crossover"],
        "axial_load": False,
        "joint_stress": ["elbows"],
        "alternatives": ["triceps_pushdown_rope", "overhead_triceps_dumbbell", "skull_crushers_dumbbells"],
    },
    {
        # Канатная рукоять: ход шире, кисти разводятся в нижней точке; вес обычно ниже, чем с прямой рукоятью.
        # Отдельное упражнение со своей прогрессией.
        "id": "triceps_pushdown_rope",
        "variant_group": "triceps_pushdown",
        "name": "Разгибание рук на верхнем блоке на трицепс (канатная рукоять)",
        "pattern": "isolation_arms",
        "muscle_group": "Трицепс",
        "equipment": ["cable_crossover"],
        "axial_load": False,
        "joint_stress": ["elbows"],
        "alternatives": ["triceps_pushdown_cable", "overhead_triceps_dumbbell", "skull_crushers_dumbbells"],
    },
    {
        "id": "overhead_triceps_dumbbell",
        "name": "Французский жим одной гантели из-за головы сидя",
        "pattern": "isolation_arms",
        "muscle_group": "Трицепс",
        "equipment": ["dumbbells"],
        "axial_load": False,
        "joint_stress": ["elbows"],
        "alternatives": ["triceps_pushdown_cable", "triceps_pushdown_rope", "skull_crushers_dumbbells", "dips_bench"],
    },
    {
        "id": "skull_crushers_dumbbells",
        "name": "Французский жим гантелей лёжа на скамье",
        "pattern": "isolation_arms",
        "muscle_group": "Трицепс",
        "equipment": ["dumbbells", "flat_bench"],
        "axial_load": False,
        "joint_stress": ["elbows"],
        "alternatives": ["overhead_triceps_dumbbell", "triceps_pushdown_cable"],
    },
    {
        "id": "dips_bench",
        "name": "Обратные отжимания от скамьи",
        "pattern": "isolation_arms",
        "muscle_group": "Трицепс",
        "equipment": ["flat_bench"],
        "axial_load": False,
        "joint_stress": ["shoulders", "elbows", "wrists"],
        "alternatives": ["overhead_triceps_dumbbell", "triceps_pushdown_cable"],
    },
    {
        "id": "cable_crunch_prayer",
        "name": "Скручивания на блоке на коленях («Молитва»)",
        "pattern": "core",
        "muscle_group": "Пресс",
        "equipment": ["cable_crossover"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["hanging_leg_raises", "floor_crunches"],
    },
    {
        "id": "hanging_leg_raises",
        "name": "Подъёмы ног в висе на турнике",
        "pattern": "core",
        "muscle_group": "Пресс",
        "equipment": ["pullup_bar"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["cable_crunch_prayer", "floor_crunches", "plank"],
    },
    {
        "id": "floor_crunches",
        "name": "Скручивания на полу",
        "pattern": "core",
        "muscle_group": "Пресс",
        "equipment": ["bodyweight"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["plank", "cable_crunch_prayer"],
    },
    {
        "id": "plank",
        "name": "Планка на предплечьях",
        "pattern": "core",
        "muscle_group": "Пресс / Кор",
        "equipment": ["bodyweight"],
        "axial_load": False,
        "joint_stress": [],
        "alternatives": ["floor_crunches", "hanging_leg_raises"],
    },
]

# Быстрый индекс по id
EXERCISES_BY_ID = {ex["id"]: ex for ex in EXERCISE_LIBRARY}


# ============================================================================
# Валидация библиотеки (выполняется при импорте — ловит опечатки в данных сразу)
# ============================================================================
def validate_library() -> None:
    """Проверяет целостность данных: уникальность id, существование альтернатив, допустимые суставы."""
    errors = []

    ids = [ex["id"] for ex in EXERCISE_LIBRARY]
    for dup in {i for i in ids if ids.count(i) > 1}:
        errors.append(f"Дубликат id: {dup}")

    for ex in EXERCISE_LIBRARY:
        ex_id = ex["id"]
        if ex["pattern"] not in PATTERN_LABELS:
            errors.append(f"{ex_id}: неизвестный pattern '{ex['pattern']}'")
        if not ex["equipment"]:
            errors.append(f"{ex_id}: пустой список equipment (используйте ['bodyweight'])")
        for joint in ex["joint_stress"]:
            if joint not in KNOWN_JOINTS:
                errors.append(f"{ex_id}: неизвестный сустав '{joint}'")
        for alt_id in ex["alternatives"]:
            if alt_id == ex_id:
                errors.append(f"{ex_id}: упражнение указано альтернативой самому себе")
            elif alt_id not in EXERCISES_BY_ID:
                errors.append(f"{ex_id}: альтернатива '{alt_id}' отсутствует в библиотеке")

    if errors:
        raise ValueError("Ошибки в EXERCISE_LIBRARY:\n  " + "\n  ".join(errors))


validate_library()


# ============================================================================
# Вспомогательные функции
# ============================================================================
def _normalize_injuries(injuries: Optional[Iterable[str]]) -> set:
    """Приводит injuries к множеству и ловит опечатки вроде 'knee' вместо 'knees'."""
    result = set(injuries or [])
    unknown = result - KNOWN_JOINTS
    if unknown:
        raise ValueError(
            f"Неизвестные значения injuries: {sorted(unknown)}. Допустимо: {sorted(KNOWN_JOINTS)}"
        )
    return result


def _is_usable(ex: dict, equipment: set, injuries: set, allow_axial: bool) -> bool:
    """Единая проверка пригодности упражнения (используется и в выборке, и в альтернативах)."""
    # 'bodyweight' всегда доступен; остальное оборудование должно быть у пользователя целиком
    required = set(ex["equipment"]) - {"bodyweight"}
    if not required.issubset(equipment):
        return False
    if not allow_axial and ex["axial_load"]:
        return False
    if injuries.intersection(ex["joint_stress"]):
        return False
    return True


def get_available_exercises(
    available_equipment: Iterable[str],
    injuries: Optional[Iterable[str]] = None,
    allow_axial: bool = True,
    exclude_ids: Optional[Iterable[str]] = None,
) -> list:
    """
    Возвращает список упражнений, которые:
    1. Можно выполнить на имеющемся оборудовании.
    2. Безопасны с точки зрения осевой нагрузки (если allow_axial=False, например при болях в пояснице).
    3. Не нагружают травмированные суставы (injuries: ['knees', 'shoulders', 'lower_back', ...]).
    4. Не исключены атлетом (exclude_ids — id упражнений, которые он не может или не хочет делать).
    """
    equipment = set(available_equipment)
    inj = _normalize_injuries(injuries)
    excluded = set(exclude_ids or ())
    return [ex for ex in EXERCISE_LIBRARY if ex["id"] not in excluded and _is_usable(ex, equipment, inj, allow_axial)]


def find_alternatives(
    exercise_id: str,
    available_equipment: Iterable[str],
    injuries: Optional[Iterable[str]] = None,
    allow_axial: bool = True,
) -> list:
    """
    Находит безопасные альтернативы для конкретного упражнения с учётом инвентаря,
    травм и ограничения по осевой нагрузке.
    """
    ex = EXERCISES_BY_ID.get(exercise_id)
    if not ex:
        return []

    equipment = set(available_equipment)
    inj = _normalize_injuries(injuries)

    return [
        EXERCISES_BY_ID[alt_id]
        for alt_id in ex["alternatives"]
        if _is_usable(EXERCISES_BY_ID[alt_id], equipment, inj, allow_axial)
    ]


def format_library_summary_for_prompt(
    available_equipment: Iterable[str],
    injuries: Optional[Iterable[str]] = None,
    allow_axial: bool = True,
    include_ids: bool = True,
    exclude_ids: Optional[Iterable[str]] = None,
) -> str:
    """
    Генерирует компактную текстовую выжимку доступных упражнений для передачи в DeepSeek/LLM.
    Группировка идёт по паттерну движения (а не по свободной строке muscle_group, которая
    дробилась на десятки разрозненных групп). С include_ids=True модель возвращает id,
    которые можно однозначно проверить через EXERCISES_BY_ID.
    """
    available = get_available_exercises(available_equipment, injuries, allow_axial, exclude_ids)
    if not available:
        return "Нет доступных упражнений для заданного инвентаря и ограничений."

    grouped = {}
    for ex in available:
        label = f"{ex['name']} [{ex['id']}]" if include_ids else ex["name"]
        grouped.setdefault(ex["pattern"], []).append(label)

    lines = []
    for pattern, title in PATTERN_LABELS.items():  # фиксированный порядок вывода
        if pattern in grouped:
            lines.append(f"• {title}: {'; '.join(grouped[pattern])}")
    return "\n".join(lines)

def missing_equipment(ex: dict, available_equipment: Iterable[str]) -> List[str]:
    """Чего из оборудования не хватает для упражнения в этом месте (пустой список — упражнение выполнимо)."""
    return sorted(set(ex["equipment"]) - {"bodyweight"} - set(available_equipment))


def format_library_summary_by_location(
    location_equipment: Dict[str, Iterable[str]],
    injuries: Optional[Iterable[str]] = None,
    allow_axial: bool = True,
    include_ids: bool = True,
    exclude_ids: Optional[Iterable[str]] = None,
) -> str:
    """
    Список упражнений для смешанной программы: отдельный раздел на каждое место тренировок (у каждого места свой
    инвентарь). Модель берёт упражнения дня только из раздела места этого дня.
    """
    sections = []
    for loc, equipment in location_equipment.items():
        header = f"=== МЕСТО «{loc}» ({locations.label(loc, emoji=False)}) — только для дней, которые проходят {locations.place(loc)} ==="
        body = format_library_summary_for_prompt(equipment, injuries, allow_axial, include_ids, exclude_ids)
        sections.append(f"{header}\n{body}")
    return "\n\n".join(sections)
