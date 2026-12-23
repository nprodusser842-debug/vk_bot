"""
Понимание свободных формулировок: «покажи технику жима», «замени упражнение», «что у меня завтра».

Сначала работают быстрые правила (бесплатно и без сети), и только если ни одно не подошло, а сообщение не похоже
на отчёт, роутер спрашивает модель (classify_with_llm). Результат — Intent, который роутер выполняет как обычную
команду. Здесь нет ни базы, ни отправки сообщений: модуль чисто разбирает текст, поэтому его легко проверять тестами.
"""

import logging
import re
from dataclasses import dataclass
from typing import List, Optional

from core import exercise_match, exercises_db, llm, technique

log = logging.getLogger("trainer-bot.intents")

MAX_WORDS = 25            # длиннее — почти наверняка отчёт или программа, а не просьба к боту
MAX_LLM_TEXT = 300        # столько символов отдаём модели при разборе

CLARIFY = "clarify"       # kind: переспросить (текст вопроса — в arg)
GREET = "greet"           # kind: поздороваться

GREETING_TEXT = (
    "Привет! Я AI-тренер. После тренировки пришли отчёт («Жим 80 3х8, присед 90 3х6») "
    "или спроси словами, например: «покажи технику жима», «что у меня завтра», «замени упражнение», "
    "«выключи напоминания». Все возможности — /помощь."
)
CLARIFY_REPLACE_TEXT = (
    "Что именно поменять или исправить? Напиши, что и как, например:\n"
    "• «Замени жим лёжа на жим гантелей»\n"
    "• «В день 1 жим лёжа 80 кг, а не 70»\n"
    "• «Убери становую тягу, болит спина»\n"
    "• «Добавь упражнения на плечи»\n"
    "Я учту, если это безопасно и не нарушит баланс программы."
)


@dataclass(frozen=True)
class Intent:
    kind: str       # каноническая команда («/technique», «/my_program», ...) либо CLARIFY / GREET
    arg: str = ""   # аргумент команды (название упражнения, пожелание, пояс) или текст вопроса


def _norm(text: str) -> str:
    low = (text or "").lower().replace("ё", "е")
    low = re.sub(r"[^\w\s]", " ", low)
    return re.sub(r"\s+", " ", low).strip()


_POLITE_RE = re.compile(r"\b(?:пожалуйста|плиз|пжл|спасибо|слушай|тренер|бот|эй|ну|так)\b")
_GREETING_RE = re.compile(
    r"^(?:привет\w*|здравствуй\w*|здорово|добрый день|добрый вечер|доброе утро|доброго времени суток|хай|ку|салют)$"
)
_STOP_RE = re.compile(r"пропуст|пропущ|пропуск|выполнил|сделал|исправлен")
_SETS_REPS_RE = re.compile(r"\d+\s*[xх×*]\s*\d+")

_HELP_RE = re.compile(
    r"^(?:помощь|помоги(?:те)?(?: мне)?|справка|что (?:ты )?умеешь|что ты можешь|чем (?:ты )?можешь помочь|"
    r"как (?:тобой|тебя|с тобой) (?:пользоваться|работать)|(?:покажи |какие |дай )?(?:список )?команд\w*)$"
)
_REMINDERS_OFF_RE = re.compile(
    r"(?:выключ|отключ|отмен|убер|останов|прекрат)\w*\s.*напомин|не\s+(?:напоминай|присылай\s+напомин|надо\s+напомин)|хватит\s+напомин"
)
_REMINDERS_ON_RE = re.compile(
    r"(?:включ|верн|возобнов|запуст)\w*\s.*напомин|напоминай\s+(?:мне\s+)?(?:снова|опять)"
)
_TZ_RE = re.compile(r"часов\w*\s+пояс\w*(?:\s+на)?\s*(.*)$")
_TZ_CHANGE_RE = re.compile(r"\b(?:смен|измен|поменя|установ|постав|настро)\w*")
_ROLLBACK_RE = re.compile(
    r"\b(?:верн\w*|откат\w*|отмен\w*)\b.*\b(?:прошл\w+|предыдущ\w+|старую|прежн\w+)\b.*\b(?:программ\w*|верси\w+|вариант\w*)\b|"
    r"\bоткат\w*\s+программ"
)
_EXCLUSIONS_RE = re.compile(
    r"(?:исключ\w*|убран\w*|запрещ\w*)\s+упражнен|упражнен\w*\s+(?:которые\s+|что\s+)?(?:ты\s+)?(?:исключил\w*|убрал\w*|не\s+ставишь)|"
    r"(?:список|покажи)\s+исключен"
)
_SCHEDULE_RE = re.compile(
    r"\b(?:смен|измен|поменя|перенес|переставь|настро|покажи)\w*\b.*\b(?:расписан\w*|дни\s+тренировок|дней\s+тренировок|тренировочн\w+\s+дни)\b|"
    r"\bрасписан\w*\s+(?:тренировок|занятий)"
)
_GENERATE_RE = re.compile(
    r"\b(?:составь|создай|сделай|сгенерируй|придумай|собери)\w*\s+(?:мне\s+)?(?:нов\w+\s+)?программ\w*|хочу\s+нов\w+\s+программ"
)
_REFRESH_RE = re.compile(
    r"\b(?:обнов|освеж|поменя|смен|измен|замен)\w*\s+(?:мою\s+|всю\s+)?программ\w*|"
    r"надоел\w*\s+(?:программ|упражнен|тренировк)|хочу\s+(?:разнообраз|что то нов|новых упражнен)|скучн\w*\s+(?:программ|тренировк)"
)
_NEXT_RE = re.compile(
    r"(?:следующ\w+|ближайш\w+|завтрашн\w+|сегодняшн\w+)\s+тренировк|тренировк\w*\s+(?:на\s+)?(?:сегодня|завтра)|"
    r"программ\w*\s+на\s+(?:сегодня|завтра)|"
    # «план на завтра», «план тренировки на сегодня», «что в плане на завтра»; «план питания на завтра» сюда не входит
    r"план\w*\s+(?:трениров(?:к|ок)\w*\s+)?на\s+(?:сегодня|завтра|сегодняшн\w+|завтрашн\w+)(?:\s+(?:день|покажи|пришли|скинь|дай|мне))*$|"
    r"что\s+(?:мне\s+)?(?:делать|тренировать|по\s+плану)\s*(?:сегодня|завтра|дальше|на\s+тренировке)?$|"
    r"что\s+(?:у\s+меня\s+)?(?:сегодня|завтра)(?:\s+по\s+программе|\s+в\s+программе|\s+по\s+плану)?$|что\s+дальше$|что\s+на\s+(?:сегодня|завтра)$"
)
_MYPROG_RE = re.compile(
    r"\b(?:покажи|пришли|отправь|скинь|дай|вышли|открой|напомни)\w*\s+(?:мне\s+)?(?:мо[ёеюй]\w*\s+|всю\s+|полную\s+|текущую\s+)?(?:программ\w*|план\w*)|"
    r"что\s+в\s+(?:моей\s+)?программе|^моя\s+программа$|где\s+(?:моя\s+)?программа"
)
_TECH_RE = re.compile(
    r"техник\w*|\bкак\s+(?:правильно\s+|нужно\s+|надо\s+)?(?:делать|делается|делают|выполнять|выполняется|сделать|приседать|жать|тянуть|"
    r"подтягиваться|отжиматься)\b|\bпокажи\s+(?:мне\s+)?(?:видео|гиф\w*|как)\b|\b(?:видео|гифк\w*)\s+(?:с\s+)?(?:упражнен|техник)"
)
_TECH_FILLER_RE = re.compile(
    r"\b(?:покажи\w*|расскажи\w*|объясни\w*|подскажи\w*|напомни\w*|пришли\w*|скинь\w*|дай|мне|про|по|для|на|как|правильно|нужно|надо|"
    r"делать|делается|делают|выполнять|выполняется|сделать|техник\w*|упражнени\w*|видео|гиф\w*|выполнени\w*|исполнени\w*|а|и|в|с)\b"
)
# Просьба изменить программу — глаголы в повелительном наклонении и неопределённой форме. «Заменил», «поменял», «сделал» сюда не входят:
# это отчёт о том, что уже сделано.
_REPLACE_VERB_RE = re.compile(
    r"\b(?:замени(?:те)?|заменить|поменяй(?:те)?|поменять|смени(?:те)?|сменить|убери(?:те)?|убрать|удали(?:те)?|удалить|"
    r"исключи(?:те)?|исключить|добавь(?:те)?|добавить|вставь(?:те)?|подмени(?:те)?|исправь(?:те)?|исправить|"
    r"поправь(?:те)?|поправить|подправь(?:те)?|подправить|измени(?:те)?|изменить|поставь(?:те)?|поставить|"
    r"перенеси(?:те)?|перенести|переставь(?:те)?|переставить|скорректируй(?:те)?|откорректируй(?:те)?|подкорректируй(?:те)?|"
    r"уменьши(?:те)?|уменьшить|увеличь(?:те)?|увеличить)\b"
)
# о чём угодно, но не об упражнении: этим словам место в других ветках (смена условий, расписание, пояс)
_REPLACE_EXCLUDE_RE = re.compile(r"цел[ьи]|сплит|(?:мой|свой|моем|своем)\s+вес\b|вес\s+тела|пояс|расписан|\bдни\b|\bдней\b|напомин")
# «в программе ошибка», «в день 2 должен быть присед», «не так»: просьба исправить и без глагола — если речь о программе или дне
_EDIT_PHRASE_RE = re.compile(
    r"\bне\s+так\b|\bнеправильн\w*|\bневерн\w*|\bошибк\w*|\bошиб(?:ся|лась)\b|\b(?:должен|должна|должно|должны)\s+быть\b|\bа\s+не\b"
)
_PROGRAM_REF_RE = re.compile(r"программ\w*|\bдень\s*\d|\bдн[яе]\s*\d|\d\s*-?\s*(?:й|го)?\s*день|(?:перв|втор|трет|четвёрт|четверт|пят)\w*\s+(?:день|дне|тренировк\w*)")
_GENERIC_WORDS = {
    "программу", "программа", "программе", "программы", "мою", "мой", "моей", "свою", "свой", "внесенную", "внесенная", "тут", "там",
    "здесь", "сейчас", "тренировочную",
    "упражнение", "упражнения", "упражнений", "упражнению", "упражнением", "тренировку", "тренировка", "тренировки",
    "тренировке", "день", "дня", "мне", "одно", "другое", "другую", "другой", "любое", "любую", "это", "его", "эту", "один",
    "на", "в", "и", "с", "по", "за", "пока", "что", "то", "нибудь", "какое", "какую", "какой", "сегодняшнюю", "сегодня",
    "завтра", "из", "ещё", "еще", "бы", "хочу", "можно", "давай", "пожалуйста",
}
# жалоба на боль — всегда пожелание изменить программу; мягкие «хочу больше…» сюда не входят (см. handle_message, шаг 4)
_ADJUST_RE = re.compile(r"\b(?:болит|болят|ноет|травмировал\w*|потянул\w*)\b|\bне\s+могу\s+делать\b")


_SMALLTALK_RE = re.compile(
    r"^(?:\w+\s+)?(?:как дела|как жизнь|как ты|как сам|что нового|ок|окей|ладно|понятно|ясно|хорошо|отлично|круто|супер|"
    r"класс|здорово|спасибо|благодарю|пока|до свидания|до встречи|да|нет|угу|ага|не знаю|ничего|ничего себе|лол|хм+)$"
)


def is_smalltalk(text: str) -> bool:
    """Болтовня («как дела», «спасибо», «ок»): модель для разбора не зовём — на неё всё равно нечего ответить."""
    low = _POLITE_RE.sub(" ", _norm(text))
    low = re.sub(r"^(?:привет\w*|здравствуй\w*)\s*", "", re.sub(r"\s+", " ", low).strip())
    return not low or bool(_SMALLTALK_RE.match(low))


MAX_EDIT_WORDS = 60       # просьбу исправить программу пишут подробнее, чем команду


def _is_edit_request(low: str) -> bool:
    """Просьба изменить или исправить программу: глагол-команда либо «ошибка / должен быть» рядом со словом про программу или день."""
    if _STOP_RE.search(low):   # «сделал», «пропустил», «исправление» — отчёт, а не просьба
        return False
    if _REPLACE_VERB_RE.search(low):
        return True
    return bool(_EDIT_PHRASE_RE.search(low) and _PROGRAM_REF_RE.search(low))


def _edit_intent(text: str, low: str) -> Optional[Intent]:
    """Что именно просят изменить: уточнить, если сказано только «замени упражнение»; иначе правка программы."""
    if _REPLACE_EXCLUDE_RE.search(low):
        return None
    if _REPLACE_VERB_RE.search(low):
        leftover = [w for w in low.split() if w not in _GENERIC_WORDS and not _REPLACE_VERB_RE.fullmatch(w)]
        if not leftover:
            return Intent(CLARIFY, CLARIFY_REPLACE_TEXT)
    return Intent("/adjust", (text or "").strip())


def _candidate(low: str) -> bool:
    words = low.split()
    if not words or len(words) > MAX_WORDS:
        return False
    if _SETS_REPS_RE.search(low) or len(re.findall(r"\d+", low)) > 2:
        return False
    return not _STOP_RE.search(low)


def _tech_query(low: str) -> str:
    return re.sub(r"\s+", " ", _TECH_FILLER_RE.sub(" ", low)).strip()


def _next_day_arg(low: str) -> str:
    """«план на завтра» -> tomorrow, «что делать сегодня» -> today: по этому бот скажет, если в тот день тренировки нет."""
    if re.search(r"\bзавтра\w*", low):
        return "tomorrow"
    if re.search(r"\bсегодня\w*", low):
        return "today"
    return ""


def detect(text: str) -> Optional[Intent]:
    """Разбирает свободную формулировку по правилам; None — не поняли (дальше решает модель или подсказка)."""
    low = _norm(text)
    if _GREETING_RE.match(low):
        return Intent(GREET)
    low = re.sub(r"\s+", " ", _POLITE_RE.sub(" ", low)).strip()
    low = re.sub(r"^(?:привет\w*|здравствуй\w*)\s+", "", low)
    if not low:
        return None
    if not _candidate(low):
        # цифры («жим 80 3х8») обычно значат отчёт; но «исправь: в день 1 жим лёжа 80 кг, а не 70» — просьба исправить программу
        if len(low.split()) <= MAX_EDIT_WORDS and _is_edit_request(low):
            return _edit_intent(text, low)
        return None

    if _HELP_RE.match(low):
        return Intent("/help")
    if _REMINDERS_OFF_RE.search(low):
        return Intent("/reminders_off")
    if _REMINDERS_ON_RE.search(low):
        return Intent("/reminders_on")
    if _TZ_RE.search(low):
        arg = ""
        if _TZ_CHANGE_RE.search(low):   # пояс — из исходного текста: в нормализованном пропадает «+» у смещения
            m = _TZ_RE.search((text or "").lower().replace("ё", "е"))
            arg = m.group(1).strip(" .!?,") if m else ""
        return Intent("/timezone", arg)
    if _ROLLBACK_RE.search(low):
        return Intent("/rollback")
    if _EXCLUSIONS_RE.search(low):
        return Intent("/exclusions")
    if _SCHEDULE_RE.search(low):
        return Intent("/schedule")
    if _GENERATE_RE.search(low):
        return Intent("/generate")
    m = _REFRESH_RE.search(low)
    if m:   # «обнови программу» — пересобрать; «измени программу: в день 2 добавь пресс» — это конкретная правка
        rest = [w for w in (low[:m.start()] + " " + low[m.end():]).split() if w not in _GENERIC_WORDS]
        return Intent("/refresh") if len(rest) <= 2 else Intent("/adjust", (text or "").strip())
    if _NEXT_RE.search(low):
        return Intent("/next_workout", _next_day_arg(low))
    if _MYPROG_RE.search(low):
        return Intent("/my_program")
    if _TECH_RE.search(low):
        return Intent("/technique", _tech_query(low))
    if _is_edit_request(low):
        edit = _edit_intent(text, low)
        if edit is not None:
            return edit
    if _ADJUST_RE.search(low) and "по плану" not in low:   # «всё по плану, но болит плечо» — это отчёт
        return Intent("/adjust", (text or "").strip())
    return None


# ======================================================================
# Поиск упражнения в свободной формулировке («жима лёжа», «становую тягу», «румынской»)
# ======================================================================

def _tok(s: str) -> List[str]:
    return re.findall(r"[a-zа-я0-9]+", (s or "").lower().replace("ё", "е"))


def _word_match(w: str, cw: str) -> bool:
    """Слова совпадают с точностью до окончания: «жима» ~ «жим», «тягу» ~ «тяга», «приседаний» ~ «приседания»."""
    common = 0
    for a, b in zip(w, cw):
        if a != b:
            break
        common += 1
    return common >= max(3, min(len(w), len(cw)) - 2)


def resolve_exercises(query: str, prog: Optional[dict]) -> List[dict]:
    """Упражнения, подходящие под запрос: сначала из программы атлета, затем из всей библиотеки; точнее — раньше."""
    words = [w for w in _tok(query) if len(w) >= 3]
    if not words:
        return []
    listing = technique.program_exercises(prog)
    found = []
    for lib in exercises_db.EXERCISE_LIBRARY:
        corpus = _tok(" ".join([lib["name"], *technique.ALIASES.get(lib["id"], [])]))
        if all(any(_word_match(w, cw) for cw in corpus) for w in words):
            found.append((0 if lib in listing else 1, len(corpus), lib))
    found.sort(key=lambda t: (t[0], t[1]))
    return [lib for _, _, lib in found]


def technique_answer(query: str, prog: Optional[dict]) -> Optional[str]:
    """Описание техники по свободному названию; None — упражнение не нашли (роутер ответит стандартным текстом)."""
    found = resolve_exercises(query, prog)
    if not found:
        lib = exercise_match.match_name(query)   # запасной разбор названия «по-человечески»
        return technique.format_technique(lib) if lib else None
    listing = technique.program_exercises(prog)
    pool = [lib for lib in found if lib in listing] or found
    if len(pool) == 1:
        return technique.format_technique(pool[0])
    sizes = [len(_tok(lib["name"])) for lib in pool]
    if sizes[0] < sizes[1]:   # одно упражнение явно короче и точнее остальных
        return technique.format_technique(pool[0])
    options = "\n".join(f"• {lib['name']}" for lib in pool[:6])
    return f"Подходит несколько упражнений, уточни:\n{options}"


# ======================================================================
# Запасной разбор моделью — когда правила ничего не поняли
# ======================================================================

_LLM_INTENTS = {
    "my_program": "/my_program", "next_workout": "/next_workout", "technique": "/technique", "adjust": "/adjust",
    "generate": "/generate", "refresh": "/refresh", "rollback": "/rollback", "exclusions": "/exclusions",
    "schedule": "/schedule", "reminders_on": "/reminders_on", "reminders_off": "/reminders_off",
    "timezone": "/timezone", "help": "/help",
}
_LLM_PROMPT = (
    "Ты разбираешь короткие сообщения пользователя фитнес-бота (тренер в мессенджере) и определяешь, что он просит. "
    "Верни ТОЛЬКО JSON: {\"intent\": \"...\", \"argument\": \"...\"}.\n"
    "Возможные intent:\n"
    "- my_program: показать всю программу тренировок\n"
    "- next_workout: показать ближайшую тренировку (что сегодня/завтра/дальше)\n"
    "- technique: показать технику упражнения (argument — название упражнения в именительном падеже, пусто — если не названо)\n"
    "- adjust: изменить программу — заменить/убрать/добавить упражнение, больше/меньше нагрузки, боль или травма "
    "(argument — пожелание пользователя своими словами)\n"
    "- generate: составить совсем новую программу\n"
    "- refresh: обновить программу для разнообразия\n"
    "- rollback: вернуть предыдущую версию программы\n"
    "- exclusions: показать упражнения, которые бот исключил из программы\n"
    "- schedule: изменить дни и длительность тренировок\n"
    "- reminders_on / reminders_off: включить / выключить напоминания\n"
    "- timezone: показать или сменить часовой пояс (argument — город или смещение, если названо)\n"
    "- help: что умеет бот, как им пользоваться\n"
    "- none: всё остальное (болтовня, отчёт о тренировке, непонятно, не просьба к боту)\n"
    "Сомневаешься — выбирай none. argument — пустая строка, если не нужен."
)


def classify_with_llm(text: str) -> Optional[Intent]:
    """Один запрос к модели. None — модель сказала «none» или ответила неразборчиво; llm.LLMError пробрасывается."""
    data = llm.chat_json(
        [{"role": "system", "content": _LLM_PROMPT}, {"role": "user", "content": (text or "")[:MAX_LLM_TEXT]}],
        temperature=0.0, max_tokens=150,
    )
    name = str(data.get("intent") or "").strip().lower()
    kind = _LLM_INTENTS.get(name)
    if not kind:
        return None
    arg = str(data.get("argument") or "").strip()[:300]
    if kind == "/adjust" and not arg:
        arg = (text or "").strip()
    return Intent(kind, arg)
