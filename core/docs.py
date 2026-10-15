"""
Word-документы с планом тренировки (отправляются пользователю в VK вместе с текстовым ответом).
Модуль ничего не знает про VK и базу: получает готовые строки таблицы и возвращает байты .docx.
"""

import io
import re
from typing import Iterable, List, Optional, Sequence, Tuple, Union

from docx import Document
from docx.oxml import OxmlElement
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

HEADERS = ("№", "Упражнение", "Вес", "Подходы × повторы", "Отдых", "RIR")
COLUMN_WIDTHS_CM = (1.0, 6.5, 3.2, 3.2, 2.0, 1.3)
HEADER_FILL = "D9D9D9"

# Ячейка — строка или пара (текст, ссылка): во втором случае текст становится кликабельной гиперссылкой
Cell = Union[str, Tuple[str, str]]
Row = Sequence[Cell]
Section = Tuple[str, Iterable[Row]]


def safe_filename(name: str, default: str = "plan") -> str:
    """Имя файла без символов, запрещённых в Windows и VK."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', " ", name or "").strip(" .")
    return re.sub(r"\s+", " ", cleaned)[:80] or default


def _shade(cell, fill: str) -> None:
    props = cell._tc.get_or_add_tcPr()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), fill)
    props.append(shading)


def _add_hyperlink(paragraph, text: str, url: str, size_pt: int = 10) -> None:
    """Добавляет в абзац кликабельную ссылку (синий подчёркнутый текст)."""
    r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    props = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    size = OxmlElement("w:sz")
    size.set(qn("w:val"), str(size_pt * 2))
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    for element in (color, size, underline):  # порядок элементов задан схемой Word
        props.append(element)
    run.append(props)
    node = OxmlElement("w:t")
    node.text = text
    node.set(qn("xml:space"), "preserve")
    run.append(node)
    link.append(run)
    paragraph._p.append(link)


def _set_cell(cell, content: Cell, width_cm: float, bold: bool = False) -> None:
    cell.width = Cm(width_cm)
    paragraph = cell.paragraphs[0]
    if isinstance(content, tuple):
        _add_hyperlink(paragraph, content[0], content[1])
        return
    run = paragraph.add_run(content)
    run.bold = bold
    run.font.size = Pt(10)


def build_docx(
    title: str,
    sections: List[Section],
    footer: Optional[str] = None,
    intro: Optional[Sequence[Tuple[str, Sequence[str]]]] = None,
) -> bytes:
    """
    Собирает документ: заголовок, необязательный вводный блок и по таблице на каждый раздел (день тренировки).
    Строка таблицы — (упражнение, вес, подходы×повторы, отдых, RIR); номер добавляется автоматически.
    intro — список блоков (заголовок, абзацы/пункты), например обзор программы и охват мышц.
    """
    doc = Document()
    doc.add_heading(title, level=1)

    for heading, paragraphs in intro or []:
        doc.add_heading(heading, level=2)
        for text in paragraphs:
            doc.add_paragraph(text)

    for heading, rows in sections:
        if len(sections) > 1:
            doc.add_heading(heading, level=2)
        table = doc.add_table(rows=1, cols=len(HEADERS))
        table.style = "Table Grid"
        table.autofit = False
        for column, width in zip(table.columns, COLUMN_WIDTHS_CM):
            column.width = Cm(width)  # без этого Word/LibreOffice делят ширину поровну
        for cell, text, width in zip(table.rows[0].cells, HEADERS, COLUMN_WIDTHS_CM):
            _set_cell(cell, text, width, bold=True)
            _shade(cell, HEADER_FILL)
        for number, row in enumerate(rows, start=1):
            cells = table.add_row().cells
            for cell, text, width in zip(cells, (str(number), *(c if isinstance(c, tuple) else str(c) for c in row)), COLUMN_WIDTHS_CM):
                _set_cell(cell, text, width)
        doc.add_paragraph()

    if footer:
        note = doc.add_paragraph(footer)
        for run in note.runs:
            run.italic = True
            run.font.size = Pt(9)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
