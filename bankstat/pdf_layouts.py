"""Position-aware readers for recognised statement layouts without reliable grid cells.

No bank names, filenames or sample amounts are used for matching. A saved manual
layout takes precedence. Input values and the location of each printed cell survive
normalisation, including suffix signs and the rouble/kopeck dash notation.
"""
from bisect import bisect_right
from dataclasses import dataclass
import re

from .domain import Issue, RawRow, RawStatement, SourceRef


@dataclass
class PdfStatement(RawStatement):
    money_style: str = ""
    printed_turnovers: str = ""

    def number_text(self, value: str) -> str:
        compact = value.strip().replace("−", "-")
        if self.money_style == "account_rub":
            # Таблица печатается как «-1,500.00 ₽», а сводка как «1 500,00 ₽».
            # Не убираем разделители вслепую: «1,50.00» не является суммой.
            match = re.fullmatch(r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})\s*₽", compact)
            if match:
                return match[1].replace(",", "")
            match = re.fullmatch(r"([+-]?(?:\d{1,3}(?:[\s\u202f]\d{3})+|\d+),\d{2})\s*₽", compact)
            return match[1].replace(",", ".") if match else ""
        if self.money_style == "suffix":
            match = re.fullmatch(r"(\d{1,3}(?:\.\d{3})+|\d+),(\d{2})\s*([+-])", compact)
            if not match:
                return ""  # An unsigned, clipped or malformed entry is not a credit.
            units, cents, sign = match.groups()
            return sign + units.replace(".", "") + "." + cents
        if self.money_style == "bilingual":
            match = re.fullmatch(r"(\d{1,3}(?:,\d{3})+|\d+)-(\d{2})", compact)
            if match:
                return match[1].replace(",", "") + "." + match[2]
            if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:[\s\u202f]\d{3})+|\d+)(?:[.,]\d{2})?", compact):
                return ""
        return value


def _lines(page):
    # A narrow tolerance keeps adjacent cells separate even when text nearly
    # touches a grid line (e.g. a long document number right next to a name).
    words = sorted(page.extract_words(x_tolerance=0.8), key=lambda word: word["top"])
    line = []
    for word in words:
        if line and word["top"] - line[0]["top"] > 3:
            yield sorted(line, key=lambda w: w["x0"])
            line = []
        line.append(word)
    if line:
        yield sorted(line, key=lambda w: w["x0"])


def _text(words):
    return " ".join(w["text"] for w in words)


def _source(page, words, field="", record=None):
    bbox = (min(w["x0"] for w in words), min(w["top"] for w in words),
            max(w["x1"] for w in words), max(w["bottom"] for w in words))
    return SourceRef("pdf", page=page, record=record, column=field,
                     coordinates=tuple(round(float(x), 2) for x in bbox))


def _meta(raw, field, page, words):
    raw.metadata[field] = _text(words)
    raw.metadata_sources[field] = _source(page, words, field)


def _add_row(raw, page, groups, account=None):
    number = len(raw.rows) + 1
    values, sources = {}, {}
    for header, group in zip(raw.headers, groups):
        # A document identifier may wrap across several physical lines.
        values[header] = ("\n".join(w["text"] for w in group)
                          if header == "Номер документа" else _text(group))
        if group:
            sources[header] = _source(page, group, header, number)
    if account:
        values["Счет"] = account[0]
        sources["Счет"] = account[1]
    words = [word for group in groups for word in group]
    raw.rows.append(RawRow(values, _source(page, words, record=number), sources))


def _problem(raw, page, line, message):
    raw.complete = False
    source = _source(page, line) if line else SourceRef("pdf", page=page)
    raw.issues.append(Issue("pdf_layout_uncertain", "error", "page", message, source))


def _groups(line, splits):
    columns = [[] for _ in range(len(splits) + 1)]
    for word in line:
        columns[bisect_right(splits, (word["x0"] + word["x1"]) / 2)].append(word)
    return columns


def _european(raw, lines, page, german):
    header = "buchung valuta buchungstext betrag" if german else "date libellé débit crédit"
    pos = next((i for i, line in enumerate(lines) if _text(line).casefold() == header
                or (german and re.fullmatch(header + " [a-z]{3}", _text(line).casefold()))), None)
    if pos is None:
        _problem(raw, page, [], "Не найдены ожидаемые столбцы выписки.")
        return
    labels = lines[pos]
    if german:
        raw.money_style = "suffix"
        raw.headers = ["Дата операции", "Valuta", "Назначение", "Сумма"]
        if len(labels) == 5:
            _meta(raw, "currency", page, [labels[4]])
        splits = [labels[1]["x0"] - 3, labels[2]["x0"] - 3, labels[3]["x0"] - 35]
    else:
        raw.headers = ["Дата операции", "Назначение", "Расход", "Приход"]
        gap = labels[3]["x0"] - labels[2]["x0"]
        splits = [labels[1]["x0"] - 3, labels[2]["x0"] - gap / 2, labels[3]["x0"] - gap / 2]
    last_y = None
    for line in lines[pos + 1:]:
        groups = _groups(line, splits)
        y = line[0]["top"]
        if groups[0]:
            _add_row(raw, page, groups)
        elif not german and groups[1] and not groups[2] and not groups[3] and last_y is not None and y - last_y <= 20:
            row = raw.rows[-1]
            row.values["Назначение"] += "\n" + _text(groups[1])
            row.field_sources[f"Назначение__continuation_{len(row.field_sources)}"] = _source(
                page, groups[1], "Назначение", row.source.record)
        else:
            _problem(raw, page, line, "Не удалось связать строку таблицы с операцией.")
        last_y = y


# Numbered Russian/English grid: posting date ≠ value date and debit ≠ credit.
_GRID = ["№", "Дата операции", "Дата валютирования", "Код", "Номер документа",
         "Корреспондент", "Счёт корреспондента", "БИК", "Расход", "Приход", "Назначение"]


def _grid_splits(page, labels):
    y = (labels[0]["top"] + labels[0]["bottom"]) / 2
    edges = [edge["x0"] for edge in page.edges if edge["orientation"] == "v" and edge["top"] < y < edge["bottom"]]
    result = []
    for left, right in zip(labels, labels[1:]):
        between = [x for x in edges if left["x1"] < x < right["x0"]]
        if not between or max(between) - min(between) > 3:
            return None
        result.append((min(between) + max(between)) / 2)
    return result


def _grid(raw, pdf_page, lines, page, splits, previous_width, account):
    raw.money_style = "bilingual"
    raw.headers = [*_GRID, "Счет"]
    first = next((i for i, line in enumerate(lines) if _text(line) == "1 2 3 4 5 6 7 8 9 10 11"), None)
    if first is not None:
        splits = _grid_splits(pdf_page, lines[first])
        if splits:
            header = _groups([word for line in lines[:first] for word in line], splits)
            if not ("Дебет" in _text(header[8]) and "Кредит" in _text(header[9])):
                splits = None
    elif previous_width is None or abs(pdf_page.width - previous_width) > 1:
        splits = None
    if not splits:
        _problem(raw, page, [], "Не удалось подтвердить столбцы «Дебет» и «Кредит».")
        return None, account
    current = None
    declared_counts = None
    finished = False
    for index, line in enumerate(lines):
        text = _text(line)
        if text.startswith("Номер счета / Account number:"):
            if re.fullmatch(r"\d{20}", line[-1]["text"]):
                account = (line[-1]["text"], _source(page, line[-1:], "Счет"))
            else:
                account = None
                _problem(raw, page, line, "Не удалось прочитать номер счёта на странице.")
        if "за дату / as of" in text and re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", line[-1]["text"]):
            for field in ("period_start", "period_end"):
                _meta(raw, field, page, line[-1:])
        if "Валюта счета / Account currency: 810" in text and "РОССИЙСКИЙ РУБЛЬ" in text:
            _meta(raw, "currency", page, [w for w in line if w["text"] == "810"])
        if text.endswith("(Кр/Cr)") and re.fullmatch(r"[\d ,.\-]+", _text(line[:-1])):
            _meta(raw, "opening_balance", page, line[:-1])
        if first is not None and index <= first:
            continue
        groups = _groups(line, splits)
        if text.startswith(("Количество операций", "Обороты /", "Исходящий остаток", "ДОКУМЕНТ ПОДПИСАН", "Страница /")):
            finished = True
        if text.startswith("Количество операций") and all(_text(g).isdigit() for g in groups[8:10]):
            declared_counts = ([_text(g) for g in groups[8:10]], line)
        if text.startswith("Обороты /"):
            for name, group in zip(("total_expense", "total_income"), groups[8:10]):
                if group:
                    _meta(raw, name, page, group)
        if text.startswith("Исходящий остаток") and (groups[9] or groups[8]):
            _meta(raw, "closing_balance", page, groups[9] or groups[8])
        if finished:
            continue
        if _text(groups[0]).isdigit() and (groups[1] or groups[2]):
            if current is not None:
                _add_row(raw, page, current, account)
            current = groups
        elif current is None and (first is not None or any(re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", _text(g)) for g in groups[1:3])):
            _problem(raw, page, line, "Не удалось подтвердить начало операции.")
        elif current is not None:
            if any(groups[:4]) or groups[8] or groups[9]:
                _problem(raw, page, line, "Неоднозначная строка в таблице операций.")
            else:
                for column, group in enumerate(groups):
                    current[column].extend(group)
    if current is not None:
        _add_row(raw, page, current, account)
    elif not finished or page == 1:
        _problem(raw, page, [], "На странице не найдены строки операций.")
    if declared_counts:
        expected, line = declared_counts
        actual = [str(sum(bool(row.values[name]) for row in raw.rows)) for name in ("Расход", "Приход")]
        if actual != expected:
            _problem(raw, page, line, "Количество операций не совпадает с итогом выписки.")
    return splits, account


_ACCOUNT_TABLE = ["Дата и время операции", "Дата отражения по счету", "Номер документа",
                  "Сумма в валюте операции", "Сумма в валюте счета", "Описание операции", "Номер карты"]
_ACCOUNT_TOTALS = {
    "Средства на начало периода": "opening_balance", "Всего зачислено за период": "total_income",
    "Всего списано за период": "total_expense", "Средства на конец периода": "closing_balance",
}


def _account_rows(raw, pages, check_deadline):
    """Справка с датой отражения и суммой в валюте счёта: нужны все семь заголовков.

    Дата покупки может отсутствовать и не является датой платёжного документа.
    Сверяем печатную сводку отдельно от реквизитов банковского счёта.
    """
    def labels(cells):
        # В узком столбце слово «документа» может быть разбито внутри слова.
        return ["".join((cell or "").casefold().replace("ё", "е").split()) for cell in cells]

    signature = labels(_ACCOUNT_TABLE)
    for page_number, page in enumerate(pages, 1):
        check_deadline()
        tables = page.find_tables()
        rows = tables[0].extract() if len(tables) == 1 else []
        if not rows or labels(rows[0]) != signature:
            if page_number == 1:
                return False
            _problem(raw, page_number, [], "Структура таблицы изменилась: проверьте операции на странице.")
            continue
        raw.headers = list(_ACCOUNT_TABLE)
        raw.money_style = "account_rub"
        raw.printed_turnovers = "statement"
        for cells, physical in zip(rows[1:], tables[0].rows[1:]):
            check_deadline()
            if not any((cell or "").strip() for cell in cells):
                continue
            number = len(raw.rows) + 1
            source = SourceRef("pdf", page=page_number, record=number, coordinates=physical.bbox)
            values = {name: (cell or "").strip() for name, cell in zip(raw.headers, cells)}
            refs = {name: SourceRef("pdf", page=page_number, record=number, column=name,
                                    coordinates=box or physical.bbox)
                    for name, box in zip(raw.headers, physical.cells)}
            amount = values["Сумма в валюте счета"]
            if amount.endswith("₽") and "currency" not in raw.metadata:
                raw.metadata["currency"] = "₽"
                raw.metadata_sources["currency"] = refs["Сумма в валюте счета"]
            if amount and not amount.startswith(("+", "-", "−")):
                raw.issues.append(Issue("unsigned_account_amount", "error", "field",
                                        "В сумме по счёту нет знака: сверьте направление с оригиналом.",
                                        refs["Сумма в валюте счета"]))
            raw.rows.append(RawRow(values, source, refs))
        for line in _lines(page):
            if line[0]["top"] < tables[0].bbox[3]:
                continue
            text = _text(line)
            for label, field in _ACCOUNT_TOTALS.items():
                if text.startswith(label + " "):
                    if field in raw.metadata:
                        _problem(raw, page_number, line, "Сводка повторяется. Проверьте границы выписки.")
                    else:
                        _meta(raw, field, page_number, line[len(label.split()):])
    return True


def extract_recognised(raw, pages, check_deadline):
    text = " ".join(raw.marker_text.casefold().split())
    if "справка о движении средств" in text and "отражения" in text and _account_rows(raw, pages, check_deadline):
        return True
    german = "buchung valuta buchungstext betrag" in text
    french = "date libellé débit crédit" in text
    bilingual = all(token in text for token in ("выписка по счету клиента", "counter party details",
                                                 "дебет", "кредит", "1 2 3 4 5 6 7 8 9 10 11"))
    if not (german or french or bilingual):
        return False
    splits = previous_width = account = None
    for index, page in enumerate(pages, 1):
        check_deadline()
        lines = list(_lines(page))
        if bilingual:
            splits, account = _grid(raw, page, lines, index, splits, previous_width, account)
            previous_width = page.width
        else:
            _european(raw, lines, index, german)
        check_deadline()
    if bilingual:
        accounts = {row.values.get("Счет") for row in raw.rows}
        if len(accounts) > 1:
            raw.issues.append(Issue("pdf_account_changed", "error", "document",
                                    "На страницах указаны разные номера счёта. Сверьте оригинал перед экспортом."))
    return True
