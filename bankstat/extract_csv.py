"""Чтение записей CSV до преобразования дат, сумм и направлений операций."""

import csv
from dataclasses import dataclass, field
import io

from .domain import Issue, RawRow, RawStatement, SourceRef
from .row_labels import is_total_row

MAX_ROWS = 100_000


@dataclass
class CsvStatement(RawStatement):
    """Положение шапки нужно и для проверки реквизитов, и для сравнения версий шаблонов."""
    delimiter: str = ""
    header_row: int | None = None
    preamble: list[tuple[int, int, list[str]]] = field(default_factory=list)
    printed_turnovers: str = ""


def has_preamble_mapping(config: dict) -> bool:
    """Если шаблон ищет реквизиты до таблицы, первая запись не обязана быть заголовком."""
    return bool(config.get("metadata_labels") and config.get("column_map") and not config.get("headerless"))



def decode_text(data: bytes, config: dict | None = None) -> tuple[str | None, str | None, Issue | None]:
    config = config or {}
    requested = config.get("encoding")
    encodings = [requested] if requested else ["utf-8-sig", "utf-8", "cp1251"]
    for encoding in encodings:
        try:
            return data.decode(encoding, errors="strict"), encoding, None
        except (UnicodeError, LookupError):
            continue
    return None, requested, Issue("invalid_encoding", "error", "document", "Не удалось декодировать файл")


def corrupted_text_issue(text: str) -> Issue | None:
    """Символ U+FFFD указывает на возможную потерю текста ещё до загрузки файла."""
    if "�" in text:
        return Issue("corrupted_text", "error", "document",
                     "Файл содержит символы-заменители: часть текста утрачена при перекодировании")
    return None


def _read_preamble_label(raw: RawStatement, cells: list[str], labels: dict, record: int, line: int) -> None:
    """Извлекает реквизит из строки над таблицей, например «Начало периода;2019-07-07»."""
    first = cells[0].strip().rstrip(":").strip().casefold()
    for field, label in labels.items():
        if field in raw.metadata or first != label.strip().rstrip(":").strip().casefold():
            continue
        value = next((cell.strip() for cell in cells[1:] if cell.strip()), "")
        if value:
            raw.metadata[field] = value
            raw.metadata_sources[field] = SourceRef("csv", record=record, line=line, column=field)


def extract_csv(data: bytes, config: dict | None = None, *, header_only: bool = False) -> CsvStatement:
    config = config or {}
    raw = CsvStatement(format="csv")
    text, raw.encoding, error = decode_text(data, config)
    if error:
        raw.issues.append(error)
        raw.complete = False
        return raw
    assert text is not None
    if corrupted := corrupted_text_issue(text):
        raw.issues.append(corrupted)
    raw.marker_text = "\n".join(text.splitlines()[:30])[:4000]
    if not text.strip():
        raw.issues.append(Issue("empty_document", "error", "document", "Файл пуст"))
        raw.complete = False
        return raw
    delimiter = config.get("delimiter")
    if delimiter not in (None, ",", ";", "\t", "|"):
        raw.issues.append(Issue("invalid_delimiter", "error", "document", "Недопустимый разделитель"))
        raw.complete = False
        return raw
    if delimiter is None:
        sample_lines = text.splitlines()[:40]
        delimiter = max((";", "\t", "|", ","), key=lambda char: (
            sum(char in line for line in sample_lines),
            sum(line.count(char) for line in sample_lines)))
    raw.delimiter = delimiter
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    header_row = config.get("header_row")
    headerless = config.get("headerless", False)
    if headerless and header_row is None:
        header_row = 1
    if header_row is not None and (not isinstance(header_row, int) or header_row < 1):
        raw.issues.append(Issue("invalid_header_row", "error", "document", "Недопустимый номер заголовка"))
        raw.complete = False
        return raw
    aliases = {name for names in (
        ("date", "дата", "дата операции", "дата проводки"),
        ("amount", "сумма", "income", "expense", "приход", "расход", "поступление", "списание")
    ) for name in names}
    labels = config.get("metadata_labels") or {}
    mapped_headers = set(config["column_map"].values()) if has_preamble_mapping(config) else set()
    try:
        for logical_number, cells in enumerate(reader, start=1):
            if logical_number > MAX_ROWS + (header_row or 20):
                raw.issues.append(Issue("row_limit_exceeded", "error", "document", "Превышен лимит строк"))
                raw.complete = False
                break
            if not raw.headers and cells and logical_number <= 20:
                raw.preamble.append((logical_number, reader.line_num, cells))
            if not raw.headers and labels and cells:
                _read_preamble_label(raw, cells, labels, logical_number, reader.line_num)
            if header_row is None and not raw.headers:
                matches = sum(cell.strip().casefold() in aliases for cell in cells)
                # Объём преамбулы зависит от версии экспорта. Первая строка сводки
                # с «Валюта;Поступления;Списания» не является шапкой операций.
                is_header = (mapped_headers.issubset(cell.strip() for cell in cells) if mapped_headers
                             else matches >= 2 or (config.get("column_map") and logical_number == 1))
                if is_header:
                    header_row = logical_number
                elif logical_number < 20:
                    continue
                else:
                    raw.issues.append(Issue("missing_header", "error", "document", "Заголовок не найден"))
                    raw.complete = False
                    break
            if logical_number < header_row:
                continue
            if logical_number == header_row:
                raw.header_row = logical_number
                if raw.preamble and raw.preamble[-1][0] == logical_number:
                    raw.preamble.pop()
                raw.headers = ([f"Столбец {index + 1}" for index in range(len(cells))]
                               if headerless else [cell.strip() for cell in cells])
                if len(raw.headers) != len(set(raw.headers)):
                    raw.issues.append(Issue("duplicate_headers", "error", "header", "Повторяющиеся имена столбцов"))
                if header_only:
                    break
                if not headerless:
                    continue
            if not any(cell.strip() for cell in cells):
                continue
            # Внутри кавычек возможен перенос строки. Сохраняем номер записи
            # и номер последней физической строки этой записи для диагностики.
            source = SourceRef(kind="csv", record=logical_number, line=reader.line_num)
            if len(cells) != len(raw.headers):
                raw.issues.append(Issue("column_count_mismatch", "error", "row", "Число ячеек не совпадает с заголовком", source))
                raw.complete = False
                continue
            values = {header: cells[index] if index < len(cells) else "" for index, header in enumerate(raw.headers)}
            row = RawRow(values, source, {
                header: SourceRef(kind="csv", record=logical_number, line=reader.line_num, column=header)
                for header in raw.headers
            })
            if is_total_row(values, config):
                raw.total_rows.append(row)
            else:
                raw.rows.append(row)
    except csv.Error:
        raw.issues.append(Issue("malformed_csv", "error", "document", "Повреждённая CSV-запись", SourceRef("csv", line=reader.line_num)))
        raw.complete = False
    if not raw.headers and not any(issue.code == "missing_header" for issue in raw.issues):
        raw.issues.append(Issue("missing_header", "error", "document", "Заголовок не найден"))
        raw.complete = False
    return raw
