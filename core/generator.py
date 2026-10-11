import json
from db import database as db
from core import exercises_db
from openai import OpenAI

# Инициализация клиента (как у вас в bot.py)
client = OpenAI(api_key="sk-a0c6c1d9dc7a45ff858bb8a33988227c", base_url="https://api.deepseek.com")

def generate_program_for_user(user_id: int):
    # 1. Получаем профиль и инвентарь
    profile = db.get_user_profile(user_id)
    equipment = db.get_user_equipment(user_id)
    
    # 2. Фильтруем доступные упражнения
    # Учитываем травмы (injuries) и осевую нагрузку (allow_axial)
    available_exercises = exercises_db.format_library_summary_for_prompt(
        available_equipment=equipment,
        injuries=profile["injuries"],
        allow_axial=profile["allow_axial"]
    )
    
    # 3. Формируем промпт
    system_prompt = f"""
    Ты — профессиональный тренер. Составь программу тренировок (сплит).
    Цель атлета: {profile['goal']}.
    Оборудование: {', '.join(equipment)}.
    Доступные упражнения:
    {available_exercises}
    
    Верни ответ СТРОГО в формате JSON:
    {{
        "title": "Название программы",
        "days": [
            {{
                "day_name": "День 1",
                "exercises": [
                    {{"exercise_name": "Название", "sets": 3, "reps": "8-12", "target_weight": 0, "rir": 2}}
                ]
            }}
        ]
    }}
    """
    
    response = client.chat.completions.create(
        model="deepseek-chat",
        messages=[{"role": "system", "content": system_prompt}],
        response_format={"type": "json_object"}
    )
    
    return json.loads(response.choices[0].message.content)

def parse_custom_program(user_id: int, raw_text: str):
    """Превращает текст пользователя в JSON для сохранения в БД."""
    system_prompt = f"""
    Ты — профессиональный тренер. Твоя задача — извлечь программу тренировок из сообщения атлета.
    Верни результат СТРОГО в формате JSON:
    {{
        "title": "Моя программа",
        "days": [
            {{
                "day_name": "День 1",
                "exercises": [
                    {{"exercise_name": "Название", "sets": 3, "reps": "8-12", "target_weight": 0, "rir": 2, "rest_seconds": 90}}
                ]
            }}
        ]
    }}
    Если атлет не указал вес или повторы, ставь стандартные значения (например, вес 0, RIR 2).
    """
    
    response = client.chat.completions.create(
        model="deepseek-chat",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Вот программа атлета:\n{raw_text}"}
        ],
        response_format={"type": "json_object"}
    )
    
    return json.loads(response.choices[0].message.content)