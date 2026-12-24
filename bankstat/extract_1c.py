"""Разбор секций 1С:КлиентБанк с привязкой полей к строкам исходного файла."""

from .domain import Issue, RawRow, RawStatement, SourceRef
from .extract_csv import MAX_ROWS, corrupted_text_issue, decode_text


_MONEY_FIELDS = {"Сумма", "ВсегоПоступило", "ВсегоСписано", "НачальныйОстаток", "КонечныйОстаток"}
_UNIQUE_FIELDS = _MONEY_FIELDS | {
    "Дата", "Номер", "УИД", "ПлательщикСчет", "ПолучательСчет", "Валюта",
    "ДатаПоступило", "ДатаСписано", "РасчСчет", "ДатаНачала", "ДатаКонца",
}


def _conflicting_value(key: str, previous: str, value: str) -> bool:
    """У одинаковой суммы допустимы разные записи: 10,0 и 10.00."""
    if previous.strip() == value.strip():
        return False
    if key in _MONEY_FIELDS:
        from .normalize import _decimal
        amount = _decimal(previous)
        return amount is None or amount != _decimal(value)
    return True


def extract_1c(data: bytes, config: dict | None = None) -> RawStatement:
    """Разделяет реквизиты выписки, секции счетов и платёжные документы.

    Если секция не закрыта, сохраняем прочитанные поля для проверки и отмечаем
    выписку как неполную. Направление движения определяем позже, при выборе счёта.
    """
    raw = RawStatement(format="one_c")
    text, raw.encoding, error = decode_text(data, config)
    if error:
        raw.issues.append(error)
        raw.complete = False
        return raw
    assert text is not None
    if corrupted := corrupted_text_issue(text):
        raw.issues.append(corrupted)
    lines = text.splitlines()
    raw.marker_text = "\n".join(lines[:40])[:4000]
    if not lines or lines[0].strip() != "1CClientBankExchange":
        raw.issues.append(Issue("invalid_marker", "error", "document", "Нет маркера 1CClientBankExchange"))
        raw.complete = False
        return raw
    section: dict[str, str] | None = None
    account_section: dict[str, str] | None = None
    account_sources: dict[str, SourceRef] = {}
    account_start = 0
    field_sources: dict[str, SourceRef] = {}
    section_start = 0
    end_seen = False
    unknown_section_end: str | None = None
    for number, line in enumerate(lines[1:], start=2):
        if number > MAX_ROWS:
            raw.issues.append(Issue("row_limit_exceeded", "error", "document", "Превышен лимит строк"))
            raw.complete = False
            break
        line = line.strip()
        if not line:
            continue
        if end_seen:
            raw.issues.append(Issue("trailing_content", "warning", "document", "Данные после КонецФайла", SourceRef("one_c", line=number)))
            break
        if line == "КонецФайла":
            if account_section is not None:
                raw.issues.append(Issue("unclosed_section", "error", "section", "Секция расчётного счёта не закрыта", SourceRef("one_c", line=account_start)))
                raw.complete = False
                raw.account_sections.append(RawRow(account_section, SourceRef("one_c", line=account_start), account_sources))
                account_section = None
            if section is not None:
                raw.issues.append(Issue("unclosed_section", "error", "section", "Секция документа не закрыта", SourceRef("one_c", line=section_start)))
                raw.complete = False
                raw.rows.append(RawRow(section, SourceRef("one_c", record=len(raw.rows) + 1, line=section_start), field_sources))
                section = None
            end_seen = True
            continue
        if line.startswith("Секция"):
            if account_section is not None:
                raw.issues.append(Issue("unclosed_section", "error", "section", "Секция расчётного счёта не закрыта", SourceRef("one_c", line=account_start)))
                raw.complete = False
                raw.account_sections.append(RawRow(account_section, SourceRef("one_c", line=account_start), account_sources))
                account_section = None
            if section is not None:
                raw.issues.append(Issue("unclosed_section", "error", "section", "Секция документа не закрыта", SourceRef("one_c", line=section_start)))
                raw.complete = False
                raw.rows.append(RawRow(section, SourceRef("one_c", record=len(raw.rows) + 1, line=section_start), field_sources))
                section = None
                field_sources = {}
            if line == "СекцияРасчСчет":
                unknown_section_end = None
                account_section = {}
                account_sources = {}
                account_start = number
                continue
            if not line.startswith("СекцияДокумент="):
                raw.issues.append(Issue("unknown_section", "error", "section", "Неизвестная граница секции", SourceRef("one_c", line=number)))
                raw.complete = False
                section_name = line.partition("=")[0].removeprefix("Секция")
                unknown_section_end = {"Пакет": "КонецПакета"}.get(
                    section_name, f"Конец{section_name}")
                continue
            unknown_section_end = None
            section = {"document_type": line.split("=", 1)[1]}
            field_sources = {"document_type": SourceRef("one_c", line=number)}
            section_start = number
            continue
        # Поля неизвестной секции нельзя принять за реквизиты всей выписки.
        if unknown_section_end is not None:
            if line == unknown_section_end:
                unknown_section_end = None
            continue
        if line == "КонецРасчСчет":
            if account_section is None:
                raw.issues.append(Issue("unexpected_section_end", "error", "section", "КонецРасчСчет без секции", SourceRef("one_c", line=number)))
                raw.complete = False
            else:
                raw.account_sections.append(RawRow(account_section, SourceRef("one_c", line=account_start), account_sources))
                account_section = None
                account_sources = {}
            continue
        if line == "КонецДокумента":
            if section is None:
                raw.issues.append(Issue("unexpected_section_end", "error", "section", "КонецДокумента без секции", SourceRef("one_c", line=number)))
                raw.complete = False
            else:
                raw.rows.append(RawRow(section, SourceRef("one_c", record=len(raw.rows) + 1, line=section_start), field_sources))
                section = None
                field_sources = {}
            continue
        if "=" not in line:
            raw.issues.append(Issue("malformed_line", "error", "line", "Нет знака равенства", SourceRef("one_c", line=number)))
            continue
        key, value = line.split("=", 1)
        # В шапке «РасчСчет» повторяется для нескольких счетов. Внутри одной
        # секции при конфликте реквизитов нельзя без предупреждения брать последний.
        target = account_section if account_section is not None else section
        if target is None and key != "РасчСчет":
            target = raw.metadata
        if (target is not None and key in _UNIQUE_FIELDS and key in target
                and _conflicting_value(key, target[key], value)):
            source = SourceRef("one_c", record=len(raw.rows) + 1 if section is not None else None,
                               line=number, column=key)
            raw.issues.append(Issue("conflicting_requisite", "error", "field",
                                    f"Строка {number}: у реквизита «{key}» разные значения. "
                                    "Запросите исправленную выписку.", source))
            target[key] = ""
            raw.complete = False
            continue
        if account_section is not None:
            account_section[key] = value
            account_sources[key] = SourceRef("one_c", line=number, column=key)
            if key == "РасчСчет" and value not in raw.accounts:
                raw.accounts.append(value)
        elif section is None:
            raw.metadata[key] = value
            raw.metadata_sources[key] = SourceRef("one_c", line=number, column=key)
            if key == "РасчСчет" and value not in raw.accounts:
                raw.accounts.append(value)
        else:
            section[key] = value
            field_sources[key] = SourceRef("one_c", record=len(raw.rows) + 1, line=number, column=key)
    if section is not None:
        raw.issues.append(Issue("unclosed_section", "error", "section", "Секция документа не закрыта", SourceRef("one_c", line=section_start)))
        raw.complete = False
        raw.rows.append(RawRow(section, SourceRef("one_c", record=len(raw.rows) + 1, line=section_start), field_sources))
    if account_section is not None:
        raw.issues.append(Issue("unclosed_section", "error", "section", "Секция расчётного счёта не закрыта", SourceRef("one_c", line=account_start)))
        raw.complete = False
        raw.account_sections.append(RawRow(account_section, SourceRef("one_c", line=account_start), account_sources))
    if not end_seen:
        raw.issues.append(Issue("missing_file_end", "error", "document", "Нет КонецФайла"))
        raw.complete = False
    return raw
