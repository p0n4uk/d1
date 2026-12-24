"""Structural and field-level diagnostics without dropping transactions."""

from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
import re

from .domain import Issue, RawStatement, SourceRef, Statement, to_dict


def _one_c_account_balances(statement: Statement, raw: RawStatement) -> bool:
    """Header balances describe the only account; with several, only that account's section counts."""
    if statement.account not in raw.accounts:
        return False
    return len(raw.accounts) == 1 or any(section.values.get("РасчСчет") == statement.account
                                         for section in raw.account_sections)


def _check_balance(statement: Statement, raw: RawStatement) -> Issue | None:
    metadata = statement.metadata
    if not any(key in metadata for key in ("opening_balance", "closing_balance")):
        return None
    opening = metadata.get("opening_balance")
    closing = metadata.get("closing_balance")
    start = metadata.get("period_start")
    end = metadata.get("period_end")
    reasons = []
    if not raw.complete:
        reasons.append("incomplete_document")
    if any(issue.code in ("mixed_accounts", "account_unresolved", "multiple_accounts") for issue in statement.issues):
        reasons.append("account_not_single")
    if raw.format == "one_c" and not _one_c_account_balances(statement, raw):
        reasons.append("account_not_single")
    if not statement.account:
        reasons.append("account_unknown")
    if not (opening and closing and isinstance(opening.normalized, Decimal) and isinstance(closing.normalized, Decimal)):
        reasons.append("balances_unknown")
    if not (start and end and isinstance(start.normalized, date) and isinstance(end.normalized, date)
            and start.normalized <= end.normalized):
        reasons.append("period_unknown")
    currencies = {str(tx.fields["currency"].normalized) for tx in statement.transactions
                  if "currency" in tx.fields and tx.fields["currency"].normalized}
    if "currency" in metadata and metadata["currency"].normalized:
        currencies.add(str(metadata["currency"].normalized))
    if len(currencies) != 1:
        reasons.append("currency_not_single")
    accounts = {str(tx.fields["account"].normalized) for tx in statement.transactions
                if "account" in tx.fields and tx.fields["account"].normalized}
    if accounts and accounts != {statement.account}:
        reasons.append("account_not_single")
    for tx in statement.transactions:
        fields = tx.fields
        if not ("amount" in fields and isinstance(fields["amount"].normalized, Decimal)
                and "direction" in fields and fields["direction"].normalized in ("inflow", "outflow")):
            reasons.append("transaction_amount_or_direction_unknown")
            break
        posting = fields.get("posting_date")
        if start and end and isinstance(start.normalized, date) and isinstance(end.normalized, date):
            if not posting or not isinstance(posting.normalized, date) or not start.normalized <= posting.normalized <= end.normalized:
                reasons.append("transaction_outside_period")
                break
    if reasons:
        return Issue("balance_not_applicable", "info", "document", ", ".join(dict.fromkeys(reasons)))
    assert opening and closing
    income = sum((tx.fields["amount"].normalized for tx in statement.transactions
                  if tx.fields["direction"].normalized == "inflow"), Decimal(0))
    expense = sum((tx.fields["amount"].normalized for tx in statement.transactions
                   if tx.fields["direction"].normalized == "outflow"), Decimal(0))
    expected = opening.normalized + income - expense
    if expected == closing.normalized:
        return Issue("balance_ok", "info", "document", "Остатки согласованы")
    return Issue("balance_mismatch", "error", "document", "Конечный остаток не равен начальному плюс приход минус расход")


def _check_turnovers(statement: Statement, raw: RawStatement) -> Issue | None:
    metadata = statement.metadata
    if not any(key in metadata for key in ("total_income", "total_expense")):
        return None
    income_field = metadata.get("total_income")
    expense_field = metadata.get("total_expense")
    # Печатные итоги таблицы сопоставимы и без номера счёта. Это проверка
    # сумм строк, а не утверждение о полноте выписки или принадлежности счёта.
    printed = getattr(raw, "printed_turnovers", "")
    if (not raw.complete or (not statement.account and not printed) or not statement.transactions
            or not income_field or not expense_field
            or not isinstance(income_field.normalized, Decimal)
            or not isinstance(expense_field.normalized, Decimal)
            or any(issue.code in ("mixed_accounts", "account_unresolved", "multiple_accounts")
                   for issue in statement.issues)
            or (raw.format == "one_c" and not _one_c_account_balances(statement, raw))
            or any("amount" not in tx.fields or not isinstance(tx.fields["amount"].normalized, Decimal)
                   or "direction" not in tx.fields or tx.fields["direction"].normalized not in ("inflow", "outflow")
                   for tx in statement.transactions)):
        return Issue("turnover_not_applicable", "info", "document", "Недостаточно данных для сверки оборотов")
    income = sum((tx.fields["amount"].normalized for tx in statement.transactions
                  if tx.fields["direction"].normalized == "inflow"), Decimal(0))
    expense = sum((tx.fields["amount"].normalized for tx in statement.transactions
                   if tx.fields["direction"].normalized == "outflow"), Decimal(0))
    if income != income_field.normalized or expense != expense_field.normalized:
        if printed:
            source = income_field.source if income != income_field.normalized else expense_field.source
            return Issue("turnover_mismatch", "warning" if printed == "card" else "error", "document",
                         f"По операциям приход {income:.2f} и расход {expense:.2f}; в сводке "
                         f"{income_field.normalized:.2f} и {expense_field.normalized:.2f}. "
                         "Сверьте период и полноту выписки.", source)
        return Issue("turnover_mismatch", "error", "document", "Обороты по операциям не совпадают с итогами выписки")
    if printed:
        return Issue("turnover_ok", "info", "document", "Суммы строк совпадают с напечатанными оборотами.")
    return Issue("turnover_ok", "info", "document", "Обороты согласованы")


def _section_controls(raw: RawStatement, account: str | None, movements, config: dict) -> list[Issue]:
    """Проверяем каждую секцию: ошибки двух дней могут взаимно погаситься в общем итоге."""
    if raw.format != "one_c" or not account:
        return []
    sections = [section for section in raw.account_sections if section.values.get("РасчСчет") == account]
    if len(sections) < 2:
        return []
    from .normalize import _date, _decimal
    days: dict[date, list[Decimal]] = {}
    for posting, amount, direction in movements:
        if not (isinstance(posting, date) and isinstance(amount, Decimal) and direction in ("inflow", "outflow")):
            return []
        totals = days.setdefault(posting, [Decimal(0), Decimal(0)])
        totals[0 if direction == "inflow" else 1] += amount
    issues = []
    seen = set()
    for section in sections:
        key = tuple(sorted(section.values.items()))
        if key in seen:
            continue
        seen.add(key)
        start = _date(section.values.get("ДатаНачала", ""), config)
        end = _date(section.values.get("ДатаКонца", ""), config)
        if start is None or end is None or start > end:
            continue  # Разрывы, пересечения и неизвестный период проверяет сборка секций.
        controls = {key: _decimal(section.values[key]) for key in
                    ("ВсегоПоступило", "ВсегоСписано", "НачальныйОстаток", "КонечныйОстаток")
                    if key in section.values}
        period = start.strftime("%d.%m.%Y") if start == end else f"{start:%d.%m.%Y}–{end:%d.%m.%Y}"
        if any(number is None for number in controls.values()):
            issues.append(Issue("section_amount_invalid", "error", "section",
                                f"За {period} не удалось прочитать итог секции счёта.", section.source))
            continue
        found = [Decimal(0), Decimal(0)]
        for day, values in days.items():
            if start <= day <= end:
                found[0] += values[0]
                found[1] += values[1]
        income, expense = controls.get("ВсегоПоступило"), controls.get("ВсегоСписано")
        if (income is not None and found[0] != income) or (expense is not None and found[1] != expense):
            issues.append(Issue("section_turnover_mismatch", "error", "section",
                                f"За {period} обороты документов (+{found[0]} / −{found[1]}) "
                                "не совпадают с секцией счёта.", section.source))
        opening, closing = controls.get("НачальныйОстаток"), controls.get("КонечныйОстаток")
        if opening is not None and closing is not None and opening + found[0] - found[1] != closing:
            issues.append(Issue("section_balance_mismatch", "error", "section",
                                f"За {period} остаток по движениям {opening + found[0] - found[1]}, "
                                f"в секции счёта {closing}.", section.source))
    return issues


def _running_controls(entries, opening) -> list[Issue]:
    """Знак изменения остатка должен согласоваться и с явно заданным направлением."""
    issues = []
    previous = opening
    complete = True
    checked = 0
    for amount, side, current, source in entries:
        if previous is None or current is None or amount is None or side not in ("inflow", "outflow"):
            complete = False
            if previous is None and amount is not None:
                issues.append(Issue("balance_step_unknown", "warning", "row",
                                    "Нет предыдущего остатка для проверки направления", source))
        else:
            checked += 1
            if current - previous != (amount if side == "inflow" else -amount):
                issues.append(Issue("balance_step_mismatch", "error", "row",
                                    "Сумма или направление операции не совпадают с изменением остатка. "
                                    "Сверьте строку и порядок операций.", source))
        previous = current
    if checked and complete and not issues:
        issues.append(Issue("running_balance_ok", "info", "document",
                            "Каждая сумма и её направление совпадают с изменением остатка"))
    return issues


def _normalized(fields, key):
    return fields[key].normalized if key in fields else None


def _saved_amount(value):
    """Для сверки старых заданий читаем сохранённые числа, не изменяя исходный результат."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or amount.adjusted() > 1000 or amount.as_tuple().exponent < -1000:
        return None
    return amount


def _saved_day(value):
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def refresh_controls(result: dict, source: bytes, config: dict) -> None:
    """Обновляем только рабочую копию: пользователь мог исправить сумму, направление или дату.

    В ранних заданиях нет промежуточных остатков секций и дублирующихся
    реквизитов. Для 1С берём их из уже проверенного исходного файла.
    """
    from .transaction_view import field
    rows = result["transactions"]
    order = config.get("balance_order")
    with localcontext() as ctx:
        ctx.prec = 2020
        if result["format"] == "one_c":
            from .extract_1c import extract_1c
            raw = extract_1c(source, config)
            replace = {"conflicting_requisite", "section_turnover_mismatch",
                       "section_balance_mismatch", "section_amount_invalid"}
            updated = [i for i in raw.issues if i.code == "conflicting_requisite"]
            movements = ((_saved_day(field(row["fields"], "posting_date")),
                          _saved_amount(field(row["fields"], "amount")), field(row["fields"], "direction"))
                         for row in rows)
            updated.extend(_section_controls(raw, result.get("account"), movements, config))
        elif order in ("asc", "desc"):
            replace = {"balance_step_mismatch", "balance_step_unknown", "running_balance_ok"}
            entries = ((_saved_amount(field(row["fields"], "amount")), field(row["fields"], "direction"),
                        _saved_amount(field(row["fields"], "balance_after")), SourceRef(**row["source"]))
                       for row in (reversed(rows) if order == "desc" else rows))
            updated = _running_controls(entries, _saved_amount(field(result["metadata"], "opening_balance")))
        else:
            return
    result["issues"] = [i for i in result["issues"] if i["code"] not in replace] + to_dict(updated)


def validate(statement: Statement, raw: RawStatement, config: dict | None = None) -> list[Issue]:
    config = config or {}
    existing = {(issue.code, issue.scope, issue.source.record if issue.source else None, issue.source.line if issue.source else None) for issue in statement.issues}
    seen_operations = set()
    for transaction in statement.transactions:
        for field in ("posting_date", "amount", "direction"):
            if field not in transaction.fields:
                issue = Issue(f"missing_{field}", "error", "row", f"Отсутствует поле {field}", transaction.source)
                key = (issue.code, issue.scope, transaction.source.record, transaction.source.line)
                if key not in existing:
                    statement.issues.append(issue)
                    existing.add(key)
        fields = transaction.fields
        date_value = fields.get("posting_date")
        amount_value = fields.get("amount")
        if date_value and date_value.normalized and amount_value and isinstance(amount_value.normalized, Decimal):
            identity = tuple(fields[name].normalized if name in fields else None for name in
                             ("posting_date", "amount", "direction", "account", "document_number",
                              "bank_id", "payer_account", "payee_account", "purpose", "balance_after"))
            # CSV normalization stores the date only; keep a parsed timestamp's
            # time in the identity so two journeys on the same day stay distinct.
            if raw.format == "csv" and date_value.raw:
                timestamp = re.search(r"[ T](\d{2}:\d{2}(?::\d{2})?)$", date_value.raw.strip())
                if timestamp:
                    identity += (timestamp.group(1),)
            if identity in seen_operations:
                issue = Issue("possible_duplicate", "warning", "row", "Возможный дубль операции; требуется проверка", transaction.source)
                key = (issue.code, issue.scope, transaction.source.record, transaction.source.line)
                if key not in existing:
                    statement.issues.append(issue)
                    existing.add(key)
            seen_operations.add(identity)
    if not statement.transactions and not any(issue.code == "empty_document" for issue in statement.issues):
        statement.issues.append(Issue("no_transactions", "error", "document", "Операции не найдены"))
    balance_issue = _check_balance(statement, raw)
    if balance_issue and not any(issue.code == balance_issue.code for issue in statement.issues):
        statement.issues.append(balance_issue)
    turnover_issue = _check_turnovers(statement, raw)
    if turnover_issue and not any(issue.code == turnover_issue.code for issue in statement.issues):
        statement.issues.append(turnover_issue)
    movements = ((_normalized(tx.fields, "posting_date"), _normalized(tx.fields, "amount"),
                  _normalized(tx.fields, "direction")) for tx in statement.transactions)
    checks = _section_controls(raw, statement.account, movements, config)
    if (order := config.get("balance_order")) and raw.format in ("csv", "pdf"):
        rows = statement.transactions
        entries = ((_normalized(tx.fields, "amount"), _normalized(tx.fields, "direction"),
                    _normalized(tx.fields, "balance_after"), tx.source)
                   for tx in (reversed(rows) if order == "desc" else rows))
        checks.extend(_running_controls(entries, _normalized(statement.metadata, "opening_balance")))
    prior = {issue.code for issue in statement.issues}
    statement.issues.extend(check for check in checks if check.code not in prior)
    errors = [issue for issue in statement.issues if issue.severity == "error"]
    if any(issue.code == "ocr_required" for issue in statement.issues):
        statement.status = "ocr_required"
    else:
        statement.status = "ok" if not errors else ("partial" if statement.transactions else "error")
    return statement.issues
