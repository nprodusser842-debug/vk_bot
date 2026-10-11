import datetime
import io
import json
import logging
import os
import re
import time
from collections import defaultdict, deque
from zoneinfo import ZoneInfo

import gspread
import requests
import vk_api
from apscheduler.schedulers.background import BackgroundScheduler
from docx import Document
from docx.shared import RGBColor
from openai import OpenAI
from vk_api.longpoll import VkEventType, VkLongPoll
from vk_api.utils import get_random_id

# ИМПОРТЫ ИЗ ВАШИХ ПАПОК
from core import generator
from core.prompt import SYSTEM_PROMPT
from db import database as db
from handlers import onboarding

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("trainer-bot")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# --- НАСТРОЙКИ ---
VK_TOKEN = os.getenv("VK_TOKEN", "ВАШ_ТОКЕН")
OPENAI_API_KEY = os.getenv("DEEPSEEK_API_KEY", "ВАШ_КЛЮЧ")
SHEET_NAME = os.getenv("GOOGLE_SHEET_NAME", "Дневник тренировок")
MODEL = "deepseek-chat"

STATE_FILE = os.path.join(BASE_DIR, "state.json")
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json")
CORRECTION_PREFIX = "исправление:"

MSK = ZoneInfo("Europe/Moscow")
DAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]

client = OpenAI(api_key=OPENAI_API_KEY, base_url="https://api.deepseek.com", timeout=30, max_retries=2)
vk_session = vk_api.VkApi(token=VK_TOKEN)
vk = vk_session.get_api()

sheet = None
history = defaultdict(lambda: deque(maxlen=10))
history_day = {}

# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ (clean_markdown, send, и т.д. ОСТАВЬТЕ СВОИ) ---
# [Вставьте сюда ваши функции clean_markdown, send, strip_marker, needs_clarification, 
# parse_reply, parse_table, create_workout_docx, upload_docx_to_vk, save_to_sheet]

def format_program_for_view(prog):
    if not prog: return "Программа не найдена."
    text = f"📄 Программа: {prog['title']}\n"
    for day in prog['days']:
        text += f"\n--- {day['day_name']} ---\n"
        for ex in day['exercises']:
            text += f"{ex['exercise_name']}: {ex['sets']}x{ex['reps']}, {ex['target_weight']} кг\n"
    return text

def get_recent_history(user_id):
    with db.database.get_connection() as conn:
        logs = conn.execute("SELECT workout_date, user_report, coach_reply FROM workout_logs WHERE user_id = ? ORDER BY workout_date DESC LIMIT 3", (user_id,)).fetchall()
        return "\n".join([f"Дата: {l['workout_date']}\nОтчет: {l['user_report']}\nПлан: {l['coach_reply']}" for l in logs])

def process_workout_report(user_id, text):
    # Добавление истории в промпт
    history_context = get_recent_history(user_id)
    # ... [Ваша логика работы с OpenAI, используйте history_context в messages] ...
    
    # После парсинга таблицы:
    # for line in parse_table(parsed["table_lines"]):
    #     db.database.update_exercise_weight(program_id, day_name, line[1], float(line[2]))
    pass 

def handle(event):
    user_id = event.user_id
    text = event.text.strip()
    user = db.database.get_or_create_user(user_id)
    
    # 1. Онбординг
    if user["fsm_state"] != "ACTIVE":
        response, keyboard = onboarding.onboarding.handle_onboarding_step(user_id, text, user)
        
        if response == onboarding.onboarding.ACTION_GENERATE_PROGRAM:
            send(user_id, "Генерирую...")
            prog = generator.generator.generate_program_for_user(user_id)
            db.database.save_program(user_id, prog["title"], "ai_generated", prog["days"])
            send(user_id, "Готово!")
            return
        
        elif response == onboarding.onboarding.ACTION_PARSE_CUSTOM_PROGRAM:
            prog = generator.generator.parse_custom_program(user_id, text)
            db.database.save_program(user_id, prog["title"], "custom", prog["days"])
            send(user_id, "Программа импортирована!")
            return
            
        send(user_id, response, attachment=keyboard)
        return

    # 2. Команды
    if text.startswith("/"):
        if text == "/my_program":
            send(user_id, format_program_for_view(db.database.get_active_program(user_id)))
        elif text == "/reset":
            db.database.update_fsm_state(user_id, 'NEW', {})
            send(user_id, "Сброс. Напиши 'Привет'.")
        return

    # 3. Отчет
    process_workout_report(user_id, text)

def main():
    # ... [Ваша функция main] ...
    pass

if __name__ == "__main__":
    main()