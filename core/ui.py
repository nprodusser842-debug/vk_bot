"""
Нейтральное описание кнопок под сообщением бота. Логика бота (анкета, напоминания) собирает Keyboard,
а каждый канал рисует его по-своему: VK — клавиатурой сообщества (to_vk_json), веб — кнопками под сообщением (to_dict).
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple


class Color:
    """Стиль кнопки. Значения совпадают с цветами VK, поэтому в VK они передаются как есть."""
    PRIMARY, SECONDARY, POSITIVE, NEGATIVE = "primary", "secondary", "positive", "negative"


Button = Tuple[str, str]  # (подпись, стиль)


@dataclass(frozen=True)
class Keyboard:
    rows: Tuple[Tuple[Button, ...], ...]
    one_time: bool = True
    menu: bool = False  # постоянное меню команд: в VK — клавиатура, в вебе — боковая панель (под сообщением не рисуется)

    @classmethod
    def build(cls, rows: Sequence[Sequence[Button]], one_time: bool = True, menu: bool = False) -> "Keyboard":
        return cls(tuple(tuple((str(label), str(style)) for label, style in row) for row in rows), one_time, menu)

    def labels(self) -> List[str]:
        """Подписи всех кнопок подряд — ровно то, что пользователь может отправить нажатием."""
        return [label for row in self.rows for label, _ in row]

    def to_dict(self) -> Dict[str, Any]:
        """Представление для веба и для хранения в БД. У меню строк нет: веб показывает его боковой панелью."""
        rows = [] if self.menu else [[{"label": l, "style": s} for l, s in row] for row in self.rows]
        return {"one_time": self.one_time, "menu": self.menu, "rows": rows}

    def to_vk_json(self) -> str:
        """Клавиатура VK (импорт vk_api здесь, чтобы веб-часть работала и без этой библиотеки)."""
        from vk_api.keyboard import VkKeyboard

        kb = VkKeyboard(one_time=self.one_time)
        for i, row in enumerate(self.rows):
            if i > 0:
                kb.add_line()
            for label, style in row:
                kb.add_button(label, color=style)
        return kb.get_keyboard()
