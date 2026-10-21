"""
База видео (гифок) с техникой упражнений.

Гифки лежат в публичном репозитории https://github.com/nprodusser842-debug/vk_bot_gifs (папка gifs/, файл <id>.gif,
где id — идентификатор упражнения из core/exercises_db.py). Ссылки собираются из BASE_URL и id.

Как добавить или заменить гифку: загрузить файл gifs/<id>.gif в тот репозиторий и добавить id в GIF_IDS
(или указать произвольную ссылку в EXTRA_URLS, например на YouTube). Если для упражнения нет подходящей гифки,
его id просто не добавляют: бот пришлёт в /technique только текст.

Ссылки идут через jsDelivr (кэширует GitHub, быстрее raw.githubusercontent.com). Ветка main кэшируется до ~12 часов:
после замены файла новая гифка может появиться не сразу. Если захочется без задержки — поменяйте BASE_URL на
"https://raw.githubusercontent.com/nprodusser842-debug/vk_bot_gifs/main/gifs".
"""

from typing import Dict

BASE_URL = "https://cdn.jsdelivr.net/gh/nprodusser842-debug/vk_bot_gifs@main/gifs"

# id упражнений, для которых в репозитории есть подходящая гифка
GIF_IDS = (
    "back_squat",
    "barbell_row",
    "bench_press_barbell",
    "bench_press_dumbbells",
    "biceps_curl_barbell",
    "biceps_curl_cable",
    "biceps_curl_dumbbells",
    "biceps_curl_ez_bar",
    "bulgarian_split_squat",
    "cable_crunch_prayer",
    "chest_press_machine",
    "chest_supported_row",
    "dips_bench",
    "dips_chest",
    "dumbbell_row_bench",
    "face_pull_cable",
    "floor_crunches",
    "glute_bridge",
    "goblet_squat",
    "hack_squat",
    "hammer_curls_dumbbells",
    "hanging_leg_raises",
    "incline_barbell_press",
    "incline_dumbbell_press",
    "inverted_rows",
    "lat_pulldown",
    "lat_pulldown_band",
    "lateral_raises_cable",
    "lateral_raises_dumbbells",
    "lateral_raises_resistance_band",
    "leg_curl_machine",
    "leg_extension",
    "leg_press",
    "low_to_high_cable_fly",
    "nordic_curl",
    "overhead_press_barbell",
    "overhead_triceps_dumbbell",
    "plank",
    "pullups",
    "pushups_feet_elevated",
    "pushups_floor",
    "pushups_weighted",
    "rear_delt_cable_fly",
    "rear_delt_dumbbell_fly",
    "romanian_deadlift_barbell",
    "romanian_deadlift_dumbbells",
    "seated_cable_row",
    "seated_dumbbell_press",
    "shoulder_press_machine",
    "skull_crushers_dumbbells",
    "sumo_squat_barbell",
    "sumo_squat_dumbbell",
    "t_bar_row_supported",
    "triceps_pushdown_cable",
    "triceps_pushdown_rope",
)

# Свои ссылки (на видео или гифку) — перекрывают ссылку по умолчанию
EXTRA_URLS: Dict[str, str] = {}

# Упражнения без подходящей гифки (на гифке из подборки другое упражнение — ссылку не даём):
#   pike_pushups — в подборке только отжимания в стойке на руках, это заметно сложнее пайк-отжиманий.

# Близкие официальные названия тех же движений (поясняются в /technique под ссылкой)


# Пояснения для случаев, когда на гифке показан близкий вариант (выводятся в /technique под ссылкой)
VIDEO_NOTES: Dict[str, str] = {
    "sumo_squat_barbell": "На гифке — присед сумо со штангой (широкая стойка), это то же упражнение.",
    "sumo_squat_dumbbell": "На гифке — плие-присед с гантелью, это то же упражнение (сумо-присед с гантелью).",
    "romanian_deadlift_dumbbells": "На гифке румынская тяга со штангой — с гантелями техника та же.",
    "pushups_weighted": "На гифке обычные отжимания — отягощение кладут на верх спины, техника та же.",
    "lateral_raises_resistance_band": "На гифке махи с гантелями — с резиновой петлёй движение то же.",
    "lat_pulldown_band": "На гифке тяга в блочном тренажёре — с резиной от турника движение то же.",
}

VIDEO_URLS: Dict[str, str] = {**{i: f"{BASE_URL}/{i}.gif" for i in GIF_IDS}, **EXTRA_URLS}
