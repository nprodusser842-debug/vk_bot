"""
База видео с техникой упражнений.

Заполняется вручную: id упражнения из core/exercises_db.py -> ссылка (https://...) на ролик.
Пока ссылок нет — бот присылает в /technique только текстовые подсказки, а в Word-файле название упражнения
становится кликабельным, как только для него появляется ссылка.

Пример:
    VIDEO_URLS = {
        "romanian_deadlift_barbell": "https://youtu.be/XXXXXXXXXXX",
        "face_pull_cable": "https://vk.com/video-123456_789012",
    }
"""

from typing import Dict

VIDEO_URLS: Dict[str, str] = {}
