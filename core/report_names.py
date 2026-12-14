"""
Названия упражнений в отчёте: «жим», «жим лёжа», «жима лежа», «румынка», «присед».

Атлет пишет отчёт как удобно, а в программе упражнения называются полностью («Жим штанги лёжа на горизонтальной скамье»).
Здесь по тексту отчёта находятся упоминания упражнений дня и проверяется, понятно ли, о каком речь. Если слово подходит к
нескольким упражнениям дня («жим» при жиме лёжа и жиме гантелей сидя), бот переспрашивает, а не гадает.
Модуль чисто разбирает текст: без базы, VK и модели, поэтому его легко проверять тестами.
"""

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core import balance, exercise_match

# слова отчёта, которые не относятся к названию упражнения
_FILLER = {
    "был", "была", "были", "стал", "стала", "сделал", "сделала", "сегодня", "вчера", "потом", "затем", "еще", "тоже", "также",
    "вес", "весом", "кг", "раз", "раза", "подход", "подхода", "подходов", "повтор", "повторов", "повторения", "повторений",
    "легко", "тяжело", "нормально", "отлично", "хорошо", "всего", "только", "примерно", "около", "по", "на", "в", "с", "со", "и",
    "а", "не", "но", "да", "нет", "ок", "день", "первое", "второе", "третье", "последнее", "первый", "второй", "третий",
    "исправление", "отчет",
}
_NAME_RE = re.compile(r"^[\s\-–—•*·\d.)(]*?([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-\s]*?)\s*(?=[\d:=]|\s[–—]\s|\bкг\b|$)")
_SPLIT_RE = re.compile(r"[\n;,.]+|(?<=\d)\s+и\s+")


def _tokens(text: str) -> List[str]:
    return exercise_match._tokens(text)


def fragments(text: str, offset: int = 0) -> List[Dict[str, Any]]:
    """Упоминания упражнений в отчёте: [{"text": «жим», "start": 0, "end": 3}] — положение в исходном тексте (со сдвигом offset)."""
    out, pos = [], 0
    text = text or ""
    for m in _SPLIT_RE.finditer(text + "\n"):
        segment, seg_start = text[pos:m.start()], pos
        pos = m.end()
        found = _NAME_RE.match(segment)
        if not found:
            continue
        # слова-связки по краям («жим был 85», «потом присед») в название не входят
        words = list(re.finditer(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]*", found.group(1)))
        while words and words[-1].group().lower().replace("ё", "е") in _FILLER:
            words.pop()
        while words and words[0].group().lower().replace("ё", "е") in _FILLER:
            words.pop(0)
        if not words:
            continue
        start = seg_start + found.start(1) + words[0].start()
        end = seg_start + found.start(1) + words[-1].end()
        out.append({"text": text[start:end], "start": offset + start, "end": offset + end})
    return out


def _forms(ex: Dict[str, Any], official_only: bool = False) -> List[Tuple[List[str], set]]:
    """Названия упражнения дня: (слова, снаряды). Со всеми разговорными вариантами или только официальные (своё и библиотечное)."""
    names = [ex["exercise_name"]]
    lib = balance.library_exercise(ex)
    if lib:
        names.append(lib["name"])
        if not official_only:
            from core import technique   # здесь: technique импортирует balance, а не наоборот

            names += [*technique.ALIASES.get(lib["id"], []), *exercise_match.COLLOQUIAL.get(lib["id"], [])]
    forms = []
    for name in dict.fromkeys(names):
        main = re.sub(r"\([^)]*\)", " ", name)
        tokens = [t for t in dict.fromkeys(_tokens(main)) if t not in exercise_match._WEAK]
        if tokens:
            forms.append((tokens, exercise_match._equipment_of(tokens)))
    return forms


def candidates(query: str, day_exercises: Sequence[Dict[str, Any]], official_only: bool = False) -> List[Dict[str, Any]]:
    """
    Упражнения дня, о которых мог говорить атлет: все слова названия нашлись в упражнении. Из подходящих остаются самые точные
    (меньше всего «лишних» слов): «жим лёжа» — это жим штанги лёжа, даже если в дне есть жим гантелей лёжа, а просто «жим» — любой из них.
    """
    words = [w for w in dict.fromkeys(_tokens(query)) if w not in _FILLER]
    if not words:
        return []
    q_equipment = exercise_match._equipment_of(words)
    scored = []
    for ex in day_exercises:
        best = None
        for tokens, equipment in _forms(ex, official_only):
            if not all(any(exercise_match._same(w, t) for t in tokens) for w in words):
                continue
            if q_equipment - equipment:
                continue   # назван другой снаряд («гантелей» при жиме штанги)
            extra = sum(not any(exercise_match._same(w, t) for w in words) for t in tokens)
            best = extra if best is None else min(best, extra)
        if best is not None:
            scored.append((best, ex))
    if not scored:
        return []
    top = min(extra for extra, _ in scored)
    return [ex for extra, ex in scored if extra == top]


def resolve_in_day(name: str, day_exercises: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Упражнение дня по названию, как его назвала модель или атлет; None — нет такого или не понять, какое из нескольких."""
    found = candidates(name, day_exercises)
    return found[0] if len(found) == 1 else None


def find_ambiguities(text: str, day_exercises: Sequence[Dict[str, Any]], offset: int = 0) -> List[Dict[str, Any]]:
    """Упоминания, которые подходят сразу к нескольким упражнениям дня: [{text, start, end, options: [названия]}]."""
    questions = []
    for frag in fragments(text, offset):
        found = candidates(frag["text"], day_exercises)
        words = [w for w in _tokens(frag["text"]) if w not in _FILLER]
        if len(words) == 1:
            # одно слово («жим», «тяга», «присед»): разговорные названия не выбирают «любимое» упражнение за атлета —
            # если слово есть в названиях нескольких упражнений дня, спрашиваем
            official = candidates(frag["text"], day_exercises, official_only=True)
            if len(official) > 1:
                found = official
        if len(found) > 1:
            questions.append({**frag, "options": [ex["exercise_name"] for ex in found]})
    return questions


def pick_option(answer: str, options: Sequence[str]) -> Optional[int]:
    """Какой вариант выбрал атлет: номер, название целиком или несколько слов из него. None — не понять."""
    answer = (answer or "").strip()
    numbered = re.match(r"^(\d+)\s*(?:[.)]|$)", answer)   # «2» или «2. Жим гантелей» — так выглядит нажатая кнопка
    if numbered:
        return int(numbered.group(1)) - 1 if 1 <= int(numbered.group(1)) <= len(options) else None
    norm = re.sub(r"\s+", " ", answer.lower().replace("ё", "е")).strip(" .!")
    for i, option in enumerate(options):
        if norm == re.sub(r"\s+", " ", option.lower().replace("ё", "е")):
            return i
    fake = [{"exercise_name": option} for option in options]
    found = candidates(answer, fake, official_only=True)
    return options.index(found[0]["exercise_name"]) if len(found) == 1 else None


def apply_choices(text: str, questions: Sequence[Dict[str, Any]], answers: Sequence[str]) -> str:
    """Подставляет в отчёт выбранные названия упражнений (с конца, чтобы не сбить положение остальных упоминаний)."""
    result = text
    for q, name in sorted(zip(questions, answers), key=lambda pair: pair[0]["start"], reverse=True):
        result = result[:q["start"]] + name + result[q["end"]:]
    return result


def short_label(name: str, limit: int = 38) -> str:
    """Подпись для кнопки: без скобок и «на горизонтальной скамье», не длиннее лимита кнопки VK."""
    label = re.sub(r"\s*\([^)]*\)", "", name)
    label = re.sub(r"\s+на\s+горизонтальной\s+скамье", "", label).strip()
    return label if len(label) <= limit else label[: limit - 1].rstrip() + "…"
