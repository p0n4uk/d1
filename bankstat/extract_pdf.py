"""Извлечение таблиц из PDF с локальным OCR и привязкой ячеек к страницам оригинала."""

from io import BytesIO
from decimal import Decimal, InvalidOperation
import math
import re
import time
from types import SimpleNamespace

import pdfplumber

from . import ocr
from .pdf_layouts import PdfStatement, extract_recognised
from .domain import Issue, RawRow, RawStatement, SourceRef
from .row_labels import (DOCUMENT_DATE_ALIASES, DOCUMENT_NUMBER_ALIASES, POSTING_DATE_ALIASES,
                         column_label, has_posting_date_data, is_total_label, is_total_row)


MAX_PAGES = 150
DEFAULT_TIMEOUT_SECONDS = 30.0
HEADER_TOKENS = {*POSTING_DATE_ALIASES, *DOCUMENT_DATE_ALIASES, *DOCUMENT_NUMBER_ALIASES,
                 "amount", "purpose", "account", "сумма", "назначение", "счет", "счёт"}


class _PdfTimeout(Exception):
    pass


def render_pdf_page(data: bytes, page_number: int, *, detail: bool = False) -> tuple[bytes, float, float, int]:
    """Возвращает PNG, размеры страницы в точках PDF и число страниц. Нумерация начинается с 1."""
    if page_number < 1 or page_number > MAX_PAGES:
        raise ValueError("Недопустимый номер страницы")
    with pdfplumber.open(BytesIO(data)) as pdf:
        count = len(pdf.pages)
        if count > MAX_PAGES or page_number > count:
            raise ValueError("Страница вне допустимого диапазона")
        page = pdf.pages[page_number - 1]
        if page.width <= 0 or page.height <= 0 or max(page.width, page.height) > 5000:
            raise ValueError("Недопустимый размер страницы")
        scale, max_side = (2.0, 1800) if detail else (1.0, 1200)
        resolution = 72 * min(scale, max_side / max(page.width, page.height))
        with ocr.RENDER_LOCK:
            image = page.to_image(resolution=resolution, force_mediabox=detail).original
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue(), float(page.width), float(page.height), count


_DATE = re.compile(r"\d{2}\.\d{2}\.\d{4}")
_ANY_DATE = re.compile(r"\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2}")
_SPACES = "   "
_MONEY = re.compile(rf"[+\-−]?\d{{1,3}}(?:[{_SPACES}]\d{{3}})+(?:[.,]\d{{1,2}})?|[+\-−]?\d+(?:[.,]\d{{1,2}})?")
MARKER_TEXT_LIMIT = 4000


def _money(text: str) -> Decimal | None:
    compact = re.sub(r"[\s  ]", "", text).replace(",", ".")
    if not re.fullmatch(r"[+-]?\d+(?:\.\d{1,2})?", compact):
        return None
    try:
        return Decimal(compact)
    except InvalidOperation:
        return None


def _words_bbox(words: list[dict]) -> tuple[float, float, float, float] | None:
    if not words:
        return None
    return (min(word["x0"] for word in words), min(word["top"] for word in words),
            max(word["x1"] for word in words), max(word["bottom"] for word in words))


def _words_text(words: list[dict]) -> str:
    """Собирает текст с переносами в порядке чтения."""
    lines: list[list[dict]] = []
    for word in sorted(words, key=lambda item: (item["top"], item["x0"])):
        if not lines or abs(lines[-1][0]["top"] - word["top"]) > 2:
            lines.append([word])
        else:
            lines[-1].append(word)
    return "\n".join(" ".join(item["text"] for item in sorted(line, key=lambda word: word["x0"]))
                     for line in lines)


def pick_metadata_value(field: str, text: str) -> str | None:
    """Выделяет значение реквизита, даже если в размеченную область попала его подпись."""
    if field in ("period_start", "period_end"):
        dates = _ANY_DATE.findall(text)
        return (dates[0] if field == "period_start" else dates[-1]) if dates else None
    if field in ("opening_balance", "closing_balance", "total_income", "total_expense"):
        without_dates = _ANY_DATE.sub(" ", text)
        amounts = [item.strip() for item in _MONEY.findall(without_dates)]
        with_cents = [item for item in amounts if re.search(r"[.,]\d{2}$", item)]
        chosen = (with_cents or amounts or [None])[0]
        return chosen.replace("−", "-") if chosen else None
    if field == "account":
        found = re.search(r"\d{20}", re.sub(r"[\s  ]", "", text))
        return found.group(0) if found else None
    value = " ".join(text.split())
    return value or None


def _in_region(word: dict, bbox) -> bool:
    x = (word["x0"] + word["x1"]) / 2
    y = (word["top"] + word["bottom"]) / 2
    return bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]


def _extract_metadata_regions(raw: RawStatement, pdf, config: dict, deadline: float,
                              preview_pages: int | None) -> None:
    regions = config.get("metadata_regions") or {}
    for field, region in regions.items():
        _check_deadline(deadline)
        bbox, page_number = (region, 1) if isinstance(region, list) else (region["bbox"], region.get("page", 1))
        if page_number == -1:
            if preview_pages is not None:
                continue
            page_number = len(pdf.pages)
        if not 1 <= page_number <= len(pdf.pages) or (preview_pages and page_number > preview_pages):
            continue
        words = [word for word in pdf.pages[page_number - 1].extract_words() if _in_region(word, bbox)]
        text = _words_text(words)
        value = pick_metadata_value(field, text)
        if value is None:
            raw.issues.append(Issue("metadata_region_empty", "warning", "field",
                                    f"В отмеченной области не найдено значение {field}",
                                    _source(page_number, 0, field, tuple(bbox))))
            continue
        raw.metadata[field] = value
        raw.metadata_sources[field] = _source(page_number, 0, field, _words_bbox(words))


def _extract_metadata_labels(raw: RawStatement, page, config: dict, page_number: int, deadline: float) -> None:
    labels = config.get("metadata_labels", {})
    if not isinstance(labels, dict) or not labels:
        return
    for line in page.extract_text_lines():
        _check_deadline(deadline)
        content = line["text"].strip()
        for field, label in labels.items():
            if not isinstance(label, str) or field in raw.metadata:
                continue
            if content.casefold().startswith(label.casefold()):
                value = content[len(label):].strip(" :\t")
                if value:
                    raw.metadata[field] = value
                    raw.metadata_sources[field] = _source(page_number, 0, field,
                        (line["x0"], line["top"], line["x1"], line["bottom"]))


def _with_ocr(pdf, raw, data, deadline, preview_pages):
    """Заменяет только сканы без текстового слоя, сохраняя номера страниц и координаты PDF."""
    pages = list(pdf.pages)
    for index, page in enumerate(pages):
        if preview_pages is not None and index >= preview_pages:
            break
        _check_deadline(deadline)
        if page.chars or not page.images:
            continue
        source = SourceRef("pdf", page=index + 1)
        try:
            scanned = ocr.read_page(page, deadline, data, index + 1)
        except TimeoutError as exc:
            raise _PdfTimeout from exc
        except ocr.OcrError as exc:
            raw.complete = False
            raw.issues.append(Issue("ocr_unavailable", "error", "page", str(exc), source))
            continue
        pages[index] = scanned
        uncertain = sum(word["confidence"] < 65 for word in scanned.chars)
        message = f"Страница {index + 1} распознана локально (OCR). Сверьте даты, суммы и направления с оригиналом."
        if uncertain:
            message += f" Фрагментов с низкой уверенностью: {uncertain}."
        raw.issues.append(Issue("ocr_review", "warning", "page", message, source))
    return SimpleNamespace(pages=pages)


def _ocr_table(page, config):
    """Ищет таблицу по заголовкам: без них нельзя надёжно отличить суммы от других чисел."""
    # Объединяем слова одной подписи, не склеивая соседние известные заголовки.
    labels = HEADER_TOKENS | {"дебет", "кредит", "приход", "расход", "поступление", "списание",
                              "валюта", "остаток", "номер", "purpose", "balance", "currency",
                              "payment", "description", "payee", "payer", "credit", "debit"}
    labels.update(str(name).casefold() for name in config.get("header_labels", []))
    for index, line in enumerate(page.lines):
        groups = []
        for word in line:
            text = word["text"].strip().casefold()
            if (not groups or text in labels or
                    word["x0"] - groups[-1][-1]["x1"] > max(5, word["bottom"] - word["top"])):
                groups.append([])
            groups[-1].append(word)
        headers = [" ".join(word["text"] for word in group) for group in groups]
        if not _is_header(headers, config):
            continue
        if len(set(header.casefold() for header in headers)) != len(headers):
            return None
        bounds = [0.0]
        for left, right in zip(groups, groups[1:]):
            # Дата часто шире заголовка, поэтому границу отсчитываем от следующего столбца.
            gap = max(0, right[0]["x0"] - left[-1]["x1"])
            bounds.append(right[0]["x0"] - min(12.0, gap / 2))
        bounds.append(page.width + 1)
        values = [headers]
        rows = [SimpleNamespace(bbox=_words_bbox(line), cells=[_words_bbox(g) for g in groups])]
        for words in page.lines[index + 1:]:
            cells, cell_words = _split_line(words, bounds)
            values.append(cells)
            rows.append(SimpleNamespace(bbox=_words_bbox(words), cells=[_words_bbox(g) for g in cell_words]))
        return SimpleNamespace(extract=lambda: values, rows=rows)
    return None


def _split_line(line, bounds):
    groups: list[list[dict]] = [[] for _ in range(len(bounds) - 1)]
    for word in line:
        for index, (left, right) in enumerate(zip(bounds, bounds[1:])):
            if left <= word["x0"] < right:
                groups[index].append(word)
                break
    return ([" ".join(word["text"] for word in sorted(group, key=lambda item: item["x0"]))
             for group in groups], groups)


def _manual_lines(words: list[dict], bounds: list[float]) -> list[tuple[list[str], list[list[dict]]]]:
    lines: list[list[dict]] = []
    for word in sorted(words, key=lambda item: (item["top"], item["x0"])):
        if not lines or abs(lines[-1][0]["top"] - word["top"]) > 2:
            lines.append([word])
        else:
            lines[-1].append(word)
    return [_split_line(line, bounds) for line in lines]


def _extract_manual_layout(pdf, raw: RawStatement, config: dict, deadline: float,
                           *, preview_pages: int | None = None) -> None:
    """Разбирает строки по границам столбцов, которые пользователь задал в шаблоне."""
    column_map = config.get("column_map", {})
    names = config.get("column_names")
    row_start = config.get("row_start_columns")
    continuation = config.get("continuation_columns")
    max_height = config.get("max_row_height")
    skipped_lines = 0
    pages = pdf.pages if preview_pages is None else pdf.pages[:preview_pages]
    for page_number, page in enumerate(pages, 1):
        _check_deadline(deadline)
        if not page.chars:
            raw.issues.append(Issue("pdf_page_without_text", "error", "page",
                                    "Страница PDF не содержит текстового слоя", SourceRef("pdf", page=page_number)))
            raw.complete = False
            continue
        _extract_metadata_labels(raw, page, config, page_number, deadline)
        bbox = config["first_page_bbox"] if page_number == 1 and config.get("first_page_bbox") else config["table_bbox"]
        bounds = [bbox[0], *config["column_splits"], bbox[2]]
        if not (0 <= bbox[0] < bbox[2] <= page.width and 0 <= bbox[1] < bbox[3] <= page.height):
            raw.issues.append(Issue("invalid_table_bbox", "error", "page",
                                    "Область таблицы выходит за страницу", SourceRef("pdf", page=page_number)))
            raw.complete = False
            continue
        region = page.crop(tuple(bbox))
        lines = ([_split_line(line, bounds) for line in region.lines] if isinstance(region, ocr.OcrPage)
                 else _manual_lines(region.extract_words(), bounds))
        header_index = next((index for index, (cells, _) in enumerate(lines)
                             if _is_header(cells, config)), None)
        if not raw.headers:
            if names:
                raw.headers = list(names)
            elif header_index is None:
                raw.headers = [f"Столбец {index + 1}" for index in range(len(bounds) - 1)]
            else:
                raw.headers = [cell or f"Столбец {index + 1}"
                               for index, cell in enumerate(lines[header_index][0])]
            if len(set(raw.headers)) != len(raw.headers):
                raw.issues.append(Issue("duplicate_headers", "error", "header",
                                        "Повторяющиеся названия столбцов", SourceRef("pdf", page=page_number)))
                raw.complete = False
                return
        elif header_index is not None and not names:
            current = [cell or f"Столбец {index + 1}"
                       for index, cell in enumerate(lines[header_index][0])]
            if [cell.casefold() for cell in current] != [cell.casefold() for cell in raw.headers]:
                raw.issues.append(Issue("incompatible_pdf_header", "error", "header",
                                        "Колонки таблицы изменились", SourceRef("pdf", page=page_number)))
                raw.complete = False
                continue
        start = header_index + 1 if header_index is not None else 0
        date_column = column_map.get("posting_date")
        if row_start:
            start_indexes = [raw.headers.index(name) for name in row_start if name in raw.headers]
        else:
            start_column = config.get("start_column") or date_column or raw.headers[0]
            start_indexes = [raw.headers.index(start_column) if start_column in raw.headers else 0]
            if start_column != date_column and column_label(start_column) in POSTING_DATE_ALIASES:
                date_column = start_column
        row_top = None
        for cells, groups in lines[start:]:
            _check_deadline(deadline)
            if not any(cells):
                continue
            values = dict(zip(raw.headers, cells))
            line_words = [word for group in groups for word in group]
            line_top = min(word["top"] for word in line_words)
            source = _source(page_number, len(raw.rows) + 1, "", _words_bbox(line_words))
            sources = {name: _source(page_number, len(raw.rows) + 1, name, _words_bbox(group))
                       for name, group in zip(raw.headers, groups)}
            if _is_total(values, config):
                raw.total_rows.append(RawRow(values, source, sources))
                continue
            named_operation = any(is_total_label(cell) for cell in cells[:2]) and has_posting_date_data(values, config)
            starts = named_operation or all(cells[index].strip() for index in start_indexes)
            if not named_operation and starts and date_column in raw.headers and raw.headers.index(date_column) in start_indexes:
                starts = bool(re.match(r"^(?:\d{4}-\d{2}-\d{2}|\d{2}[./]\d{2}[./]\d{4})(?:\s|$)",
                                       cells[raw.headers.index(date_column)].strip()))
            if starts:
                raw.rows.append(RawRow(values, source, sources))
                row_top = line_top
                continue
            same_row_area = raw.rows and (raw.rows[-1].source.page == page_number or config.get("join_across_pages"))
            too_far = (max_height is not None and
                       (row_top is None or line_top - row_top > max_height))
            if config.get("join_continuations") and same_row_area and not too_far:
                previous = raw.rows[-1]
                for name, value in values.items():
                    if value and (continuation is None or name in continuation):
                        previous.values[name] = (previous.values[name] + "\n" if previous.values[name] else "") + value
                        previous.field_sources[f"{name}__continuation_{source.record}"] = sources[name]
            elif max_height is not None and (too_far or not raw.rows):
                skipped_lines += 1
            else:
                raw.issues.append(Issue("orphan_pdf_row", "warning", "row",
                                        "Строка без признака начала операции", source))
    if skipped_lines:
        raw.issues.append(Issue("pdf_lines_outside_rows", "info", "document",
                                f"Пропущено строк вне операций (шапка, подписи, колонтитулы): {skipped_lines}"))


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise _PdfTimeout


def _find_text_tables(page, deadline: float, config: dict, require_header: bool):
    settings = {"vertical_strategy": "text", "horizontal_strategy": "text"}
    tables = page.find_tables(table_settings=settings)
    has_header = lambda found: any(_is_header([(cell or "").strip() for cell in row], config)
                                   for table in found for row in table.extract())
    if not tables or (require_header and not has_header(tables)):
        _check_deadline(deadline)
        fallback = page.find_tables(table_settings={**settings, "min_words_vertical": 2})
        if fallback and (not require_header or has_header(fallback)):
            tables = fallback
    return tables


def _is_header(cells: list[str], config: dict) -> bool:
    labels = HEADER_TOKENS | {column_label(str(label)) for label in config.get("header_labels", [])}
    return sum(column_label(cell) in labels for cell in cells) >= 2


def _is_total(values: dict[str, str], config: dict) -> bool:
    return is_total_row(values, config, label_count=2)


def _source(page: int, number: int, column: str, bbox) -> SourceRef:
    return SourceRef("pdf", record=number, page=page, column=column,
                     coordinates=tuple(round(float(x), 2) for x in bbox) if bbox else None)


def _append_continuation(raw: RawStatement, values: dict[str, str], page: int,
                         config: dict, source: SourceRef,
                         field_sources: dict[str, SourceRef]) -> bool:
    """Присоединяет продолжение назначения платежа. Перенос между страницами нужно разрешить явно."""
    if not raw.rows or not config.get("join_continuations"):
        return False
    purpose = next((name for name in raw.headers if name.strip().casefold() in ("purpose", "description", "назначение", "назначение платежа")), None)
    if purpose is None or not values.get(purpose, "").strip():
        return False
    if any(value.strip() for key, value in values.items() if key != purpose):
        return False
    previous = raw.rows[-1]
    if previous.source.page != page and not config.get("join_across_pages"):
        raw.issues.append(Issue("page_continuation_uncertain", "warning", "row", "Продолжение на другой странице требует подтверждения", source))
        return False
    previous.values[purpose] += "\n" + values[purpose].strip()
    if previous.source.page != page:
        fragment_source = field_sources[purpose]
        previous.field_sources[f"{purpose}__continuation_{source.record}"] = fragment_source
        raw.issues.append(Issue("pdf_continuation_joined", "info", "field",
                                f"Продолжение поля {purpose} присоединено к операции {previous.source.record}",
                                fragment_source))
    return True


def _extract_table(raw: RawStatement, table, page_number: int, config: dict,
                   row_number: int, deadline: float) -> int:
    _check_deadline(deadline)
    rows = table.extract()
    _check_deadline(deadline)
    current_headers = list(raw.headers)
    skip_rows = False
    for index, cells in enumerate(rows):
        _check_deadline(deadline)
        values = [(cell or "").strip() for cell in cells]
        if not any(values):
            continue
        if _is_header(values, config):
            normalized = [column_label(x) for x in values]
            if not raw.headers:
                # После удаления переноса два разных столбца могут выглядеть одинаково.
                # Не берём реквизит из последнего столбца вместо выбранного в шаблоне.
                named = [label for label in normalized if label]
                if len(set(named)) != len(named):
                    raw.issues.append(Issue("duplicate_headers", "error", "header",
                                            "Повторяющиеся названия столбцов", SourceRef("pdf", page=page_number)))
                    raw.complete = False
                    return row_number
                raw.headers = values
            else:
                expected = [column_label(x) for x in raw.headers]
                if len(normalized) != len(expected) or len(set(normalized)) != len(normalized) or sorted(normalized) != sorted(expected):
                    raw.issues.append(Issue("incompatible_pdf_header", "error", "header",
                                            "Колонки таблицы изменились; строки страницы не извлечены",
                                            SourceRef("pdf", page=page_number)))
                    raw.complete = False
                    skip_rows = True
                    continue
                if normalized != expected:
                    raw.issues.append(Issue("header_changed", "warning", "header",
                                            "Порядок колонок изменился; сопоставлен по заголовкам",
                                            SourceRef("pdf", page=page_number)))
            current_headers = values
            skip_rows = False
            continue
        if skip_rows:
            continue
        if not raw.headers:
            # При разборе по координатам в таблицу может попасть текст над заголовками.
            continue
        row_number += 1
        bbox = table.rows[index].bbox
        row_source = _source(page_number, row_number, "", bbox)
        positions = {column_label(header): position for position, header in enumerate(current_headers)}
        mapped, field_sources = {}, {}
        for header in raw.headers:
            position = positions.get(column_label(header), -1)
            mapped[header] = values[position] if 0 <= position < len(values) else ""
            cell_bbox = table.rows[index].cells[position] if 0 <= position < len(table.rows[index].cells) else None
            field_sources[header] = _source(page_number, row_number, header, cell_bbox or bbox)
        row = RawRow(mapped, row_source, field_sources)
        if _is_total(mapped, config):
            raw.total_rows.append(row)
        elif not _append_continuation(raw, mapped, page_number, config, row_source, field_sources):
            start_column = config.get("start_column")
            if start_column is None:
                start_columns = [name for name in raw.headers if column_label(name) in
                                 (*POSTING_DATE_ALIASES, "amount", "сумма")]
                starts = any(mapped.get(name, "").strip() for name in start_columns)
            else:
                starts = bool(mapped.get(start_column, "").strip())
            if starts:
                raw.rows.append(row)
            else:
                raw.issues.append(Issue("orphan_pdf_row", "warning", "row", "Строка без признака начала операции", row_source))
    return row_number


def extract_pdf(data: bytes, config: dict | None = None, *, preview_pages: int | None = None) -> RawStatement:
    """Извлекает данные выписки. Для подбора шаблона можно ограничить разбор первыми страницами."""
    config = config or {}
    raw = PdfStatement(format="pdf")
    # Общий лимит проверяем между этапами: он не прерывает уже начатый вызов PDF-библиотеки.
    timeout_seconds = config.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds < 0):
        raw.issues.append(Issue("invalid_pdf_timeout", "error", "document", "Недопустимый лимит времени PDF"))
        raw.complete = False
        return raw
    deadline = time.monotonic() + timeout_seconds
    try:
        _check_deadline(deadline)
        with pdfplumber.open(BytesIO(data)) as pdf:
            _check_deadline(deadline)
            if len(pdf.pages) > MAX_PAGES:
                raw.issues.append(Issue("page_limit_exceeded", "error", "document", "Превышен лимит 150 страниц PDF"))
                raw.complete = False
                return raw
            pdf = _with_ocr(pdf, raw, data, deadline, preview_pages)
            has_text = False
            for page in pdf.pages[:preview_pages]:
                _check_deadline(deadline)
                if page.chars:
                    has_text = True
                    break
                _check_deadline(deadline)
            if not has_text:
                detail = next((issue.message for issue in raw.issues if issue.code == "ocr_unavailable"),
                              "Нет читаемого текста или изображения. Проверьте PDF или загрузите другой скан.")
                raw.issues.append(Issue("ocr_required", "error", "document", detail))
                raw.complete = False
                return raw
            raw.marker_text = (pdf.pages[0].extract_text() or "")[:MARKER_TEXT_LIMIT]
            _check_deadline(deadline)
            _extract_metadata_regions(raw, pdf, config, deadline, preview_pages)
            if config.get("table_strategy") == "manual":
                _extract_manual_layout(pdf, raw, config, deadline, preview_pages=preview_pages)
                return raw
            row_number = 0
            table_number = config.get("table_number", 0)
            if not isinstance(table_number, int) or table_number < 0:
                raw.issues.append(Issue("invalid_table_number", "error", "document", "Недопустимый номер таблицы"))
                raw.complete = False
                return raw
            pages = pdf.pages if preview_pages is None else pdf.pages[:preview_pages]
            if (config.get("table_strategy", "auto") == "auto" and table_number == 0
                    and not any(config.get(key) for key in ("table_bbox", "header_labels", "metadata_regions", "metadata_labels"))
                    and not any(isinstance(page, ocr.OcrPage) for page in pages)
                    and extract_recognised(raw, pages, lambda: _check_deadline(deadline))):
                return raw
            for page_number, page in enumerate(pages, 1):
                _check_deadline(deadline)
                if not page.chars:
                    raw.issues.append(Issue("pdf_page_without_text", "error", "page",
                                            "Страница PDF не содержит текстового слоя",
                                            SourceRef("pdf", page=page_number)))
                    raw.complete = False
                    continue
                _extract_metadata_labels(raw, page, config, page_number, deadline)
                bbox = config.get("table_bbox")
                if bbox is not None:
                    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4 or not all(isinstance(v, (int, float)) for v in bbox):
                        raw.issues.append(Issue("invalid_table_bbox", "error", "document", "Недопустимая область таблицы"))
                        raw.complete = False
                        return raw
                    page = page.crop(tuple(bbox))
                strategy = config.get("table_strategy", "auto")
                if strategy not in ("auto", "lines", "text"):
                    raw.issues.append(Issue("invalid_table_strategy", "error", "document", "Недопустимый способ извлечения таблицы"))
                    raw.complete = False
                    return raw
                if isinstance(page, ocr.OcrPage):
                    table = _ocr_table(page, config) if table_number == 0 and strategy != "lines" else None
                    if table is None:
                        raw.issues.append(Issue("ocr_layout_required", "error", "page",
                                                "Не удалось определить столбцы на скане. Разметьте таблицу в шаблоне PDF.",
                                                SourceRef("pdf", page=page_number)))
                        raw.complete = False
                    else:
                        row_number = _extract_table(raw, table, page_number, config, row_number, deadline)
                    continue
                tables = (_find_text_tables(page, deadline, config, not raw.headers)
                          if strategy == "text" else page.find_tables())
                if strategy == "auto" and not tables and page.chars:
                    _check_deadline(deadline)
                    tables = _find_text_tables(page, deadline, config, not raw.headers)
                _check_deadline(deadline)
                if len(tables) <= table_number:
                    if page.chars:
                        raw.issues.append(Issue("table_not_found", "warning", "page", "Таблица не найдена", SourceRef("pdf", page=page_number)))
                    continue
                row_number = _extract_table(raw, tables[table_number], page_number,
                                            config, row_number, deadline)
            _check_deadline(deadline)
    except _PdfTimeout:
        raw.issues.append(Issue("pdf_timeout", "error", "document", "Превышено время обработки PDF"))
        raw.complete = False
        return raw
    except Exception:
        raw.issues.append(Issue("malformed_pdf", "error", "document", "PDF повреждён или не поддерживается"))
        raw.complete = False
        return raw
    if not raw.headers:
        raw.issues.append(Issue("missing_header", "error", "document", "Заголовок таблицы не найден"))
        raw.complete = False
    return raw
