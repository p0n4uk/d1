"""Преобразование исходных полей выписки в единый формат операций."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
import re

from .domain import FieldValue, Issue, RawRow, RawStatement, SourceRef, Statement, Transaction
from .row_labels import (DOCUMENT_DATE_ALIASES, DOCUMENT_NUMBER_ALIASES, POSTING_DATE_ALIASES,
                         column_label, is_total_row)


CSV_ALIASES = {
    "posting_date": POSTING_DATE_ALIASES,
    "document_date": DOCUMENT_DATE_ALIASES,
    "document_number": (*DOCUMENT_NUMBER_ALIASES, "номер"),
    "bank_id": ("bank id", "банковский идентификатор"),
    "amount": ("amount", "сумма"),
    "income": ("income", "credit", "приход", "поступление"),
    "expense": ("expense", "debit", "расход", "списание"),
    "direction": ("direction", "type", "transaction type", "тип операции", "вид операции", "направление"),
    "purpose": ("purpose", "description", "назначение", "назначение платежа", "описание операции"),
    "payer": ("payer", "плательщик"),
    "payee": ("payee", "получатель"),
    "payer_inn": ("payer inn", "payer_inn", "инн плательщика", "иннплательщика", "плательщикинн"),
    "payee_inn": ("payee inn", "payee_inn", "инн получателя", "иннполучателя", "получательинн"),
    "payer_account": ("payer account", "счет плательщика"),
    "payee_account": ("payee account", "счет получателя"),
    "account": ("account", "счет", "расчетный счет"),
    "currency": ("currency", "валюта"),
    "balance_after": ("balance", "остаток", "остаток средств"),
}
ONE_C_KEYS = {
    "document_type": ("document_type",),
    "document_date": ("Дата",),
    "document_number": ("Номер",),
    "bank_id": ("УИД",),
    "amount": ("Сумма",),
    "purpose": ("НазначениеПлатежа",),
    "payer": ("Плательщик",),
    "payee": ("Получатель",),
    "payer_inn": ("ПлательщикИНН",),
    "payee_inn": ("ПолучательИНН",),
    "payer_account": ("ПлательщикСчет",),
    "payee_account": ("ПолучательСчет",),
    "currency": ("Валюта",),
}
ONE_C_METADATA = {
    "account": ("РасчСчет",),
    "period_start": ("ДатаНачала", "НачалоПериода"),
    "period_end": ("ДатаКонца", "КонецПериода"),
    "opening_balance": ("НачальныйОстаток",),
    "closing_balance": ("КонечныйОстаток",),
    "total_income": ("ВсегоПоступило",),
    "total_expense": ("ВсегоСписано",),
    "bank": ("НаименованиеБанка",),
    "currency": ("Валюта",),
}


def _decimal(value: str, config: dict | None = None) -> Decimal | None:
    amount_format = (config or {}).get("amount_format")
    if amount_format:
        decimal_separator = amount_format["decimal_separator"]
        thousands_separator = amount_format["thousands_separator"]
        unsigned = value.strip().lstrip("+-")
        parts = unsigned.split(decimal_separator)
        if len(parts) > 2 or (len(parts) == 2 and not parts[1].isdigit()):
            return None
        integer = parts[0]
        grouped = re.fullmatch(rf"\d{{1,3}}(?:{re.escape(thousands_separator)}\d{{3}})+", integer)
        if not (integer.isdigit() or grouped):
            return None
        compact = value.strip().replace(thousands_separator, "").replace(decimal_separator, ".")
    else:
        compact = re.sub(r"[\s\u00a0\u202f]", "", value)
        if not compact or not re.fullmatch(r"[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)", compact):
            return None
    try:
        amount = Decimal(compact.replace(",", "."))
        return amount if amount.is_finite() else None
    except InvalidOperation:
        return None


DEFAULT_DATE_FORMATS = ["%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"]


def _date(value: str, config: dict, *, fallback: bool = False) -> object | None:
    """Для операций используем формат даты из шаблона, для реквизитов допускаем и стандартные."""
    configured = [config["date_format"]] if config.get("date_format") else []
    patterns = configured + DEFAULT_DATE_FORMATS if fallback or not configured else configured
    for pattern in patterns:
        try:
            return datetime.strptime(value.strip(), pattern).date()
        except (ValueError, TypeError):
            pass
    return None


def _field(raw: str, normalized: object, source: SourceRef, transformation: str | None = None) -> FieldValue:
    return FieldValue(raw, normalized, source, [transformation] if transformation else [])


def _direction(value: str, config: dict) -> str | None:
    name = value.strip().casefold()
    for direction, values in config.get("direction_values", {}).items():
        if name in (item.strip().casefold() for item in values):
            return direction
    if name in ("inflow", "income", "credit", "приход", "поступление", "зачисление"):
        return "inflow"
    if name in ("outflow", "expense", "debit", "расход", "списание", "платёж", "платеж"):
        return "outflow"
    return None


_ACCOUNT_CURRENCIES = {"810": "RUB", "156": "CNY", "840": "USD", "978": "EUR"}


def _one_c_currency(account: str | None, metadata: dict[str, FieldValue], issues: list[Issue]) -> None:
    """Разряды 6–8 российского расчётного счёта обозначают валюту, но не курс обмена."""
    code = account[5:8] if account and re.fullmatch(r"[0-9]{20}", account) else None
    explicit = metadata.get("currency")
    source = metadata["account"].source if "account" in metadata else SourceRef("one_c", column="РасчСчет")
    if code not in (None, "000", "810"):
        # При отсутствии явной валюты не переносим рублёвое правило на валютный счёт.
        # Неизвестный код оставляем на проверку, не складывая его с другими валютами.
        named = _ACCOUNT_CURRENCIES.get(code)
        if explicit and explicit.normalized:
            declared = str(explicit.normalized).upper()
            if (declared in {"RUB", "RUR", "643", "810", "РУБ", "РУБ.", "₽"}
                    or (named and declared not in (code, named))):
                issues.append(Issue("account_currency_conflict", "error", "field",
                                    f"Валюта выписки противоречит коду {code} в номере счёта. "
                                    "Сверьте реквизиты банка.", explicit.source))
                explicit.normalized = None
            return
        metadata["currency"] = _field(code, named, source, "one_c_account_currency")
        if named:
            issues.append(Issue("account_currency_inferred", "warning", "field",
                                f"Валюта {named} определена по коду {code} в номере счёта. "
                                "Конвертация не выполнялась. Выгрузка в 1С доступна только в рублях.", source))
        else:
            issues.append(Issue("account_currency_unknown", "error", "field",
                                f"Для кода счёта {code} валюта не определена. "
                                "Скачайте выписку с явно указанной валютой.", source))
    elif not explicit:
        # Сохраняем совместимость с учебными выгрузками с сокращёнными или обезличенными счетами.
        metadata["currency"] = FieldValue(None, "RUB", SourceRef("one_c", column="Валюта"),
                                          ["one_c_default_currency"])


def _one_c_movement(row: RawRow, fields: dict[str, FieldValue], account: str | None,
                    config: dict, issues: list[Issue]) -> None:
    """Определяет направление по счёту владельца и дате движения на его стороне.

    «ДатаСписано» и «ДатаПоступило» относятся к разным сторонам платежа.
    Нельзя заменять одну дату другой, даже если счёт контрагента не указан.
    """
    payer, payee = fields.get("payer_account"), fields.get("payee_account")
    payer_account = payer.normalized if payer else None
    payee_account = payee.normalized if payee else None
    owner_pays = bool(account and payer_account == account)
    owner_receives = bool(account and payee_account == account)
    if owner_pays == owner_receives:
        issues.append(Issue("direction_conflict" if owner_pays else "direction_unresolved", "error", "row",
                            "Счёт владельца должен однозначно совпадать с одной стороной операции", row.source))
        return
    direction = "outflow" if owner_pays else "inflow"
    date_key = "ДатаСписано" if owner_pays else "ДатаПоступило"
    other_date_key = "ДатаПоступило" if owner_pays else "ДатаСписано"
    counterparty = payee_account if owner_pays else payer_account
    value = row.values.get(date_key, "").strip()
    other_date = row.values.get(other_date_key, "").strip()
    if (not counterparty and other_date) or (not value and other_date):
        issues.append(Issue("direction_conflict", "error", "row",
                            "Даты движения противоречат известным счетам сторон операции", row.source))
        return
    if not value:
        issues.append(Issue("direction_unresolved", "error", "row",
                            f"Для счёта владельца не подтверждена дата движения {date_key}", row.source))
        return
    source = row.field_sources.get(date_key, row.source)
    posting = _date(value, config)
    fields["posting_date"] = _field(row.values[date_key], posting, source,
                                     "date_from_string" if posting is not None else None)
    if posting is None:
        issues.append(Issue("invalid_date", "error", "field", f"Недопустимая дата движения {date_key}", source))
        return
    side = payer if owner_pays else payee
    fields["direction"] = _field(account, direction, side.source, "account_side")
    fields["direction"].transformations.append("movement_date")


def _csv_column(field: str, headers: list[str], config: dict, issues: list[Issue]) -> str | None:
    mapping = config.get("column_map", {})
    if field in mapping:
        column = mapping[field]
        if column not in headers:
            issues.append(Issue("missing_column", "error", "header", f"Столбец {column} не найден"))
            return None
        return column
    if mapping and field == "direction":
        # Коды типа операции банко-специфичны (например, MCC в «Тип операции»):
        # в шаблоне с явным сопоставлением направление берётся только из назначенного столбца.
        return None
    used = set(mapping.values())
    matches = [h for h in headers if column_label(h) in CSV_ALIASES[field] and h not in used]
    if len(matches) > 1:
        issues.append(Issue("ambiguous_column", "error", "header", f"Неоднозначный столбец: {field}"))
        return None
    return matches[0] if matches else None


def _merge_account_sections(sections: list, issues: list[Issue], config: dict):
    """Собирает единый период из секций одного счёта, например из дневных выписок.

    Точные повторы пропускаем с предупреждением. Пересечение периодов мешает
    объединению, а несовпадение соседних остатков отмечаем как ошибку сверки.
    """
    unique = []
    for section in sections:
        if any(section.values == kept.values for kept in unique):
            issues.append(Issue("duplicate_account_section_ignored", "warning", "section",
                                "Повтор секции расчётного счёта пропущен", section.source))
        else:
            unique.append(section)
    if len(unique) == 1:
        only = unique[0]
        return dict(only.values), dict(only.field_sources), set()
    dated = []
    for section in unique:
        start = _date(section.values.get("ДатаНачала", ""), config)
        end = _date(section.values.get("ДатаКонца", ""), config)
        if start is None or end is None or start > end:
            issues.append(Issue("duplicate_account_section", "error", "document",
                                "Несколько секций одного счёта без корректного периода", section.source))
            return None
        dated.append((start, end, section))
    dated.sort(key=lambda item: (item[0], item[1]))
    for (_, previous_end, previous), (start, _, current) in zip(dated, dated[1:]):
        if start <= previous_end:
            issues.append(Issue("account_sections_overlap", "error", "document",
                                "Периоды секций расчётного счёта пересекаются", current.source))
            return None
        closing = _decimal(previous.values.get("КонечныйОстаток", ""))
        opening = _decimal(current.values.get("НачальныйОстаток", ""))
        if closing is not None and opening is not None and closing != opening:
            issues.append(Issue("account_sections_gap", "error", "document",
                                "Конечный остаток секции не равен начальному остатку следующей", current.source))
    first, last = dated[0][2], dated[-1][2]
    values = {"ДатаНачала": first.values["ДатаНачала"], "ДатаКонца": last.values["ДатаКонца"]}
    sources = {"ДатаНачала": first.field_sources.get("ДатаНачала", first.source),
               "ДатаКонца": last.field_sources.get("ДатаКонца", last.source)}
    aggregated = {"ДатаНачала", "ДатаКонца"}
    for key, section in (("НачальныйОстаток", first), ("КонечныйОстаток", last)):
        if key in section.values:
            values[key] = section.values[key]
            sources[key] = section.field_sources.get(key, section.source)
            aggregated.add(key)
    for key in ("ВсегоПоступило", "ВсегоСписано"):
        amounts = [_decimal(item[2].values.get(key, "")) for item in dated]
        if all(amount is not None for amount in amounts):
            values[key] = str(sum(amounts, Decimal(0)))
            sources[key] = first.field_sources.get(key, first.source)
            aggregated.add(key)
    values["РасчСчет"] = first.values.get("РасчСчет", "")
    issues.append(Issue("account_sections_merged", "info", "document",
                        f"Объединено секций расчётного счёта: {len(dated)}"))
    return values, sources, aggregated


def _running_balance_hints(raw: RawStatement, columns: dict, config: dict,
                           metadata: dict[str, FieldValue], issues: list[Issue]) -> dict:
    """Определяет направление по изменению остатка, если оно совпадает с суммой по модулю.

    Обходим операции от старых к новым, разворачивая строки при balance_order=desc.
    Первую операцию сверяем с начальным остатком выписки.
    """
    order = config.get("balance_order")
    amount_column, balance_column = columns.get("amount"), columns.get("balance_after")
    if not order or raw.format not in ("csv", "pdf"):
        return {}
    if not amount_column or not balance_column:
        issues.append(Issue("running_balance_unavailable", "error", "document",
                            "Для сверки по остатку назначьте столбцы суммы и остатка после операции"))
        return {}
    rows = [row for row in raw.rows
            if not is_total_row(row.values, config, label_count=2 if raw.format == "pdf" else 1)]
    if order == "desc":
        rows = list(reversed(rows))
    opening = metadata.get("opening_balance")
    previous = opening.normalized if opening and isinstance(opening.normalized, Decimal) else None
    hints = {}
    number_text = getattr(raw, "number_text", str) if raw.format == "pdf" else str
    for row in rows:
        amount = _decimal(number_text(row.values.get(amount_column, "")), config)
        current = _decimal(number_text(row.values.get(balance_column, "")), config)
        if amount is not None and current is not None and previous is not None:
            delta = current - previous
            if delta and abs(delta) == abs(amount):
                source = row.field_sources.get(balance_column, row.source)
                hints[id(row)] = ("inflow" if delta > 0 else "outflow", row.values.get(balance_column, ""), source)
        previous = current
    return hints


def normalize(raw: RawStatement, config: dict | None = None, account: str | None = None) -> Statement:
    """Приводит выписку к общей модели, сохраняя исходные значения и привязку полей к документу."""
    config = config or {}
    issues = list(raw.issues)
    # Учитываем формат чисел конкретного PDF только при разборе, не меняя исходный текст.
    number_text = getattr(raw, "number_text", str) if raw.format == "pdf" else str
    if getattr(raw, "money_style", "") == "account_rub" and not config.get("column_map"):
        config = {**config, "column_map": {"posting_date": "Дата отражения по счету",
                                           "amount": "Сумма в валюте счета"}}
    if not raw.complete:
        issues.append(Issue("incomplete_source", "error", "document",
                            "Источник прочитан не полностью; экспорт полной выписки невозможен"))
    metadata: dict[str, FieldValue] = {}
    chosen_account = account or (raw.metadata.get("account") if raw.format == "pdf" else None)
    if raw.format == "one_c":
        invalid_selection = chosen_account is not None and chosen_account not in raw.accounts
        if invalid_selection:
            issues.append(Issue("invalid_account_selection", "error", "document", "Выбранный счёт не указан среди счетов владельца"))
            chosen_account = None
        if chosen_account is None and not invalid_selection:
            if len(raw.accounts) == 1:
                chosen_account = raw.accounts[0]
            elif len(raw.accounts) > 1:
                issues.append(Issue("multiple_accounts", "error", "document", "Нужно выбрать счёт"))
            else:
                chosen_account = raw.metadata.get("РасчСчет")
        metadata_values = dict(raw.metadata)
        metadata_sources = dict(raw.metadata_sources)
        matching_sections = [section for section in raw.account_sections
                             if section.values.get("РасчСчет") == chosen_account]
        aggregated: set[str] = set()
        if len(matching_sections) == 1:
            metadata_values.update(matching_sections[0].values)
            metadata_sources.update(matching_sections[0].field_sources)
        elif len(matching_sections) > 1:
            merged = _merge_account_sections(matching_sections, issues, config)
            if merged:
                values, sources, aggregated = merged
                metadata_values.update(values)
                metadata_sources.update(sources)
        for key, value in metadata_values.items():
            metadata[key] = _field(value, value, metadata_sources.get(key, SourceRef("one_c", column=key)))
        for target, candidates in ONE_C_METADATA.items():
            key = next((candidate for candidate in candidates if candidate in metadata_values), None)
            if key is None:
                continue
            value = metadata_values[key]
            source = metadata_sources.get(key, SourceRef("one_c", column=key))
            if target in ("opening_balance", "closing_balance", "total_income", "total_expense"):
                normalized = _decimal(value, config)
                transformation = "decimal_from_string"
            elif target in ("period_start", "period_end"):
                normalized = _date(value, config)
                transformation = "date_from_string"
            else:
                normalized = value.strip()
                transformation = "trim" if normalized != value else None
            metadata[target] = _field(value, normalized, source, transformation if normalized is not None else None)
            if key in aggregated and normalized is not None:
                metadata[target].transformations.insert(0, "merged_account_sections")
            if normalized is None:
                issues.append(Issue("invalid_metadata", "error", "field", f"Недопустимое значение {target}", source))
        _one_c_currency(chosen_account, metadata, issues)
    if raw.format != "one_c":
        for key, value in raw.metadata.items():
            source = raw.metadata_sources.get(key, SourceRef(raw.format, column=key))
            if key in ("opening_balance", "closing_balance", "total_income", "total_expense"):
                normalized = _decimal(number_text(value), config)
                transform = "decimal_from_string"
                if (key == "total_expense" and getattr(raw, "printed_turnovers", "") == "card"
                        and normalized is not None and normalized < 0):
                    normalized, transform = -normalized, "absolute_expense"
            elif key == "currency" and ((value == "810" and getattr(raw, "money_style", "") == "bilingual")
                                        or (value == "₽" and getattr(raw, "money_style", "") == "account_rub")):
                normalized, transform = "RUB", "russian_rouble_label"
            elif key in ("period_start", "period_end"):
                normalized = _date(value, config, fallback=True)
                transform = "date_from_string"
            else:
                normalized = value.strip()
                transform = "trim" if normalized != value else None
            metadata[key] = _field(value, normalized, source, transform if normalized is not None else None)
            if normalized is None:
                issues.append(Issue("invalid_metadata", "error", "field", f"Недопустимое значение {key}", source))
    if raw.format != "one_c" and config.get("statement_currency") and "currency" not in metadata:
        metadata["currency"] = FieldValue(None, config["statement_currency"].strip().upper(),
                                          SourceRef(raw.format, column="currency"), ["template_constant"])
    columns = {}
    if raw.format in ("csv", "pdf"):
        columns = {field: _csv_column(field, raw.headers, config, issues) for field in CSV_ALIASES}
    balance_hints = _running_balance_hints(raw, columns, config, metadata, issues)
    transactions: list[Transaction] = []
    assumed_directions = 0
    for row in raw.rows:
        if raw.format in ("csv", "pdf") and is_total_row(row.values, config,
                                                          label_count=2 if raw.format == "pdf" else 1):
            continue
        fields: dict[str, FieldValue] = {}
        keys = ONE_C_KEYS if raw.format == "one_c" else {key: (column,) for key, column in columns.items() if column}
        for target, candidates in keys.items():
            source_key = next((key for key in candidates if key in row.values and row.values[key] != ""), None)
            if source_key is None:
                continue
            value = row.values[source_key]
            source = row.field_sources.get(source_key, row.source)
            if target in ("amount", "income", "expense", "balance_after"):
                numeric = number_text(value)
                normalized = _decimal(numeric, config)
                transform = ("pdf_printed_amount" if numeric != value else "decimal_from_string") if normalized is not None else None
            elif target == "document_number" and getattr(raw, "money_style", "") == "bilingual":
                normalized = value.replace("\n", "")
                transform = "join_pdf_identifier" if normalized != value else None
            elif target in ("posting_date", "document_date"):
                normalized = _date(value, config)
                transform = "date_from_string" if normalized is not None else None
            else:
                normalized = value.strip()
                transform = "trim" if normalized != value else None
            fields[target] = _field(value, normalized, source, transform)
            if normalized is None:
                code = "invalid_amount" if target in ("amount", "income", "expense", "balance_after") else "invalid_date"
                issues.append(Issue(code, "error", "field", f"Недопустимое значение поля {target}", source))
        if raw.format in ("csv", "pdf"):
            income = fields.get("income")
            expense = fields.get("expense")
            income_present = income and income.normalized not in (None, Decimal(0))
            expense_present = expense and expense.normalized not in (None, Decimal(0))
            side = "inflow" if income_present and not expense_present else "outflow" if expense_present and not income_present else None
            if income_present and expense_present:
                issues.append(Issue("ambiguous_amount_columns", "error", "row",
                                    "В одной операции заполнены приход и расход", row.source))
            if "amount" not in fields and side:
                source_field = income if side == "inflow" else expense
                fields["amount"] = _field(source_field.raw or "", source_field.normalized,
                                          source_field.source, "income_as_amount" if side == "inflow" else "expense_as_amount")
            amount_field = fields.get("amount")
            if side and amount_field and amount_field.normalized is not None:
                side_amount = income.normalized if side == "inflow" else expense.normalized
                if abs(amount_field.normalized) != abs(side_amount):
                    issues.append(Issue("amount_side_mismatch", "error", "row",
                                        "Сумма не совпадает с колонкой прихода или расхода", row.source))
            explicit = fields.get("direction")
            explicit_value = _direction(explicit.raw or "", config) if explicit else None
            if explicit and explicit_value is None:
                explicit.normalized = None
                issues.append(Issue("invalid_direction", "error", "field",
                                    "Неизвестное значение направления операции", explicit.source))
            elif columns.get("direction") and not explicit:
                issues.append(Issue("missing_direction_value", "error", "row",
                                    "Не заполнено направление операции", row.source))
            signed = None
            if amount_field and amount_field.normalized is not None:
                if number_text(amount_field.raw or "").strip().startswith("-"):
                    signed = "outflow"
                elif number_text(amount_field.raw or "").strip().startswith("+"):
                    signed = "inflow"
                if amount_field.normalized < 0:
                    amount_field.normalized = -amount_field.normalized
                    amount_field.transformations.append("absolute_amount")
            if explicit_value and ((side and side != explicit_value) or (signed and signed != explicit_value)):
                explicit.normalized = None
                issues.append(Issue("direction_conflict", "error", "row",
                                    "Тип операции противоречит знаку суммы или колонке прихода/расхода", row.source))
            elif side and signed and side != signed:
                issues.append(Issue("direction_conflict", "error", "row",
                                    "Знак суммы противоречит колонке прихода/расхода", row.source))
            elif explicit_value:
                explicit.normalized = explicit_value
                explicit.transformations.append("direction_value_map")
            elif not explicit and not columns.get("direction") and side:
                source_field = income if side == "inflow" else expense
                fields["direction"] = _field(source_field.raw or "", side, source_field.source,
                                             "income_column" if side == "inflow" else "expense_column")
            hint = balance_hints.get(id(row))
            if hint and signed and hint[0] != signed and not explicit and not side:
                issues.append(Issue("direction_conflict", "error", "row",
                                    "Знак суммы противоречит изменению остатка", row.source))
            if not explicit and not columns.get("direction") and not side and hint and not signed:
                fields["direction"] = _field(hint[1], hint[0], hint[2], "running_balance")
            elif (not explicit and not columns.get("direction") and not side
                  and amount_field and amount_field.normalized is not None):
                if signed:
                    fields["direction"] = _field(amount_field.raw or "", signed, amount_field.source, "amount_sign")
                else:
                    assumed = config.get("unsigned_direction", "unknown" if getattr(raw, "money_style", "") == "account_rub"
                                         else "inflow")
                    if assumed == "unknown":
                        issues.append(Issue("direction_unresolved", "error", "row",
                                            "Для суммы без знака нужно указать направление", row.source))
                    else:
                        fields["direction"] = _field(amount_field.raw or "", assumed, amount_field.source,
                                                     "unsigned_direction_rule")
        elif raw.format == "one_c":
            _one_c_movement(row, fields, chosen_account, config, issues)
        if chosen_account and raw.format in ("csv", "pdf"):
            row_account = fields.get("account")
            if row_account and row_account.normalized != chosen_account:
                issues.append(Issue("mixed_accounts", "error", "row", "Операция другого счёта исключена", row.source))
                continue
            if columns.get("account") and row_account is None:
                issues.append(Issue("account_unresolved", "error", "row", "Счёт операции неизвестен", row.source))
                continue
        if chosen_account and raw.format == "one_c":
            side_accounts = {str(fields[key].normalized) for key in ("payer_account", "payee_account") if key in fields}
            if side_accounts and chosen_account not in side_accounts:
                issues.append(Issue("mixed_accounts", "error", "row", "Операция другого счёта исключена", row.source))
                continue
            if not side_accounts and len(raw.accounts) > 1:
                issues.append(Issue("account_unresolved", "error", "row", "Счёт операции неизвестен", row.source))
                continue
        transactions.append(Transaction(fields, row.source))
        if "unsigned_direction" not in config and "direction" in fields and \
                "unsigned_direction_rule" in fields["direction"].transformations:
            assumed_directions += 1
    if assumed_directions:
        issues.append(Issue("direction_assumed", "warning", "document",
                            f"Для {assumed_directions} операций без знака направление принято как приход; проверьте правило шаблона"))
    if raw.format in ("csv", "pdf") and account is None:
        accounts = {str(tx.fields["account"].normalized) for tx in transactions if "account" in tx.fields}
        if len(accounts) == 1:
            chosen_account = next(iter(accounts))
        elif len(accounts) > 1:
            issues.append(Issue("multiple_accounts", "error", "document", "Нужно выбрать счёт"))
    totals: dict[str, FieldValue] = {}
    if raw.format in ("csv", "pdf") and raw.total_rows and columns.get("amount"):
        total_row = raw.total_rows[-1]
        column = columns["amount"]
        value = total_row.values.get(column, "")
        parsed = _decimal(value, config)
        totals["amount"] = _field(value, parsed, total_row.field_sources.get(column, total_row.source), "decimal_from_string" if parsed is not None else None)
        if parsed is None:
            issues.append(Issue("invalid_total", "error", "field", "Недопустимая итоговая сумма", totals["amount"].source))
    statement = Statement(raw.format, chosen_account, transactions, metadata, totals, issues)
    from .validate import validate
    validate(statement, raw, config)
    return statement
