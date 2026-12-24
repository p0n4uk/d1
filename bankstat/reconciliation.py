"""Сверка итогов одной выписки. Чтение файла, сверка и допуск к 1С независимы."""

from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

from .export_1c import CONTROL_ERRORS, INCOMPLETE_CODES
from .transaction_view import DIRECTIONS, field


_CURRENCIES = {
    "RUR": "RUB", "643": "RUB", "810": "RUB", "РУБ": "RUB", "РУБ.": "RUB", "₽": "RUB",
    "840": "USD", "978": "EUR", "156": "CNY",
}
_ACCOUNTS = {"multiple_accounts", "mixed_accounts", "account_unresolved", "invalid_account_selection"}
_ACTIONS = {
    "possible_duplicate": "Сопоставьте дату, сумму и номер с выпиской. Похожие строки не удалены.",
    "ocr_review": "Сверьте суммы, даты и реквизиты с изображением страницы.",
    "direction_assumed": "Проверьте правило для сумм без знака в шаблоне.",
    "card_payment_unconfirmed": "Сверьте статус в банке. В итогах только проведённые операции.",
    "table_not_found": "Проверьте границы таблицы на этой странице.",
    "account_unresolved": "Проверьте выбранный счёт и стороны платежа.",
    "multiple_accounts": "Выберите один счёт и обработайте файл заново.",
}
_FIELD_NAMES = {
    "amount": "сумма", "direction": "направление", "posting_date": "дата операции",
    "document_date": "дата документа", "income": "приход", "expense": "расход",
    "balance_after": "остаток после операции", "opening_balance": "начальный остаток",
    "closing_balance": "конечный остаток", "total_income": "итог прихода",
    "total_expense": "итог расхода", "period_start": "начало периода", "period_end": "конец периода",
}


def _decimal(value):
    """Не разворачиваем неограниченную степень из ручной правки в строку ответа."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or amount.adjusted() > 1000 or amount.as_tuple().exponent < -1000:
        return None
    return amount if amount else Decimal(0)


def _text(amount):
    return format(amount, "f") if amount is not None else None


def _currency(value):
    code = str(value or "").strip().upper()
    return _CURRENCIES.get(code, code) or None


def _date(value):
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _record(source):
    if source and source.get("record") is not None:
        return source.get("kind"), source.get("page"), source["record"]
    return None


def _operations(result, codes):
    """Суммируем все операции или ни одной. Непрочитанные строки не равны нулю."""
    rows, meta = result["transactions"], result["metadata"]
    base = _currency(field(meta, "currency"))
    currencies = {base} if base else set()
    owner = result.get("account")
    accounts = {value for value in (owner, field(meta, "account")) if value}
    totals = {"inflow": Decimal(0), "outflow": Decimal(0)}
    first, last = _date(field(meta, "period_start")), _date(field(meta, "period_end"))
    has_period = first is not None and last is not None and first <= last
    inside_period = has_period
    invalid_amount = False
    invalid_account = False
    # Правка одной операции не должна скрывать конфликт в другой строке.
    conflicted = {_record(issue.get("source")) for issue in result.get("issues", [])
                  if issue["code"] in {"direction_conflict", "amount_side_mismatch", "ambiguous_amount_columns"}}
    for row in rows:
        fields = row["fields"]
        currencies.add(_currency(field(fields, "currency")) if "currency" in fields else base)
        if conflicted and (record := _record(row.get("source"))) in conflicted and record is not None:
            if any("manual_correction" in fields.get(name, {}).get("transformations", [])
                   for name in ("amount", "income", "expense", "direction")):
                conflicted.remove(record)
        if account := field(fields, "account"):
            accounts.add(account)
        side = field(fields, "direction")
        amount = _decimal(field(fields, "amount"))
        if side not in DIRECTIONS or amount is None or amount < 0:
            invalid_amount = True
        else:
            totals[side] += amount
            if result.get("format") == "one_c" and owner:
                payer, payee = field(fields, "payer_account"), field(fields, "payee_account")
                if (payer == owner) != (side == "outflow") or (payee == owner) != (side == "inflow"):
                    invalid_account = True
        if inside_period:
            day = _date(field(fields, "posting_date"))
            inside_period = day is not None and first <= day <= last

    currency = next(iter(currencies)) if len(currencies) == 1 else None
    reason, balance_reason = None, None
    if not rows:
        reason = "Нет операций для сверки."
    elif codes & _ACCOUNTS or len(accounts) > 1 or invalid_account:
        reason = "Не все операции относятся к одному счёту. Проверьте выбор счёта."
    elif codes & CONTROL_ERRORS:
        reason = "Проверьте противоречия в строках выписки и секциях счёта."
    elif codes & INCOMPLETE_CODES:
        reason = "Проверьте полноту выписки и секции счёта."
    elif codes & {"account_currency_unknown", "account_currency_conflict"}:
        currency = None
        reason = "Проверьте валюту счёта в выписке."
    elif not currency:
        reason = ("В выписке разные валюты. Суммы не объединены." if len(currencies - {None}) > 1
                  else "Не для всех операций известна валюта. Проверьте её в шаблоне.")
    elif invalid_amount:
        reason = "Есть операции без корректной суммы или направления."
    elif conflicted:
        reason = "Сумма или направление противоречат другим полям операции."
    elif not owner and not codes & {"turnover_ok", "turnover_mismatch"}:
        reason = "Не определён счёт выписки."
    elif (result.get("format") == "one_c" and "turnover_not_applicable" in codes
          and not codes & {"balance_ok", "balance_mismatch", "balance_not_applicable"}
          and "total_income" in meta and "total_expense" in meta):
        reason = "Не удалось подтвердить обороты выбранной секции счёта."
    elif first and last and first > last:
        reason = "Конец периода указан раньше начала. Проверьте даты выписки."
    elif has_period and not inside_period:
        reason = "Есть операции без даты или вне периода выписки."

    # Для карточной сводки возможна сверка напечатанных оборотов без номера счёта.
    # Конечный остаток, напротив, всегда требует подтверждённых счёта и периода.
    if not owner:
        balance_reason = "Для сверки остатка нужен счёт выписки."
    elif not has_period:
        balance_reason = "Для сверки остатка укажите начало и конец периода."
    for issue in result.get("issues", []):
        if issue["code"] == "balance_not_applicable" and "account_not_single" in issue["message"]:
            reason = "Остатки и обороты не привязаны к выбранному счёту."
    if reason:
        return currency, None, None, reason, reason
    return currency, totals["inflow"], totals["outflow"], None, balance_reason


def _check(key, declared, calculated, reason):
    declared = declared or {}
    expected = _decimal(declared.get("normalized"))
    if not reason and expected is None:
        reason = "Не удалось прочитать итог в выписке." if declared else "В выписке нет контрольного значения."
    # Не подставляем расчётную цифру вместо отсутствующей в источнике.
    diff = calculated - expected if not reason and calculated is not None else None
    status = "unavailable" if diff is None else ("mismatch" if diff else "ok")
    # Для нескольких дневных секций 1С сохраняется адрес первого слагаемого, а не суммы.
    # У граничных остатков, в отличие от оборотов, остаются собственные строки.
    merged = key != "closing_balance" and "merged_account_sections" in declared.get("transformations", [])
    return {"key": key, "status": status, "expected": _text(expected), "actual": _text(calculated),
            "diff": _text(diff), "reason": reason, "source": None if merged else declared.get("source")}


def _alerts(result, export_check):
    """Отображаем решение того же валидатора, который разрешает выдачу файла 1С."""
    alerts = []
    for group, kind in (("blockers", "blocker"), ("warnings", "warning")):
        for notice in export_check.get(group, []):
            alerts.append({"kind": kind, "action": "", "count": 1, "examples": [], "source": None, **notice})

    diagnostics = [issue for issue in result.get("issues", [])
                   if issue["severity"] in {"warning", "error"}
                   and issue["code"] not in {"balance_mismatch", "turnover_mismatch"}]
    if not diagnostics:
        return alerts
    # Не дублируем одно и то же поле одновременно в причинах блокировки и общих замечаниях.
    blocked_fields = {sample.get("field") for notice in export_check.get("blockers", [])
                      for sample in notice.get("examples", [])}
    # Номер записи в исходнике может отличаться от номера операции: шапки,
    # итоги и неподтверждённые операции исключаются ещё при чтении.
    rows = result["transactions"]
    by_record = {_record(row.get("source")): index for index, row in enumerate(rows)}
    by_record.pop(None, None)
    grouped = {}
    for issue in diagnostics:
        code = issue["code"]
        source = issue.get("source")
        index = by_record.get(_record(source))
        message = issue["message"]
        if code in {"invalid_date", "invalid_amount", "invalid_metadata", "missing_amount",
                    "missing_direction", "missing_posting_date"}:
            name = code.removeprefix("missing_") if code.startswith("missing_") else message.rpartition(" ")[-1]
            if name in _FIELD_NAMES:
                if name in blocked_fields:
                    continue
                corrected = rows[index]["fields"].get(name, {}) if index is not None else {}
                if "manual_correction" in corrected.get("transformations", []):
                    continue
                message = f"При чтении не определено поле «{_FIELD_NAMES[name]}»."
        key = code, message
        group = grouped.setdefault(key, {
            "kind": "warning", "code": code, "message": message,
            "action": _ACTIONS.get(code, "Сверьте с исходником и проверьте настройки импорта."),
            "count": 0, "source": source, "examples": [],
        })
        group["count"] += 1
        if index is not None and len(group["examples"]) < 5:
            example = {"operation": index + 1, "transaction_id": str(index)}
            if source.get("page"):
                example["page"] = source["page"]
            group["examples"].append(example)
    return alerts + list(grouped.values())


def build_reconciliation(result: dict, export_check: dict) -> dict:
    """Сверяет весь effective_result задания, независимо от фильтров и страницы таблицы.

    expected взят из выписки, actual посчитан по операциям, diff = actual − expected.
    Статус сверки показывает только состояние трёх проверок, не готовность к экспорту.
    """
    meta = result["metadata"]
    codes = {issue["code"] for issue in result.get("issues", [])}
    with localcontext() as ctx:
        # 1001 цифра до точки, до 1000 после и запас для суммы до 100 тысяч строк.
        ctx.prec = 2020
        currency, income, expense, reason, balance_reason = _operations(result, codes)
        if currency == "RUB" and any(item["code"] == "statement_currency_invalid"
                                     for item in export_check.get("blockers", [])):
            currency = income = expense = None
            reason = balance_reason = "Код счёта не подтверждает рублёвую валюту выписки."
        source_lost = any(item["code"] in {"source_changed", "source_not_found", "document_not_found"}
                          for item in export_check.get("blockers", []))
        if source_lost:
            reason = balance_reason = "Исходник не подтверждён. Показаны сохранённые значения."
        opening = _decimal(field(meta, "opening_balance"))
        if not balance_reason and opening is None:
            balance_reason = "Не определён начальный остаток."
        closing = None if balance_reason else opening + income - expense
        checks = [
            _check("income", meta.get("total_income"), income, reason),
            _check("expense", meta.get("total_expense"), expense, reason),
            _check("closing_balance", meta.get("closing_balance"), closing, balance_reason),
        ]
    opening_source = (meta.get("opening_balance") or {}).get("source")
    alerts = _alerts(result, export_check)
    if source_lost:
        opening_source = None
        for item in checks + alerts:
            item["source"] = None
        for alert in alerts:
            alert["examples"] = []
    statuses = {check["status"] for check in checks}
    if "mismatch" in statuses:
        status = "mismatch"
    elif len(statuses) > 1:
        status = "partial"
    else:
        status = statuses.pop()
    return {"status": status, "currency": currency, "opening_balance": _text(opening),
            "opening_source": opening_source,
            "operation_count": len(result["transactions"]), "checks": checks,
            "export": export_check, "alerts": alerts}
