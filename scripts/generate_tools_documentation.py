"""Generate the detailed GlaDO SYSTEM product and technical documentation.

Usage:
    pip install -r scripts/requirements-docs.txt
    python scripts/generate_tools_documentation.py
    python scripts/generate_tools_documentation.py "C:\\my_projects\\GlaDO.docx"

The document intentionally contains no credentials, API tokens or environment
variable values.
"""

from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor


DEFAULT_OUTPUT = Path(r"C:\my_projects\GlaDO_SYSTEM_Подробная_документация.docx")
ACCENT = "D74EA5"
DARK = "2B253B"
LIGHT = "F7F3F8"
GRAY = "66616C"
GREEN = "178F5B"
RED = "C43D4B"


def set_cell_shading(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_margins(cell, top=90, start=110, bottom=90, end=110) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for margin, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{margin}"))
        if node is None:
            node = OxmlElement(f"w:{margin}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_repeat_table_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    tr_pr.append(tbl_header)


def set_repeat_heading(paragraph) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    keep_next = OxmlElement("w:keepNext")
    p_pr.append(keep_next)


def add_field(paragraph, instruction: str, placeholder: str = "") -> None:
    def field_run(child):
        run = OxmlElement("w:r")
        run.append(child)
        paragraph._p.append(run)

    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    field_run(begin)

    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = instruction
    field_run(instr)

    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    field_run(separate)

    if placeholder:
        run = OxmlElement("w:r")
        text = OxmlElement("w:t")
        text.text = placeholder
        run.append(text)
        paragraph._p.append(run)

    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    field_run(end)


def add_hyperlink(paragraph, text: str, url: str) -> None:
    part = paragraph.part
    relationship_id = part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relationship_id)
    run = OxmlElement("w:r")
    run_properties = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    run_properties.append(color)
    run_properties.append(underline)
    run.append(run_properties)
    run_text = OxmlElement("w:t")
    run_text.text = text
    run.append(run_text)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def configure_document(doc: Document) -> None:
    section = doc.sections[0]
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(1.6)
    section.left_margin = Cm(2.0)
    section.right_margin = Cm(1.7)

    styles = doc.styles
    normal = styles["Normal"]
    normal.font.name = "Arial"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
    normal.font.size = Pt(10)
    normal.font.color.rgb = RGBColor.from_string(DARK)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.08

    for style_name, size, color, before, after in (
        ("Title", 30, DARK, 0, 14),
        ("Subtitle", 14, GRAY, 0, 12),
        ("Heading 1", 20, DARK, 18, 8),
        ("Heading 2", 15, ACCENT, 14, 6),
        ("Heading 3", 12, DARK, 10, 4),
        ("Heading 4", 10.5, GRAY, 8, 3),
    ):
        style = styles[style_name]
        style.font.name = "Arial"
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string(color)
        style.font.bold = style_name != "Subtitle"
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True

    if "Formula" not in styles:
        formula = styles.add_style("Formula", WD_STYLE_TYPE.PARAGRAPH)
        formula.base_style = styles["Normal"]
        formula.font.name = "Consolas"
        formula._element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
        formula.font.size = Pt(9.5)
        formula.font.color.rgb = RGBColor.from_string(DARK)
        formula.paragraph_format.left_indent = Cm(0.45)
        formula.paragraph_format.right_indent = Cm(0.25)
        formula.paragraph_format.space_before = Pt(4)
        formula.paragraph_format.space_after = Pt(6)

    if "Note" not in styles:
        note = styles.add_style("Note", WD_STYLE_TYPE.PARAGRAPH)
        note.base_style = styles["Normal"]
        note.font.name = "Arial"
        note._element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
        note.font.size = Pt(9.5)
        note.font.color.rgb = RGBColor.from_string(GRAY)
        note.paragraph_format.left_indent = Cm(0.5)
        note.paragraph_format.right_indent = Cm(0.3)
        note.paragraph_format.space_before = Pt(4)
        note.paragraph_format.space_after = Pt(6)

    header = section.header.paragraphs[0]
    header.text = "GlaDO SYSTEM  •  Подробная документация"
    header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    header.runs[0].font.name = "Arial"
    header.runs[0].font.size = Pt(8)
    header.runs[0].font.color.rgb = RGBColor.from_string(GRAY)

    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = footer.add_run("Страница ")
    run.font.name = "Arial"
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor.from_string(GRAY)
    add_field(footer, "PAGE", "1")
    footer.add_run(" из ")
    add_field(footer, "NUMPAGES", "1")

    settings = doc.settings._element
    update_fields = OxmlElement("w:updateFields")
    update_fields.set(qn("w:val"), "true")
    settings.append(update_fields)


def add_title(doc: Document) -> None:
    for _ in range(4):
        doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("GlaDO")
    run.font.name = "Arial"
    run.font.size = Pt(46)
    run.font.bold = True
    run.font.color.rgb = RGBColor.from_string(DARK)
    run2 = p.add_run(" SYSTEM")
    run2.font.name = "Arial"
    run2.font.size = Pt(22)
    run2.font.bold = True
    run2.font.color.rgb = RGBColor.from_string(ACCENT)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("ПОДРОБНАЯ ДОКУМЕНТАЦИЯ")
    run.font.name = "Arial"
    run.font.size = Pt(24)
    run.font.bold = True
    run.font.color.rgb = RGBColor.from_string(DARK)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(
        "Назначение инструментов, источники данных, алгоритмы, формулы,\n"
        "интеграции Wildberries, фоновые задачи, S3, эксплуатация и ограничения"
    )
    run.font.name = "Arial"
    run.font.size = Pt(13)
    run.font.color.rgb = RGBColor.from_string(GRAY)

    doc.add_paragraph()
    table = doc.add_table(rows=4, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    table.columns[0].width = Cm(5)
    table.columns[1].width = Cm(9)
    values = [
        ("Версия документа", "1.2"),
        ("Состояние проекта", "по исходному коду на 16.07.2026"),
        ("Контуры", "backend Django + frontend React + stage-инфраструктура"),
        ("Конфиденциальность", "секреты, пароли и значения токенов не включены"),
    ]
    for row, (left, right) in zip(table.rows, values):
        row.cells[0].text = left
        row.cells[1].text = right
        set_cell_shading(row.cells[0], LIGHT)
        row.cells[0].paragraphs[0].runs[0].font.bold = True
        for cell in row.cells:
            set_cell_margins(cell)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER

    doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("Москва • 2026")
    run.font.name = "Arial"
    run.font.size = Pt(10)
    run.font.color.rgb = RGBColor.from_string(GRAY)
    doc.add_page_break()


def add_toc(doc: Document) -> None:
    doc.add_heading("Содержание", level=1)
    p = doc.add_paragraph()
    add_field(p, 'TOC \\o "1-3" \\h \\z \\u', "Оглавление обновится при открытии документа в Word")
    doc.add_paragraph(
        "Примечание: Microsoft Word обновляет номера страниц и содержание при открытии файла. "
        "Если этого не произошло автоматически, нажмите Ctrl+A, затем F9.",
        style="Note",
    )
    doc.add_page_break()


def add_paragraph(doc: Document, text: str, *, bold_prefix: str | None = None, style=None):
    p = doc.add_paragraph(style=style)
    if bold_prefix and text.startswith(bold_prefix):
        p.add_run(bold_prefix).bold = True
        p.add_run(text[len(bold_prefix) :])
    else:
        p.add_run(text)
    return p


def add_bullets(doc: Document, items: list[str], level: int = 0) -> None:
    style = "List Bullet" if level == 0 else "List Bullet 2"
    for item in items:
        p = doc.add_paragraph(style=style)
        p.add_run(item)


def add_steps(doc: Document, items: list[str]) -> None:
    for item in items:
        p = doc.add_paragraph(style="List Number")
        p.add_run(item)


def add_formula(doc: Document, formula: str, explanation: str | None = None) -> None:
    p = doc.add_paragraph(style="Formula")
    p.add_run(formula).bold = True
    set_paragraph_shading(p, "F4EEF5")
    if explanation:
        p.add_run("\n" + explanation)


def set_paragraph_shading(paragraph, fill: str) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    p_pr.append(shd)


def add_note(doc: Document, title: str, text: str, kind: str = "note") -> None:
    color = {"note": ACCENT, "warning": RED, "success": GREEN}.get(kind, ACCENT)
    table = doc.add_table(rows=1, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    table.columns[0].width = Cm(0.25)
    table.columns[1].width = Cm(16.2)
    set_cell_shading(table.cell(0, 0), color)
    set_cell_shading(table.cell(0, 1), LIGHT)
    p = table.cell(0, 1).paragraphs[0]
    run = p.add_run(title + ". ")
    run.bold = True
    run.font.color.rgb = RGBColor.from_string(color)
    p.add_run(text)
    for cell in table.rows[0].cells:
        set_cell_margins(cell)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def add_table(
    doc: Document,
    headers: list[str],
    rows: list[list[str]],
    widths: list[float] | None = None,
    font_size: float = 8.5,
) -> None:
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    table.autofit = widths is None
    hdr = table.rows[0]
    set_repeat_table_header(hdr)
    for index, header in enumerate(headers):
        cell = hdr.cells[index]
        cell.text = header
        set_cell_shading(cell, DARK)
        for run in cell.paragraphs[0].runs:
            run.font.bold = True
            run.font.color.rgb = RGBColor(255, 255, 255)
            run.font.size = Pt(font_size)
        set_cell_margins(cell)
        if widths:
            cell.width = Cm(widths[index])
    for row_index, row_data in enumerate(rows):
        cells = table.add_row().cells
        for index, value in enumerate(row_data):
            cells[index].text = str(value)
            if row_index % 2:
                set_cell_shading(cells[index], "FBF9FC")
            for p in cells[index].paragraphs:
                for run in p.runs:
                    run.font.name = "Arial"
                    run.font.size = Pt(font_size)
            set_cell_margins(cells[index])
            cells[index].vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if widths:
                cells[index].width = Cm(widths[index])
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def add_tool_intro(
    doc: Document,
    number: str,
    title: str,
    purpose: str,
    rights: str,
    frontend: str,
    backend: str,
) -> None:
    doc.add_heading(f"{number}. {title}", level=1)
    add_paragraph(doc, purpose)
    add_table(
        doc,
        ["Параметр", "Значение"],
        [
            ["Права WB", rights],
            ["Frontend", frontend],
            ["Backend", backend],
        ],
        widths=[3.3, 13.2],
        font_size=9,
    )


def add_intro_sections(doc: Document) -> None:
    doc.add_heading("1. Назначение и границы документа", level=1)
    add_paragraph(
        doc,
        "Документ описывает GlaDO SYSTEM как единую аналитическую и операционную платформу "
        "для продавца Wildberries. За основу взято фактическое поведение backend-проекта "
        "C:\\my_projects\\glado и отдельного frontend-проекта C:\\my_projects\\glado-frontend.",
    )
    add_bullets(
        doc,
        [
            "пользовательские сценарии каждого инструмента;",
            "какие данные читаются из WB API, публичных страниц и локальной базы;",
            "как вычисляются метрики и принимаются автоматические решения;",
            "какие изменения система может отправлять в кабинет продавца;",
            "как устроены асинхронные задания, хранение, S3 и история;",
            "какие права WB Personal token обязательны;",
            "текущие ограничения, риски и направления развития.",
        ],
    )
    add_note(
        doc,
        "Главный принцип",
        "описано текущее состояние кода, а не предполагаемое идеальное поведение. "
        "Если интерфейс обещает больше, чем реализовано в backend, это отдельно отмечено.",
    )

    doc.add_heading("2. Краткая карта системы", level=1)
    add_table(
        doc,
        ["Слой", "Технология", "Роль"],
        [
            ["Клиент", "React 19 + Vite", "Личный кабинет, формы, таблицы, графики, запуск и контроль задач"],
            ["Web API", "Django 5 + Django REST Framework", "Авторизация, бизнес-логика, API для frontend"],
            ["База", "PostgreSQL 15", "Пользователи, токены, статистика, правила, логи, история"],
            ["Очередь", "Redis 7.2", "Celery broker/result backend и кэш"],
            ["Фоновые задачи", "Celery worker + Celery beat", "Сбор статистики, автоматизация, A/B-ротация"],
            ["Медиа", "S3-совместимое Object Storage", "Исходные изображения A/B и версии загрузок инструмента «Карточки»"],
            ["Контейнеризация", "Docker Compose", "Web, worker, beat, PostgreSQL, Redis"],
            ["Публикация", "GitLab CI/CD + self-managed runner", "Сборка образов и stage-развёртывание"],
            ["Внешний вход", "Nginx + HTTPS", "TLS, проксирование frontend и backend API"],
        ],
        widths=[2.7, 4.0, 9.8],
        font_size=8.4,
    )

    doc.add_heading("2.1. Поток данных", level=2)
    add_steps(
        doc,
        [
            "Пользователь входит во frontend и получает пару JWT access/refresh от backend.",
            "Frontend вызывает собственные REST-методы GlaDO; WB-токен в браузер для внешних запросов не передаётся.",
            "Backend расшифровывает сохранённый WB Personal token только на время вызова внешнего API.",
            "Короткие операции выполняются синхронно; длительные операции запускаются через Celery.",
            "Результаты и служебные состояния сохраняются в PostgreSQL, промежуточные статусы — также в Redis/Celery.",
            "Frontend опрашивает endpoint статуса и показывает прогресс, результат либо диагностическую ошибку.",
        ]
    )

    doc.add_heading("2.2. Авторизация и подписка", level=2)
    add_bullets(
        doc,
        [
            "Внутренняя авторизация построена на JWT. Access-токен по умолчанию живёт 30 минут, refresh — 7 дней.",
            "Refresh-токены ротируются; использованные refresh-токены помещаются в blacklist.",
            "Доступ к инструментам дополнительно ограничивается активностью подписки пользователя.",
            "Панель трафика является административным инструментом и доступна staff-пользователям.",
            "Платёжный контур активирует период подписки после подтверждённого платежа.",
        ]
    )


def add_token_section(doc: Document) -> None:
    doc.add_heading("3. WB Personal token: обязательные права", level=1)
    add_note(
        doc,
        "Итог",
        "для полного функционала проекта нужен один Personal token с глобальным режимом "
        "Read and Write и шестью категориями: Контент, Аналитика, Статистика, Продвижение, "
        "Цены и скидки, Отзывы и вопросы.",
        "warning",
    )
    add_paragraph(
        doc,
        "В JWT Wildberries флаг Read Only относится ко всему токену. Поэтому невозможно создать "
        "один токен, в котором «Контент» имеет Read and Write, а остальные категории — Read Only. "
        "Если включён глобальный Read Only, любые операции записи этим JWT будут запрещены.",
    )
    add_table(
        doc,
        ["Категория", "Нужный режим", "Инструменты и причины"],
        [
            [
                "Контент",
                "Read and Write",
                "Карточки: редактирование данных, загрузка и перестановка медиа. A/B-тест: установка варианта и восстановление галереи.",
            ],
            [
                "Аналитика",
                "Read",
                "Воронка продаж, история показателей товара, поисковые запросы, отчёты по остаткам и складам.",
            ],
            [
                "Статистика",
                "Read",
                "Заказы, продажи, выкупы и резервный legacy-источник остатков.",
            ],
            [
                "Продвижение",
                "Read and Write",
                "Чтение кампаний и рекламной статистики; автобиддер изменяет ставки через PATCH.",
            ],
            [
                "Цены и скидки",
                "Read and Write",
                "Репрайсер читает сведения о ценах и отправляет новые цены/скидки.",
            ],
            [
                "Отзывы и вопросы",
                "Read and Write",
                "Автоответы получают неотвеченные отзывы и публикуют ответы продавца.",
            ],
        ],
        widths=[3.0, 3.0, 10.5],
        font_size=8.5,
    )

    doc.add_heading("3.1. Какие категории сейчас не нужны", level=2)
    add_bullets(
        doc,
        [
            "Маркетплейс — проект не управляет сборочными заданиями и поставками FBS через Marketplace API.",
            "Поставки — отдельная категория поставок в текущих инструментах не вызывается.",
            "Финансы — детальные финансовые отчёты и баланс не запрашиваются.",
            "Документы — электронные документы WB не загружаются.",
            "Возвраты покупателями — отдельного процесса обработки возвратов нет.",
            "Чат с покупателями — переписка через чат не реализована.",
            "Пользователи — управление пользователями кабинета не выполняется.",
        ]
    )

    doc.add_heading("3.2. Диагностика текущего токена", level=2)
    add_paragraph(
        doc,
        "Без раскрытия значения токена был проверен его JWT payload. В текущем сохранённом токене "
        "присутствуют категории «Аналитика», «Статистика», «Продвижение» и глобальный Read Only. "
        "Категория «Контент» отсутствует. Следствия:",
    )
    add_bullets(
        doc,
        [
            "операции чтения аналитики, статистики и рекламы могут выполняться;",
            "изменение фотографий, карточек и рекламных ставок будет отклоняться по scope;",
            "репрайсер не получит нужных прав категории «Цены и скидки»;",
            "автоответчик не получит нужных прав категории «Отзывы и вопросы».",
        ]
    )
    add_steps(
        doc,
        [
            "Создать или перевыпустить в кабинете WB новый Personal token.",
            "Выбрать глобальный режим Read and Write.",
            "Отметить шесть категорий из таблицы выше.",
            "Заменить токен в разделе «API токены» GlaDO.",
            "Проверить чтение карточек, затем выполнить безопасную тестовую операцию записи.",
        ]
    )

    doc.add_heading("3.3. Хранение токена внутри GlaDO", level=2)
    add_bullets(
        doc,
        [
            "Значение WB-токена хранится в зашифрованном поле, а не в открытом виде.",
            "Отдельный hash используется для контроля уникальности без сравнения открытых секретов.",
            "Обычное удаление является мягким: запись помечается удалённой и окончательно очищается через 7 дней.",
            "На пользователя рассчитано не более пяти активных WB-токенов.",
            "Токен нельзя записывать в логи, документацию, GitLab variables открытого доступа или коммиты.",
        ]
    )
    doc.add_heading("3.4. Первичная синхронизация после добавления токена", level=2)
    add_steps(
        doc,
        [
            "Backend проверяет тип Personal, срок действия, шесть обязательных категорий и отсутствие глобального Read Only.",
            "Content API перечитывается постранично без устаревшего кэша; nmID очищаются от нулей, дублей и некорректных значений.",
            "Список товаров сразу сохраняется в токене, поэтому выбор nmID работает ещё до завершения фоновой статистики.",
            "Celery получает отдельную задачу именно для нового или обновлённого токена.",
            "Задача получает заказы, продажи, рекламные кампании и расходы, воронку продаж и сведения карточек.",
            "Frontend показывает число товаров и опрашивает статус pending/running/completed/failed каждые пять секунд.",
        ],
    )
    add_paragraph(
        doc,
        "При замене значения токена список nmID перечитывается заново, seller ID обновляется, а первичная "
        "синхронизация запускается повторно. Ошибка постановки в очередь или окончательный отказ фоновой "
        "задачи сохраняется в записи токена и отображается пользователю.",
    )
    p = doc.add_paragraph("Официальные сведения WB: ")
    add_hyperlink(p, "категории и устройство токена", "https://dev.wildberries.ru/openapi/api-information")
    p.add_run("; ")
    add_hyperlink(p, "работа с товарами и медиа", "https://dev.wildberries.ru/openapi/work-with-products/")
    p.add_run("; ")
    add_hyperlink(p, "продвижение", "https://dev.wildberries.ru/openapi/promotion/")
    p.add_run("; ")
    add_hyperlink(p, "отзывы и вопросы", "https://dev.wildberries.ru/ru/openapi/user-communication")


def add_statistics(doc: Document) -> None:
    add_tool_intro(
        doc,
        "4",
        "Воронка",
        "Инструмент объединяет продажи, заказы, рекламу и продуктовую аналитику по дням и артикулам. "
        "Он показывает полный путь от показа до заказа/выкупа и позволяет сравнивать периоды.",
        "Аналитика + Статистика + Продвижение; операции чтения",
        "src/pages/Statistics.jsx",
        "statistics_app/views.py, statistics_app/tasks.py, statistics_app/models.py",
    )
    doc.add_heading("4.1. Источники", level=2)
    add_table(
        doc,
        ["Источник", "Что забирается"],
        [
            ["Statistics API: orders", "заказы, даты, суммы, отмены, артикулы"],
            ["Statistics API: sales", "продажи/выкупы и возвраты"],
            ["Analytics API: sales funnel", "просмотры карточки, переходы в корзину, заказы"],
            ["Promotion API", "кампании, показы, клики, расход, рекламные заказы"],
            ["Content API", "название товара, vendorCode и служебные данные карточки"],
            ["Локальная БД", "нормализованные дневные строки Statics, комментарии и кэш"],
        ],
        widths=[5.2, 11.3],
    )
    doc.add_heading("4.2. Разделение трафика", level=2)
    add_bullets(
        doc,
        [
            "«Все» — итоговые показатели товара по доступным источникам.",
            "«Поиск / АУК» — рекламные показатели поискового размещения.",
            "«Полки / АПК» — рекламные показатели размещения в рекомендациях/полках.",
            "Органика рассчитывается как неотрицательная разница между общим и рекламным значением.",
        ]
    )
    add_formula(doc, "Органические показы = max(0, Все показы − Рекламные показы)")
    add_formula(doc, "Органические клики = max(0, Все клики − Рекламные клики)")
    add_formula(doc, "Органические корзины/заказы/сумма = max(0, Общие − Рекламные)")

    doc.add_heading("4.3. Формулы", level=2)
    add_table(
        doc,
        ["Метрика", "Формула", "Смысл"],
        [
            ["CTR", "Клики / Показы × 100%", "доля показов, завершившихся кликом"],
            ["CR1", "Корзины / Клики × 100%", "конверсия перехода в добавление в корзину"],
            ["CR2", "Заказы / Корзины × 100%", "конверсия корзины в заказ"],
            ["CV", "Заказы / Показы × 100%", "сквозная конверсия показа в заказ"],
            ["CPC", "Расход / Рекламные клики", "цена рекламного клика"],
            ["CPO", "Расход / Рекламные заказы", "стоимость рекламного заказа"],
            ["CPM", "Расход / Рекламные показы × 1000", "цена тысячи показов"],
            ["ДРР по рекламе", "Расход / Сумма рекламных заказов × 100%", "доля рекламы в рекламной выручке"],
            ["ДРР по всем заказам", "Расход / Сумма всех заказов × 100%", "доля рекламы в общей сумме заказов"],
            ["ДРР по выкупам", "Расход / Сумма выкупов × 100%", "доля рекламы в фактических выкупах"],
            ["Средний чек", "Сумма заказов / Количество заказов", "средняя стоимость заказа"],
        ],
        widths=[3.2, 5.8, 7.5],
        font_size=8.1,
    )
    add_note(
        doc,
        "Деление на ноль",
        "если знаменатель отсутствует или равен нулю, метрика возвращается как 0, а не как бесконечность.",
    )
    doc.add_heading("4.4. Сбор и хранение", level=2)
    add_bullets(
        doc,
        [
            "Основной ежедневный сбор запускается Celery beat в 01:00 по Москве.",
            "Записи уникальны по пользователю, токену, дате и nmID.",
            "Интерфейс поддерживает фильтр статей, диапазон дат и сравнение двух периодов.",
            "Старые статистические данные старше 365 дней удаляются ежедневной задачей в 00:00.",
            "Зависшие статусы пакетной обработки очищаются каждый час.",
        ]
    )
    doc.add_heading("4.5. Практическая интерпретация", level=2)
    add_bullets(
        doc,
        [
            "Низкий CTR при достаточных показах: проверить главное фото, цену и релевантность рекламной выдачи.",
            "Низкий CR1: пользователь открывает карточку, но не добавляет товар; проверить первый экран, отзывы и предложение.",
            "Низкий CR2: товар кладут в корзину, но не заказывают; проверить итоговую цену, срок доставки и конкурентов.",
            "Высокий CPO и ДРР: снизить ставку или отключить неэффективное размещение.",
            "Падение выкупа при стабильных заказах: проверить качество, размерную сетку и ожидания покупателя.",
        ]
    )


def add_rabochka(doc: Document) -> None:
    add_tool_intro(
        doc,
        "5",
        "Рабочка",
        "Рабочая таблица объединяет дневные показатели нескольких артикулов в компактном формате. "
        "Она предназначена для регулярной ручной работы менеджера, заметок и контроля динамики.",
        "Аналитика + Статистика + Продвижение; операции чтения",
        "src/pages/Rabochka.jsx",
        "statistics_app/views.py и общая модель Statics",
    )
    add_bullets(
        doc,
        [
            "Пользователь выбирает токен, статьи и период.",
            "Backend отдаёт уже собранные дневные строки, поэтому открытие обычно быстрее полного повторного сбора.",
            "В таблице используются те же базовые формулы CTR, CR1, CR2, CPC, CPO и ДРР, что и во «Воронке».",
            "К каждой дневной строке можно сохранить текстовый комментарий.",
            "После изменения комментария соответствующий кэш инвалидируется.",
            "Инструмент не меняет данные Wildberries и является аналитическим рабочим журналом.",
        ]
    )
    add_note(
        doc,
        "Качество данных",
        "если ежедневный сбор не прошёл, таблица может содержать пропуск. Сначала следует проверить worker/beat и журнал пакетной обработки.",
        "warning",
    )


def add_leftovers(doc: Document) -> None:
    add_tool_intro(
        doc,
        "6",
        "Остатки",
        "Инструмент показывает фактические остатки, распределение по складам и кластерам, заказы за последние "
        "14 дней, оборачиваемость и расчёт рекомендуемой потребности.",
        "Аналитика; резервно Статистика",
        "src/pages/Leftovers.jsx",
        "leftovers/views.py, leftovers/tasks.py",
    )
    doc.add_heading("6.1. Режимы", level=2)
    add_table(
        doc,
        ["Режим", "Результат"],
        [
            ["Склады", "остаток по nmID и конкретному складу WB"],
            ["Кластеры", "агрегация складов в 12 географических кластеров"],
            ["Заказы", "заказы за 14 дней без отменённых строк"],
            ["Оборачиваемость", "оценка количества дней, на которое хватит текущего остатка"],
            ["Потребность", "сколько единиц довезти при выбранном горизонте планирования"],
        ],
        widths=[4.2, 12.3],
    )
    doc.add_heading("6.2. Источники и обработка", level=2)
    add_bullets(
        doc,
        [
            "Основной источник остатков — новый аналитический отчёт по складам WB.",
            "При недоступности нового отчёта предусмотрен fallback на legacy endpoint статистики остатков.",
            "Сопоставление складов к геокластерам задано внутри проекта; неизвестный склад требует обновления справочника.",
            "Тяжёлые расчёты запускаются в Celery, а frontend опрашивает состояние задачи.",
        ]
    )
    doc.add_heading("6.3. Оборачиваемость", level=2)
    add_formula(
        doc,
        "Средние заказы в день = Заказы за 14 дней / 14",
        "Отменённые заказы в расчёт не включаются.",
    )
    add_formula(
        doc,
        "Оборачиваемость, дней = Остаток / Средние заказы в день",
        "Если заказов нет, текущая реализация возвращает 0, что нужно читать как «скорость продаж не определена», а не как хороший результат.",
    )
    doc.add_heading("6.4. Потребность", level=2)
    add_paragraph(
        doc,
        "Обозначения: A — заказы региона за 14 дней; B — текущий остаток; N — коэффициент горизонта "
        "(1…5 соответствует примерно 14…70 дням); M — минимальный желаемый остаток.",
    )
    add_formula(doc, "если A > 10 и B > 10 и B < A × N: потребность = A × N − B")
    add_formula(doc, "иначе если B < 10 и A < M: потребность = M − B")
    add_formula(doc, "иначе если B < 20 и A > 0: потребность = A × N")
    add_formula(doc, "иначе: потребность = 0; итог = max(0, целое значение потребности)")
    add_note(
        doc,
        "Ограничение",
        "формула является эвристикой и не учитывает поставки в пути, сезонность, промо-календарь, "
        "срок приёмки и будущие изменения спроса.",
        "warning",
    )


def add_cards(doc: Document) -> None:
    add_tool_intro(
        doc,
        "7",
        "Карточки",
        "Инструмент читает и изменяет карточку товара, загружает изображения/видео, меняет порядок галереи "
        "и сохраняет снимки параметров для истории.",
        "Контент — Read and Write",
        "src/pages/ProductCards.jsx",
        "product_cards/views.py, product_cards/services.py, product_cards/models.py",
    )
    doc.add_heading("7.1. Выбор товара", level=2)
    add_steps(
        doc,
        [
            "Пользователь выбирает один WB-токен.",
            "Frontend активирует поле nmID и загружает доступные товары этого токена.",
            "После выбора товара backend получает карточку через Content API.",
            "Форма заполняется текущими данными и медиагалереей.",
        ]
    )
    doc.add_heading("7.2. Что можно менять", level=2)
    add_bullets(
        doc,
        [
            "артикул продавца vendorCode, бренд, наименование и описание;",
            "габариты и характеристики;",
            "размеры и связанные поля карточки;",
            "изображения и видео;",
            "порядок изображений в галерее.",
        ]
    )
    doc.add_heading("7.3. Медиа", level=2)
    add_bullets(
        doc,
        [
            "Файл приходит с компьютера пользователя как multipart upload.",
            "Backend проверяет тип и размер, сохраняет исходный файл через Django storage и только затем передаёт его в Content Media API WB.",
            "При включённом S3 storage версия получает уникальный object key, SHA-256, исходное имя, тип, размер и статус ответа WB.",
            "Перестановка изображений отправляет WB полный упорядоченный список URL галереи.",
            "Результат может появляться на публичной карточке не мгновенно из-за обработки и CDN WB.",
        ]
    )
    doc.add_heading("7.4. История", level=2)
    add_bullets(
        doc,
        [
            "ProductCardSnapshot содержит нормализованные параметры, полный набор HTTP URL медиа, видео и служебный fingerprint.",
            "Замена фотографии создаёт новый fingerprint даже при неизменном количестве изображений.",
            "ProductCardMediaVersion хранит исходный загруженный файл и результат передачи в WB.",
            "История ограничена примерно 30 днями и максимум 500 снимками на пользователя.",
            "При очистке старой версии удаляется и соответствующий объект из подключённого storage.",
        ]
    )


def add_unit_economics(doc: Document) -> None:
    add_tool_intro(
        doc,
        "8",
        "Юнит-экономика",
        "Инструмент соединяет фактические продажи и рекламные расходы с введённой пользователем "
        "себестоимостью, налогом и прочими расходами, чтобы показать прибыльность товара.",
        "Аналитика + Статистика + Продвижение; операции чтения",
        "src/pages/UnitEconomics.jsx",
        "unit_economics/views.py, unit_economics/models.py",
    )
    doc.add_heading("8.1. Пользовательские исходные данные", level=2)
    add_bullets(
        doc,
        [
            "закупочная себестоимость единицы;",
            "упаковка на единицу;",
            "прочие расходы на единицу;",
            "ставка налога в процентах.",
        ]
    )
    doc.add_heading("8.2. Формулы", level=2)
    add_formula(doc, "Затраты на единицу = Себестоимость + Упаковка + Прочие расходы")
    add_formula(doc, "Себестоимость выкупов = Количество выкупов × Затраты на единицу")
    add_formula(doc, "Налог = Сумма выкупов × Ставка налога / 100")
    add_formula(doc, "Валовая прибыль = Сумма выкупов − Себестоимость выкупов − Налог")
    add_formula(doc, "Прибыль = Валовая прибыль − Рекламный расход")
    add_formula(doc, "Маржинальность = Прибыль / Сумма выкупов × 100%")
    add_formula(doc, "Предельная ДРР = Валовая прибыль / Сумма выкупов × 100%")
    add_paragraph(
        doc,
        "Итоговая маржинальность по нескольким товарам пересчитывается от общей прибыли и общей суммы "
        "выкупов, а не как простое среднее процентов. Это корректно для портфельного результата.",
    )
    add_note(
        doc,
        "Граница модели",
        "формула не выделяет отдельно комиссию WB, логистику, хранение, штрафы и платную приёмку, "
        "если пользователь не включил их в «прочие расходы». Для управленческого учёта эти затраты "
        "нужно либо вводить в агрегированном виде, либо расширить модель.",
        "warning",
    )


def add_search_seo(doc: Document) -> None:
    add_tool_intro(
        doc,
        "9",
        "Поиск и SEO",
        "Раздел состоит из аналитики поисковых фраз карточки и трекера позиции товара по запросу "
        "в публичной поисковой выдаче Wildberries.",
        "Аналитика; SEO-трекер использует публичную выдачу",
        "src/pages/SearchSeo.jsx",
        "search_tools/views.py, search_tools/services.py, search_tools/tasks.py",
    )
    doc.add_heading("9.1. Поисковые фразы", level=2)
    add_table(
        doc,
        ["Показатель", "Смысл"],
        [
            ["Частотность", "объём запросов/интерес к фразе по данным аналитического отчёта"],
            ["Средняя позиция", "средняя позиция товара по фразе"],
            ["Открытия карточки", "переходы из поиска в товар"],
            ["Добавления в корзину", "события корзины после поискового взаимодействия"],
            ["CR1", "корзины / открытия × 100%"],
            ["Заказы", "заказы, связанные с фразой"],
            ["CR2", "заказы / корзины × 100%"],
            ["Видимость", "признак/оценка присутствия товара в выдаче"],
        ],
        widths=[4.0, 12.5],
    )
    add_formula(doc, "Доля рекламных затрат фразы = Затраты фразы / Общие затраты выбранных фраз × 100%")
    add_formula(doc, "CTR фразы = Клики / Показы × 100%; CPC фразы = Затраты / Клики")
    add_note(
        doc,
        "Fallback",
        "если основной поисковый отчёт недоступен, код может построить слова длиной от четырёх символов "
        "из названий товаров и взвесить их просмотрами. Это техническая подмена для интерфейса, "
        "а не фактическая поисковая частотность.",
        "warning",
    )
    doc.add_heading("9.2. Автоматические подсказки", level=2)
    add_bullets(
        doc,
        [
            "Высокая частотность и средняя позиция хуже 20: усилить SEO-релевантность карточки.",
            "Есть открытия, но CR1 равен нулю: улучшить фото и первый экран карточки.",
            "Есть корзины, но CR2 равен нулю: проверить цену, сроки и торговое предложение.",
        ]
    )
    doc.add_heading("9.3. Трекер позиции", level=2)
    add_paragraph(
        doc,
        "Трекер проходит публичную выдачу search.wb.ru до десяти страниц, находит nmID и сохраняет "
        "абсолютную позицию. Проверка включённых трекеров запускается каждый час на 20-й минуте.",
    )
    add_formula(doc, "Абсолютная позиция = (Номер страницы − 1) × Размер страницы + Позиция на странице")
    add_bullets(
        doc,
        [
            "История позволяет видеть изменение позиции по времени.",
            "Если товар не найден в проверяемых десяти страницах, результат следует читать как «ниже диапазона наблюдения».",
            "Публичный endpoint может менять формат и применять rate limit 429; это менее стабильный источник, чем официальный кабинетный API.",
        ]
    )


def add_autobidder(doc: Document) -> None:
    add_tool_intro(
        doc,
        "10",
        "Автобиддер",
        "Автобиддер анализирует рекламу за последние семь завершённых дней и по заданному правилу "
        "предлагает либо отправляет новую ставку кампании.",
        "Продвижение — Read and Write; для метрик также используются локальные данные аналитики",
        "src/pages/AutobidderTool.jsx",
        "promotion_tools/views.py, promotion_tools/services.py, promotion_tools/tasks.py",
    )
    doc.add_heading("10.1. Рабочий цикл", level=2)
    add_steps(
        doc,
        [
            "Получить активное правило пользователя и связанные кампании.",
            "Агрегировать локальную статистику за 7 дней до вчерашней даты.",
            "Рассчитать CTR, CPC и CPO.",
            "Применить выбранную стратегию и ограничить результат min/max ставкой.",
            "В preview-режиме только записать расчёт; в рабочем режиме отправить PATCH ставок WB.",
            "Сохранить лог со старыми/новыми значениями, метриками и результатом API.",
        ]
    )
    doc.add_heading("10.2. Метрики", level=2)
    add_formula(doc, "CTR = Клики / Показы × 100%")
    add_formula(doc, "CPC = Расход / Клики")
    add_formula(doc, "CPO = Расход / Заказы")
    doc.add_heading("10.3. Стратегии", level=2)
    add_table(
        doc,
        ["Стратегия", "Условие повышения", "Условие снижения"],
        [
            [
                "Целевой CPO",
                "есть заказы и CPO ≤ 85% цели",
                "есть расход и (заказов нет или CPO выше цели)",
            ],
            [
                "Целевой CPC",
                "есть клики и CPC ≤ 85% цели",
                "есть показы и (кликов нет или CPC выше цели)",
            ],
            [
                "Рост",
                "CTR ≥ 1% и есть заказы",
                "есть показы и CTR < 0,4%",
            ],
        ],
        widths=[3.0, 6.6, 6.9],
        font_size=8.4,
    )
    add_formula(doc, "Новая ставка = clamp(Старая ставка ± Шаг, Минимум, Максимум)")
    add_formula(doc, "Ставка для WB API, коп. = Новая ставка, ₽ × 100")
    add_bullets(
        doc,
        [
            "Плановая задача запускается каждый час на 10-й минуте.",
            "Preview обязателен для первичной проверки правил без изменения кабинета.",
            "Каждая кампания получает ставку по всем числовым артикулам, привязанным к правилу.",
        ]
    )
    add_note(
        doc,
        "Текущие ограничения",
        "поле daily_budget сохраняется, но сейчас не останавливает расход и не управляет дневным бюджетом. "
        "В качестве «старой» ставки в текущем расчёте используется настроенная min_bid, а не обязательно "
        "фактическая текущая ставка из кабинета. Перед безусловным production-режимом эти два места следует усилить.",
        "warning",
    )


def add_ab_tests(doc: Document) -> None:
    add_tool_intro(
        doc,
        "11",
        "A/B-тест фото",
        "Инструмент по очереди ставит варианты главным изображением карточки, измеряет рекламную воронку "
        "на одинаковых интервалах и статистически сравнивает результаты.",
        "Контент — Read and Write; Продвижение — чтение статистики",
        "src/pages/ABTestsTool.jsx",
        "ab_tests/views.py, ab_tests/services.py, ab_tests/tasks.py, ab_tests/models.py",
    )
    doc.add_heading("11.1. Входные данные", level=2)
    add_bullets(
        doc,
        [
            "один WB Personal token;",
            "nmID товара из списка доступных токену;",
            "одна или несколько рекламных кампаний, в которых присутствует товар;",
            "минимум два тестовых изображения;",
            "длительность варианта, буфер публикации и пороги достаточности данных;",
            "действие после теста: победитель, оригинал, последний вариант либо ручной выбор.",
        ]
    )
    doc.add_heading("11.2. Проверки до запуска", level=2)
    add_bullets(
        doc,
        [
            "токен активен и принадлежит пользователю;",
            "карточка и исходная галерея доступны;",
            "кампании содержат выбранный nmID и имеют подходящий активный статус;",
            "начальная рекламная статистика доступна, а просмотры не равны нулю;",
            "изображения имеют допустимый формат, размер до 32 МБ и разрешение не меньше 700×900;",
            "варианты не дублируют друг друга по SHA-хэшу содержимого.",
        ]
    )
    doc.add_heading("11.3. S3 и идентификация изображения", level=2)
    add_paragraph(
        doc,
        "Исходные файлы вариантов сохраняются через Django FileField. При включённом S3 storage объект "
        "попадает по пути вида ab-tests/user-{user_id}/test-{test_id}/{uuid}.{extension}.",
    )
    add_bullets(
        doc,
        [
            "SHA-хэш выявляет точные дубликаты загруженных файлов.",
            "Перцептивный dHash используется для проверки, что опубликованное главное фото действительно стало нужным вариантом.",
            "Приватное S3-хранилище может выдавать подписанные URL; срок подписи задаётся настройкой storage.",
        ]
    )
    doc.add_heading("11.4. Автомат состояний", level=2)
    add_table(
        doc,
        ["Состояние", "Что делает система"],
        [
            ["validation", "проверяет токен, карточку, кампании и стартовую статистику"],
            ["scheduled", "ожидает времени запуска"],
            ["uploading", "загружает очередной вариант в WB"],
            ["waiting/buffer", "ждёт публикацию CDN и контрольный буфер"],
            ["start snapshot", "фиксирует начальные рекламные счётчики"],
            ["running", "ожидает завершения интервала варианта"],
            ["end snapshot", "фиксирует конечные счётчики"],
            ["switching", "переходит к следующему варианту/циклу"],
            ["paused", "тест приостановлен пользователем"],
            ["completed/cancelled/failed", "завершение, отмена или диагностическая ошибка"],
        ],
        widths=[3.5, 13.0],
        font_size=8.4,
    )
    doc.add_heading("11.5. Расчёт интервальных данных", level=2)
    add_paragraph(
        doc,
        "Для каждого интервала берётся разность накопительных счётчиков между конечным и стартовым снимком.",
    )
    add_formula(doc, "Показы интервала = Показы_end − Показы_start")
    add_formula(doc, "Клики интервала = Клики_end − Клики_start")
    add_formula(doc, "Корзины интервала = Корзины_end − Корзины_start")
    add_formula(doc, "Расход интервала = Расход_end − Расход_start")
    add_bullets(
        doc,
        [
            "Отрицательная дельта помечает интервал невалидным: счётчик WB сбросился либо изменился источник.",
            "Полностью нулевой интервал получает статус no_activity и может быть повторён.",
            "Переход через полночь обрабатывается разбиением/корректным объединением дневных данных.",
            "Итоги варианта суммируют только включённые и валидные интервалы.",
        ]
    )
    doc.add_heading("11.6. Метрики и победитель", level=2)
    add_formula(doc, "CTR = Клики / Показы × 100%")
    add_formula(doc, "CR1 = Корзины / Клики × 100%")
    add_formula(doc, "Cart Rate = Корзины / Показы × 100%")
    add_formula(doc, "CPC = Расход / Клики")
    add_formula(doc, "Стоимость корзины = Расход / Корзины")
    add_paragraph(
        doc,
        "Основное ранжирование выполняется по Cart Rate. Для двух лидеров применяется двухвыборочный "
        "z-тест долей. Победа считается статистически подтверждённой, если p < 0,05 и доля первого "
        "варианта действительно выше.",
    )
    add_formula(
        doc,
        "z = (p₁ − p₂) / √(p_pool × (1 − p_pool) × (1/n₁ + 1/n₂))",
        "p₁ и p₂ — доли корзин от показов; p_pool — объединённая доля; n₁ и n₂ — показы.",
    )
    add_bullets(
        doc,
        [
            "Пороговые значения по умолчанию: не менее 1000 показов, 50 кликов и 3 циклов — если пользователь не изменил настройки.",
            "Недостаток данных означает отсутствие доказанного победителя, а не равенство вариантов.",
            "Пользователь может исключить невалидный интервал или целый вариант, пропустить текущий интервал, поставить тест на паузу и возобновить.",
        ]
    )
    doc.add_heading("11.7. Возврат исходного изображения", level=2)
    add_paragraph(
        doc,
        "До первой ротации сохраняется исходная галерея WB. При отмене либо выбранном финальном действии "
        "«Вернуть оригинал» система восстанавливает сохранённый порядок медиа. После восстановления "
        "следует дождаться публикации WB и визуально проверить публичную карточку.",
    )
    add_note(
        doc,
        "Операционный риск",
        "A/B-тест изменяет production-карточку товара. Не следует запускать его одновременно с ручной "
        "перестановкой медиа или другим сервисом управления карточками: исходная галерея может устареть.",
        "warning",
    )


def add_repricing(doc: Document) -> None:
    add_tool_intro(
        doc,
        "12",
        "Репрайсер",
        "Репрайсер рассчитывает новую цену товара по правилу, показывает preview и при разрешении "
        "отправляет цену/скидку в WB.",
        "Цены и скидки — Read and Write",
        "src/pages/RepricerTool.jsx",
        "price_tools/views.py, price_tools/services.py, price_tools/tasks.py",
    )
    doc.add_heading("12.1. Поиск товаров и цен", level=2)
    add_bullets(
        doc,
        [
            "Если пользователь заполнил поле «Артикулы WB», используются указанные nmID без дублей.",
            "Если поле пустое, список берётся из сохранённых товаров выбранного токена; при отсутствии списка — из накопленной статистики.",
            "Основной источник — DOM публичной страницы продавца и карточек товара через Chromium.",
            "Если отдельный nmID отсутствует в результате DOM-парсинга, официальный Prices and Discounts API запрашивает только недостающие товары.",
            "Если DOM-парсер полностью недоступен, Prices API используется как резервный источник и причина fallback возвращается во frontend.",
            "Источник каждой цены сохраняется в metrics лога и показывается после запуска правила.",
        ]
    )

    doc.add_heading("12.2. Как DOM-парсер получает цену", level=2)
    add_steps(
        doc,
        [
            "По seller ID открывается публичная страница wildberries.ru/seller/{seller_id} в headless Chromium.",
            "Браузер ждёт первоначальную отрисовку, затем постепенно прокручивает страницу, чтобы карточки подгрузились JavaScript-кодом WB.",
            "В каждом product-card parser читает data-nm-id, название и текст ценового блока.",
            "Если нужный nmID не найден на странице продавца, открывается его detail.aspx и цена читается со страницы конкретного товара.",
            "Из текста регулярным выражением извлекаются все суммы перед символом ₽. Первая найденная сумма считается текущей витринной ценой, максимальная — старой или базовой ценой.",
            "Скидка извлекается из фрагмента вида «−N%». Если процент в DOM не найден, используется 0.",
            "Результат нормализуется в price, discounted_price, discount, product_name, price_text и source.",
            "Товары, которые DOM не вернул, дочитываются через официальный Prices API; уже найденная DOM-цена не заменяется API-ценой.",
        ],
    )
    add_table(
        doc,
        ["Поле результата", "Как определяется"],
        [
            ["discounted_price", "первая сумма в отрисованном ценовом блоке — фактическая витринная цена"],
            ["price", "наибольшая найденная сумма; при одной сумме равна discounted_price"],
            ["discount", "целое N из «−N%»; если шаблон не найден — 0"],
            ["product_name", "название из DOM-карточки/заголовка; при наличии локальной статистики уточняется из неё"],
            ["source", "WB DOM seller, WB DOM detail либо WB Prices API для fallback"],
        ],
        widths=[4.0, 12.5],
        font_size=8.4,
    )
    add_note(
        doc,
        "Особенность витринной цены",
        "Публичная страница может показывать цену с кошельком WB, персональную или региональную цену. "
        "Репрайсер использует фактически найденную первую сумму как old_price. Поэтому перед применением "
        "правила обязателен preview и визуальная проверка нескольких товаров.",
        "warning",
    )

    doc.add_heading("12.3. Как поля формы влияют на расчёт", level=2)
    add_table(
        doc,
        ["Поле формы", "Использование backend"],
        [
            ["Кабинет (токен)", "определяет seller ID, набор товаров, права WB и кабинет, куда будет отправлена цена"],
            ["Стратегия", "выбирает исходную формулу: коридор, целевая маржа или пошаговое повышение к максимуму"],
            ["Артикулы WB", "ограничивают обработку конкретными nmID; пустое поле означает все известные товары токена"],
            ["Минимальная цена", "нижняя граница после расчёта; 0 означает отсутствие пользовательской нижней границы"],
            ["Максимальная цена", "верхняя граница; если она меньше min, backend автоматически приравнивает max к min"],
            ["Целевая маржа, %", "используется только стратегией target_margin; backend ограничивает значение диапазоном 0…95%"],
            ["Шаг цены", "прибавляется при raise_to_max; минимально допустимое значение — 1"],
            ["Макс. изменение, %", "ограничивает отклонение новой цены от текущей за один запуск; диапазон 1…80%"],
            ["Округление", "после лимита изменения задаёт окончание 9, 90, 99 либо обычное целое округление"],
            ["Сохранять скидку", "пересчитывает базовую цену так, чтобы после прежнего процента скидки получилась целевая витринная цена"],
            ["Включить ежечасный репрайсер", "разрешает реальную отправку из фоновой задачи; выключенное правило можно безопасно просматривать"],
        ],
        widths=[4.2, 12.3],
        font_size=8.1,
    )

    doc.add_heading("12.4. Подготовка исходных значений", level=2)
    add_formula(doc, "Старая цена = discounted_price, а если она равна 0 — price")
    add_formula(doc, "Старая базовая цена = price, а если она равна 0 — Старая цена")
    add_formula(doc, "Себестоимость = Закупочная цена + Упаковка + Прочие расходы")
    add_paragraph(
        doc,
        "Себестоимость берётся из настроек инструмента «Юнит-экономика» для того же артикула. "
        "Если старая цена не найдена или равна нулю, товар получает статус skipped: цена для него "
        "не рассчитывается и в WB не отправляется.",
    )

    doc.add_heading("12.5. Стратегии", level=2)
    add_table(
        doc,
        ["Стратегия", "Расчёт до ограничений"],
        [
            [
                "Коридор",
                "если old_price < min_price, target = min_price; если old_price > max_price, target = max_price; внутри коридора target = old_price",
            ],
            [
                "Поднять к максимуму",
                "target = min(max_price, old_price + price_step); если max_price = 0, потолком становится old_price и повышения не происходит",
            ],
            [
                "Целевая маржа",
                "если cost > 0: target = cost / (1 − target_margin/100); без себестоимости цена меняется только до min, когда old_price ниже min",
            ],
        ],
        widths=[4.0, 12.5],
    )

    doc.add_heading("12.6. Последовательность ограничений", level=2)
    add_steps(
        doc,
        [
            "Стратегия вычисляет предварительную target_price.",
            "Цена ограничивается снизу значением 1 рубль, затем min_price и max_price, если они заданы.",
            "Применяется максимальное процентное изменение относительно old_price.",
            "Полученное значение округляется выбранным режимом.",
            "После округления min/max применяются повторно, чтобы окончание цены не вывело её за коридор.",
            "Если абсолютная разница с old_price меньше 1 рубля, решение заменяется на hold и цена остаётся прежней.",
        ],
    )
    add_formula(doc, "Максимальная дельта = old_price × max_change_percent / 100")
    add_formula(
        doc,
        "После лимита: target = min(max(target, old_price − дельта), old_price + дельта)"
    )
    add_formula(
        doc,
        "После коридора: target = max(1, target, min_price); если max_price > 0, target = min(target, max_price)"
    )

    doc.add_heading("12.7. Округление", level=2)
    add_table(
        doc,
        ["Режим", "Формула и пример"],
        [
            ["Без специального окончания", "ROUND_HALF_UP до целого: 1234,6 → 1235"],
            ["Окончание 9", "floor(price / 10) × 10 + 9: 1234 → 1239; минимум 9"],
            ["Окончание 90", "floor(price / 100) × 100 + 90: 1234 → 1290; минимум 90"],
            ["Окончание 99", "floor(price / 100) × 100 + 99: 1234 → 1299; минимум 99"],
        ],
        widths=[5.0, 11.5],
    )

    doc.add_heading("12.8. Сохранение скидки и базовая цена WB", level=2)
    add_formula(
        doc,
        "new_base_price = target_price / (1 − discount/100), если 0 < discount < 95"
    )
    add_paragraph(
        doc,
        "Пример: целевая витринная цена 900 ₽ и сохранённая скидка 10% дают базовую цену "
        "900 / 0,90 = 1000 ₽. Базовая цена округляется до целого HALF_UP. Если флаг сохранения "
        "скидки выключен, скидка отсутствует либо равна 95% и более, new_base_price становится "
        "равной target_price, а в payload передаётся discount = 0.",
    )

    doc.add_heading("12.9. Preview, применение и лог", level=2)
    add_steps(
        doc,
        [
            "Кнопка «Предпросмотр» выполняет весь расчёт, но не отправляет upload/task в Wildberries.",
            "Кнопка «Применить сейчас» отправляет данные только для включённого правила и не demo-токена.",
            "В payload попадают только числовые nmID, не пропущенные решения и положительная new_base_price.",
            "Для каждого товара отправляются nmID, целая базовая price и целый discount.",
            "Если правило выключено, реальный запуск получает status=skipped. Ошибка WB сохраняется как status=error.",
            "По каждому артикулу создаётся RepricerLog: старые и новые цены, скидка, решение, себестоимость, расчётная маржа и источник цены.",
            "Включённые правила Celery запускает каждый час на нулевой минуте.",
        ],
    )
    add_formula(
        doc,
        "Расчётная маржа = (target_price − Себестоимость) / target_price × 100%, если обе величины больше 0"
    )
    add_note(
        doc,
        "Обязательная безопасность",
        "сначала запускать preview, задать min/max и небольшой max_change_percent. WB может поместить "
        "товар в карантин цен при аномальном снижении. Текущая реализация принимает успешную постановку "
        "задачи upload как результат, но не опрашивает отдельный финальный статус применения цены.",
        "warning",
    )


def add_feedback(doc: Document) -> None:
    add_tool_intro(
        doc,
        "13",
        "Автоответы на отзывы",
        "Инструмент получает неотвеченные отзывы, фильтрует их по рейтингу и публикует случайный ответ "
        "из настроенного пула шаблонов.",
        "Отзывы и вопросы — Read and Write",
        "src/pages/ReviewsAutoReply.jsx",
        "feedback_tools/views.py, feedback_tools/services.py, feedback_tools/tasks.py",
    )
    doc.add_heading("13.1. Правило", level=2)
    add_bullets(
        doc,
        [
            "включённые рейтинги, например только 4–5 звёзд;",
            "общий пул шаблонов ответа;",
            "необязательный отдельный пул для конкретного артикула;",
            "суточный лимит публикаций;",
            "preview-режим и флаг активности.",
        ]
    )
    doc.add_heading("13.2. Алгоритм", level=2)
    add_steps(
        doc,
        [
            "Посчитать уже отправленные ответы за скользящие последние 24 часа.",
            "Вычислить доступный остаток лимита.",
            "Запросить неотвеченные отзывы с запасом: не меньше 100 и примерно до пяти лимитов, но не более 5000.",
            "Оставить отзывы нужного рейтинга и исключить уже обработанные по локальному логу.",
            "Перемешать кандидатов, выбрать пул артикула либо общий пул и случайный шаблон.",
            "В preview создать диагностический лог без POST в WB; в рабочем режиме отправить ответ.",
        ]
    )
    add_formula(doc, "Доступно сегодня = max(0, Суточный лимит − Ответы за последние 24 часа)")
    add_bullets(
        doc,
        [
            "Плановая задача проверяет активные правила каждые 15 минут.",
            "Лог предотвращает повторный ответ одной и той же системой.",
            "Если пул артикула задан, он имеет приоритет над общим пулом.",
        ]
    )
    add_note(
        doc,
        "Это не генеративный ИИ",
        "текущая версия не анализирует смысл текста и не пишет индивидуальный ответ. Она случайно "
        "выбирает заранее подготовленный шаблон. Нужны нейтральные формулировки, подходящие любому отзыву "
        "в выбранной категории рейтинга.",
        "warning",
    )


def add_traffic_payments(doc: Document) -> None:
    add_tool_intro(
        doc,
        "14",
        "Трафик",
        "Административный раздел показывает уникальных браузерных посетителей и конверсии регистрации/входа по UTM и referer.",
        "WB-токен не требуется; доступ staff",
        "src/pages/TrafficDashboard.jsx",
        "middleware/traffic_tracking.py, trafic_statistic, accounts/utils/traffic_analysis.py",
    )
    add_bullets(
        doc,
        [
            "React-клиент передаёт стабильный UUID посетителя и фактический landing page, поэтому UTM не теряются за API URL;",
            "middleware фиксирует source, medium, campaign, term, content, referer, IP, user-agent и временные метки;",
            "в отчёт попадают только запросы SPA с валидным UUID и обычным браузерным user-agent; известные боты, headless-клиенты и сервисные запросы исключаются;",
            "один visitor UUID или авторизованный пользователь считается одним человеком, а не числом API-запросов или сессий;",
            "источник первого входа сохраняется как источник привлечения, last_activity отражает последнюю активность;",
            "регистрация/авторизация может помечать визит как конверсионный;",
            "раздел нужен для оценки каналов, а не для управления кабинетом WB.",
        ]
    )
    add_note(
        doc,
        "Персональные данные",
        "IP и user-agent следует обрабатывать по политике конфиденциальности, ограничивать срок хранения "
        "и доступ сотрудников.",
        "warning",
    )

    add_tool_intro(
        doc,
        "15",
        "Подписка и платежи",
        "Платёжный контур создаёт платёж T-Банк, принимает подтверждение и активирует доступ пользователя "
        "на срок выбранного тарифа.",
        "WB-токен не требуется",
        "src/pages/Payments.jsx",
        "payments/views.py, payments/tasks.py, payments/models.py",
    )
    add_table(
        doc,
        ["Тариф", "Стоимость", "Срок"],
        [
            ["Начальный", "990 ₽", "30 дней"],
            ["Расширенный", "1490 ₽", "30 дней"],
        ],
        widths=[5.5, 5.0, 6.0],
    )
    add_bullets(
        doc,
        [
            "Созданный платёж сначала имеет ожидающий статус.",
            "Webhook/return после подтверждения активирует или продлевает подписку.",
            "Неподтверждённый ожидающий платёж может быть удалён.",
            "В 00:00 проверяются истёкшие подписки; в 01:00 деактивируются истёкшие пользователи.",
            "Идемпотентность webhook критична: повторное уведомление не должно повторно начислять период.",
        ]
    )


def add_parser(doc: Document) -> None:
    doc.add_heading("16. Парсинг кабинета/витрины продавца", level=1)
    add_paragraph(
        doc,
        "В проекте есть вспомогательный DOM-парсер Wildberries на Selenium/Chromium. Он открывает "
        "публичную страницу продавца вида wildberries.ru/seller/{seller_id}, собирает товары и при "
        "необходимости открывает страницы отдельных товаров.",
    )
    add_bullets(
        doc,
        [
            "Источник публичный и не требует WB Personal token.",
            "Парсер полезен для получения текущих витринных данных, которых нет в выбранном API-отчёте.",
            "Он зависит от HTML/JavaScript-разметки Wildberries и браузера Chromium.",
            "На малом сервере Chromium является одной из самых тяжёлых операций по RAM и CPU.",
            "Возможны CAPTCHA, rate limit, геозависимые цены и временные расхождения с кабинетом.",
            "Пример проверяемой витрины: https://www.wildberries.ru/seller/92041.",
        ]
    )
    add_note(
        doc,
        "Результат проверки витрины 92041",
        "запуск парсинга этой ссылки вернул данные из DOM отрисованной публичной страницы через Chromium, "
        "а не результат официального WB API. Репрайсер также использует DOM первым источником, а официальный "
        "Prices API — только резервом для отсутствующих товаров или при отказе браузерного парсера.",
    )


def add_operations(doc: Document) -> None:
    doc.add_heading("17. Фоновые задачи и расписание", level=1)
    add_table(
        doc,
        ["Время, МСК", "Задача", "Назначение"],
        [
            ["01:00 ежедневно", "process_users_in_batches", "сбор дневной статистики пользователей"],
            ["00:00 ежедневно", "deleter_statics", "удаление статистики старше 365 дней"],
            ["00:00 ежедневно", "check_expired_subscriptions", "проверка окончания подписок"],
            ["01:00 ежедневно", "deactivate_expired_users", "деактивация просроченных пользователей"],
            ["каждый час, :00", "cleanup_stale_batch_status", "очистка зависших batch-статусов"],
            ["каждый час, :00", "run_hourly_repricer", "активные правила репрайсера"],
            ["каждый час, :10", "process_enabled_autobidder_rules", "активные правила автобиддера"],
            ["каждый час, :20", "process_enabled_seo_trackers", "замер SEO-позиций"],
            ["каждые 10 минут", "get_batch_processing_metrics", "метрики пакетной обработки"],
            ["каждые 15 минут", "process_enabled_auto_reply_rules", "автоответы"],
            ["каждую минуту", "process_due_ab_tests", "переходы автомата A/B-тестов"],
        ],
        widths=[3.5, 6.2, 6.8],
        font_size=7.9,
    )
    add_bullets(
        doc,
        [
            "Timezone Celery — Europe/Moscow; UTC отключён.",
            "Задачи подтверждаются после выполнения (acks_late) и могут быть возвращены в очередь при потере worker.",
            "Общий hard time limit — 30 минут, soft limit — около 28 минут 20 секунд.",
            "Worker по умолчанию использует concurrency=2, перерабатывается после 50 задач или достижения ограничения памяти.",
            "Redis visibility timeout установлен 7200 секунд.",
        ]
    )
    add_note(
        doc,
        "Эксплуатация",
        "если web работает, а worker или beat остановлен, интерфейс откроется, но ежедневная статистика, "
        "автоматические правила и A/B-ротация перестанут выполняться.",
        "warning",
    )

    doc.add_heading("18. S3 Object Storage", level=1)
    add_bullets(
        doc,
        [
            "Django переключается на S3-совместимое хранилище через переменные окружения.",
            "Bucket рекомендуется оставлять приватным; приложению выдаются статические ключи сервисного аккаунта.",
            "Включена генерация подписанных URL, срок подписи по текущей настройке — 3600 секунд.",
            "Перезапись файлов с одинаковым именем отключена; имена A/B-вариантов содержат UUID.",
            "Cache-Control объектов рассчитан примерно на 86400 секунд.",
            "FileField используется для A/B-вариантов и для каждой новой загрузки медиа инструмента «Карточки».",
            "История карточек хранит SHA-256 и состояние stored/uploaded/failed, поэтому неудачный ответ WB не уничтожает исходную версию.",
        ]
    )
    doc.add_heading("18.1. Минимальные права сервисного аккаунта", level=2)
    add_bullets(
        doc,
        [
            "чтение объектов нужного bucket;",
            "запись объектов;",
            "удаление объектов, если приложение должно очищать варианты/историю;",
            "получение списка объектов — только если это требуется операциям обслуживания.",
        ]
    )
    add_note(
        doc,
        "Секреты",
        "S3_ACCESS_KEY_ID и S3_SECRET_ACCESS_KEY должны находиться только в защищённой GitLab variable APP_STG "
        "и в серверном env-файле с правами 600. Их нельзя помещать в .env.example и DOCX.",
        "warning",
    )

    doc.add_heading("19. Stage-развёртывание", level=1)
    add_paragraph(
        doc,
        "Backend и frontend собираются независимо в GitLab Container Registry. Self-managed runner выполняет "
        "pipeline, а deploy-job по SSH обновляет файлы/образы на stage-сервере.",
    )
    add_table(
        doc,
        ["Контейнер", "Назначение", "Публичный порт"],
        [
            ["backend-web-1", "Django API и health-check", "напрямую не публикуется"],
            ["backend-worker-1", "Celery worker", "нет"],
            ["backend-beat-1", "Celery scheduler", "нет"],
            ["backend-db-1", "PostgreSQL", "нет"],
            ["backend-redis-1", "Redis", "нет"],
            ["frontend", "React static + внутренний Nginx", "8080 на хосте"],
            ["host Nginx", "TLS и reverse proxy stg.glado.systems", "80/443"],
        ],
        widths=[4.2, 8.8, 3.5],
    )
    add_bullets(
        doc,
        [
            "Ветка develop предназначена для stage и запуска pipeline.",
            "Ветка master оставлена пустой/production-заготовкой и не должна автоматически разворачивать stage.",
            "APP_STG — обычная многострочная GitLab variable; job преобразует её в временный env-файл.",
            "SSH_PRIVATE_KEY удобнее хранить как File variable; если используется обычная variable, job должен записать её содержимое в файл корректного формата.",
            "SSH_KNOWN_HOSTS может быть обычной многострочной variable, но job должен использовать printf, а не cp значения как пути.",
        ]
    )


def add_security_and_limits(doc: Document) -> None:
    doc.add_heading("20. Безопасность", level=1)
    add_table(
        doc,
        ["Риск", "Контроль"],
        [
            ["Утечка WB-токена", "шифрование поля, маскирование секретов, запрет логирования"],
            ["Компрометация S3", "отдельный сервисный аккаунт, минимальные права, ротация ключей"],
            ["Ошибочное массовое изменение", "preview, лимиты, min/max, журнал действий"],
            ["Повтор webhook", "идемпотентная проверка статуса платежа"],
            ["Небезопасный upload", "проверка размера/типа, уникальные имена, приватный bucket"],
            ["Подмена SSH-сервера", "фиксированный known_hosts и проверка host key"],
            ["Доступ к административным данным", "staff-проверка и JWT"],
            ["Удаление данных", "soft delete токена и резервные копии PostgreSQL/S3"],
        ],
        widths=[5.2, 11.3],
        font_size=8.3,
    )
    add_note(
        doc,
        "Парольный SSH",
        "парольный вход на сервер разрешён по требованию владельца, но CI/CD должен использовать отдельный "
        "deploy-ключ. Для root предпочтительно оставить ключи, а пароль использовать только как аварийный канал.",
        "warning",
    )

    doc.add_heading("21. Известные ограничения текущей реализации", level=1)
    add_table(
        doc,
        ["Область", "Ограничение", "Рекомендация"],
        [
            [
                "Права WB",
                "Read Only глобален для JWT, смешанный режим категорий невозможен",
                "один token Read and Write с шестью категориями либо разделение на несколько токенов в будущем",
            ],
            [
                "Репрайсер",
                "нет polling финального статуса price upload",
                "добавить контроль очереди/ошибок применения цены",
            ],
            [
                "Автобиддер",
                "daily_budget не ограничивает выполнение",
                "добавить проверку расхода и автоматическую остановку",
            ],
            [
                "Автобиддер",
                "old bid может быть min_bid правила",
                "перед решением читать фактическую ставку кампании",
            ],
            [
                "SEO",
                "публичный search endpoint нестабилен",
                "rate limiting, retry/backoff и сигнал «источник недоступен»",
            ],
            [
                "Остатки",
                "справочник склад→кластер статический",
                "версионировать и регулярно актуализировать mapping",
            ],
            [
                "Автоответы",
                "случайный шаблон без анализа содержания",
                "добавить правила по словам/тональности и ручную модерацию",
            ],
            [
                "Малый сервер",
                "Chromium и параллельные Celery-задачи могут исчерпать RAM",
                "лимиты контейнеров, swap, последовательный парсинг или отдельный worker",
            ],
        ],
        widths=[3.0, 6.6, 6.9],
        font_size=7.6,
    )


def add_troubleshooting(doc: Document) -> None:
    doc.add_heading("22. Диагностика типовых ошибок", level=1)
    add_table(
        doc,
        ["Симптом", "Вероятная причина", "Проверка/действие"],
        [
            [
                "401 token scope not allowed",
                "нет категории либо токен глобально Read Only",
                "проверить JWT категории, перевыпустить Read and Write",
            ],
            [
                "Карточки читаются, но фото не меняется",
                "нет Content write или WB ещё обрабатывает CDN",
                "проверить scope, ответ API и дождаться публикации",
            ],
            [
                "Репрайсер не запускается",
                "нет Prices and Discounts либо не найден DOM-price",
                "проверить категорию, preview-лог и доступность Chromium",
            ],
            [
                "Автоответы получают 401/403",
                "нет Feedbacks and Questions",
                "перевыпустить токен и проверить правило",
            ],
            [
                "Pipeline pending",
                "runner/tag/protected branch не совпадают",
                "проверить runner online, tag glado-stage и доступ protected jobs",
            ],
            [
                "SSH error in libcrypto",
                "приватный ключ записан с неверными переносами/форматом",
                "использовать File variable или printf с удалением CR",
            ],
            [
                "cp SSH_KNOWN_HOSTS: no such file",
                "обычная variable ошибочно используется как путь",
                "printf '%s\\n' \"$SSH_KNOWN_HOSTS\" > ~/.ssh/known_hosts",
            ],
            [
                "Web работает, автоматизация нет",
                "worker/beat остановлены",
                "docker ps/logs; проверить Redis и Celery процессы",
            ],
            [
                "A/B интервал no_activity",
                "нет показов или источник вернул нулевые счётчики",
                "проверить кампанию, nmID, статус и рекламный трафик",
            ],
            [
                "A/B отрицательная дельта",
                "сброс/перерасчёт накопительных счётчиков",
                "исключить интервал и повторить при стабильном источнике",
            ],
            [
                "Парсер seller не завершился",
                "CAPTCHA, DOM изменён, мало RAM",
                "логи Chromium, память, timeout, повтор с backoff",
            ],
        ],
        widths=[4.4, 5.5, 6.6],
        font_size=7.6,
    )

    doc.add_heading("22.1. Минимальный health-check после деплоя", level=2)
    add_steps(
        doc,
        [
            "Проверить HTTPS главной страницы и /health/ backend.",
            "Проверить регистрацию/вход и refresh JWT.",
            "Проверить добавление токена без вывода его значения в лог.",
            "Открыть список товаров токена.",
            "Запустить чтение воронки и остатков.",
            "Запустить preview репрайсера, автобиддера и автоответов.",
            "Проверить загрузку тестового A/B-файла в приватный S3.",
            "Проверить worker и beat, затем дождаться перехода тестовой Celery-задачи.",
            "Проверить PostgreSQL backup и возможность восстановления.",
        ]
    )


def add_appendices(doc: Document) -> None:
    doc.add_heading("23. Карта внешних WB API по инструментам", level=1)
    add_table(
        doc,
        ["Категория", "Примеры endpoint", "Использование"],
        [
            ["Контент", "content/v2/get/cards/list", "список и чтение карточек"],
            ["Контент", "content/v2/cards/update", "редактирование карточки"],
            ["Контент", "content/v3/media/file", "загрузка файла изображения/видео"],
            ["Контент", "content/v3/media/save", "сохранение порядка медиагалереи"],
            ["Аналитика", "api/analytics/v3/sales-funnel/products/history", "воронка товара"],
            ["Аналитика", "api/v2/search-report/product/search-texts", "поисковые фразы"],
            ["Аналитика", "api/v2/nm-report/downloads", "асинхронные аналитические отчёты"],
            ["Аналитика", "api/analytics/v1/stocks-report/wb-warehouses", "остатки по складам"],
            ["Статистика", "api/v1/supplier/orders", "заказы"],
            ["Статистика", "api/v1/supplier/sales", "продажи/выкупы"],
            ["Статистика", "api/v1/supplier/stocks", "legacy fallback остатков"],
            ["Продвижение", "promotion/count, promotion/adverts", "список и параметры кампаний"],
            ["Продвижение", "fullstats", "показы, клики, затраты и заказы"],
            ["Продвижение", "PATCH bids", "изменение ставок автобиддером"],
            ["Цены и скидки", "list/goods/filter", "чтение цен"],
            ["Цены и скидки", "upload/task", "загрузка новых цен/скидок"],
            ["Отзывы и вопросы", "feedbacks", "чтение отзывов и публикация ответа"],
        ],
        widths=[3.2, 6.8, 6.5],
        font_size=7.2,
    )

    doc.add_heading("24. Карта исходного кода", level=1)
    add_table(
        doc,
        ["Инструмент", "Backend", "Frontend"],
        [
            ["Токены", "api_tokens/", "src/pages/Tokens.jsx"],
            ["Воронка", "statistics_app/", "src/pages/Statistics.jsx"],
            ["Рабочка", "statistics_app/", "src/pages/Rabochka.jsx"],
            ["Остатки", "leftovers/", "src/pages/Leftovers.jsx"],
            ["Карточки", "product_cards/", "src/pages/ProductCards.jsx"],
            ["Юнит-экономика", "unit_economics/", "src/pages/UnitEconomics.jsx"],
            ["Поиск и SEO", "search_tools/", "src/pages/SearchSeo.jsx"],
            ["Автобиддер", "promotion_tools/", "src/pages/AutobidderTool.jsx"],
            ["A/B-тест", "ab_tests/", "src/pages/ABTestsTool.jsx"],
            ["Репрайсер", "price_tools/", "src/pages/RepricerTool.jsx"],
            ["Автоответы", "feedback_tools/", "src/pages/ReviewsAutoReply.jsx"],
            ["Трафик", "trafic_statistic/ + middleware/", "src/pages/TrafficDashboard.jsx"],
            ["Платежи", "payments/", "src/pages/Payments.jsx"],
            ["Общие WB-клиенты", "common/wb_api.py, common/wb_dom_parser.py", "—"],
        ],
        widths=[3.6, 7.2, 5.7],
        font_size=7.8,
    )

    doc.add_heading("25. Глоссарий", level=1)
    add_table(
        doc,
        ["Термин", "Определение"],
        [
            ["nmID", "числовой артикул товара Wildberries"],
            ["vendorCode", "артикул продавца внутри карточки"],
            ["CTR", "доля кликов от показов"],
            ["CR1", "конверсия клика/открытия в корзину"],
            ["CR2", "конверсия корзины в заказ"],
            ["CPC", "стоимость клика"],
            ["CPO", "стоимость заказа"],
            ["CPM", "стоимость тысячи показов"],
            ["ДРР", "доля рекламных расходов в выручке/заказах"],
            ["Cart Rate", "доля добавлений в корзину от показов"],
            ["Celery worker", "процесс, исполняющий фоновые задания"],
            ["Celery beat", "планировщик периодических заданий"],
            ["S3", "объектное хранилище файлов с S3-совместимым API"],
            ["Snapshot", "зафиксированное состояние данных на момент времени"],
            ["Preview", "расчёт и логирование без отправки изменения в WB"],
            ["JWT scope", "набор категорий и режим доступа, закодированный в токене"],
        ],
        widths=[4.0, 12.5],
        font_size=8.2,
    )

    doc.add_heading("26. Контрольный чек-лист владельца", level=1)
    add_bullets(
        doc,
        [
            "Новый WB token создан в Read and Write с шестью обязательными категориями.",
            "Старый токен отозван после успешной проверки нового.",
            "GitLab APP_STG защищена, скрыта и доступна только develop protected branch.",
            "S3 bucket приватный, ключи принадлежат отдельному сервисному аккаунту.",
            "Backend web/worker/beat, PostgreSQL, Redis и frontend находятся в состоянии healthy/running.",
            "Есть ежедневная резервная копия PostgreSQL и политика хранения S3.",
            "Все автоматизаторы сначала проверены в preview.",
            "Для A/B-теста зафиксирована исходная галерея и назначен ответственный за визуальную проверку возврата.",
            "Публичный parser и SEO tracker мониторятся отдельно от официальных API.",
            "После каждого изменения WB API повторяется smoke-test затронутого инструмента.",
        ]
    )

    doc.add_heading("27. Источники", level=1)
    sources = [
        ("Wildberries: общая информация API и категории токенов", "https://dev.wildberries.ru/openapi/api-information"),
        ("Wildberries: работа с товарами, карточками, медиа, ценами", "https://dev.wildberries.ru/openapi/work-with-products/"),
        ("Wildberries: API продвижения", "https://dev.wildberries.ru/openapi/promotion/"),
        ("Wildberries: отзывы и вопросы", "https://dev.wildberries.ru/ru/openapi/user-communication"),
        (
            "Wildberries: первый API-запрос и типовые ошибки авторизации",
            "https://dev.wildberries.ru/knowledge-base/articles/019d50e0-4cd1-7756-809a-274ac5498b6d/pervyi-zapros-k-wb-api",
        ),
        ("Исходный код backend", r"C:\my_projects\glado"),
        ("Исходный код frontend", r"C:\my_projects\glado-frontend"),
    ]
    for title, url in sources:
        p = doc.add_paragraph(style="List Bullet")
        if url.startswith("http"):
            add_hyperlink(p, title, url)
        else:
            p.add_run(f"{title}: {url}")

    add_note(
        doc,
        "Актуальность",
        "WB API изменяется. Перед production-изменением цен, ставок, карточек и ответов следует сверять "
        "endpoint, лимиты и категории с текущей официальной документацией.",
        "warning",
    )


def add_back_cover(doc: Document) -> None:
    section = doc.add_section(WD_SECTION.NEW_PAGE)
    section.top_margin = Inches(2.6)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("GlaDO SYSTEM")
    run.font.name = "Arial"
    run.font.bold = True
    run.font.size = Pt(26)
    run.font.color.rgb = RGBColor.from_string(DARK)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("Аналитика и автоматизация продавца Wildberries")
    run.font.name = "Arial"
    run.font.size = Pt(12)
    run.font.color.rgb = RGBColor.from_string(ACCENT)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("Документ сформирован из фактической реализации проекта • 16.07.2026")
    run.font.name = "Arial"
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor.from_string(GRAY)


def build_document(output_path: Path) -> None:
    doc = Document()
    configure_document(doc)
    doc.core_properties.title = "GlaDO SYSTEM — подробная документация"
    doc.core_properties.subject = "Инструменты, алгоритмы, формулы, WB API, S3 и эксплуатация"
    doc.core_properties.author = "GlaDO SYSTEM"
    doc.core_properties.keywords = "GlaDO, Wildberries, WB API, аналитика, A/B-тест, репрайсер"
    doc.core_properties.comments = "Сформировано без секретов и значений токенов."

    add_title(doc)
    add_toc(doc)
    add_intro_sections(doc)
    add_token_section(doc)
    add_statistics(doc)
    add_rabochka(doc)
    add_leftovers(doc)
    add_cards(doc)
    add_unit_economics(doc)
    add_search_seo(doc)
    add_autobidder(doc)
    add_ab_tests(doc)
    add_repricing(doc)
    add_feedback(doc)
    add_traffic_payments(doc)
    add_parser(doc)
    add_operations(doc)
    add_security_and_limits(doc)
    add_troubleshooting(doc)
    add_appendices(doc)
    add_back_cover(doc)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(output_path)


def main() -> int:
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUTPUT
    build_document(output)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
