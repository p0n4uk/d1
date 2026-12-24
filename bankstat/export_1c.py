"""Выгрузка выписки целиком в формате 1CClientBankExchange 1.03."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re


# В старых результатах неполную выписку можно распознать только по отдельным кодам ошибок.
INCOMPLETE_CODES = {
    "incomplete_source", "invalid_encoding", "corrupted_text", "row_limit_exceeded",
    "column_count_mismatch", "malformed_csv", "duplicate_headers", "missing_header",
    "invalid_marker", "unclosed_section", "unknown_section", "unexpected_section_end",
    "malformed_line", "missing_file_end", "trailing_content", "page_limit_exceeded",
    "pdf_page_without_text", "incompatible_pdf_header", "pdf_timeout", "malformed_pdf",
    "invalid_table_bbox", "invalid_table_number", "invalid_table_strategy", "ocr_required",
    "account_unresolved", "multiple_accounts", "invalid_account_selection",
    "section_turnover_mismatch", "account_sections_gap", "account_sections_overlap",
}


CONTROL_ERRORS = {
    "balance_step_mismatch", "duplicate_account_section", "section_balance_mismatch",
    "section_amount_invalid", "conflicting_requisite", "section_turnover_mismatch",
}


class ExportError(ValueError):
    def __init__(self, message: str, *, problems: list[dict] | None = None,
                 blockers: list[dict] | None = None, code: str = "statement_invalid",
                 blocked_operation_count: int = 0):
        self.code = code
        self.blockers = blockers or []
        self.blocked_operation_count = blocked_operation_count
        super().__init__(message)
        self.problems = problems or []


def _value(fields: dict, name: str):
    return (fields.get(name) or {}).get("normalized")


def _date(value, label: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError) as exc:
        raise ExportError(f"{label}: нужна корректная дата") from exc


def _money(value, label: str, *, negative: bool = False) -> int:
    """Переводит сумму в целые копейки. Ненулевые доли копейки отклоняет, а не округляет."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ExportError(f"{label}: нужна корректная сумма") from exc
    if not amount.is_finite() or (not negative and amount < 0):
        raise ExportError(f"{label}: недопустимая или неконечная сумма")
    _, digits, exponent = amount.as_tuple()
    if exponent < -2 and any(digits[exponent + 2:]):
        raise ExportError(f"{label}: доли копейки нельзя выгрузить без округления")
    # Проверяем порядок числа до форматирования: в правке может прийти короткая запись 1E+999999999.
    if amount.adjusted() > 1000:
        raise ExportError(f"{label}: слишком длинная сумма для выгрузки")
    return int(format(amount, ".2f").replace(".", ""))


def _amount(kopecks: int) -> str:
    return f"{'-' if kopecks < 0 else ''}{abs(kopecks) // 100}.{abs(kopecks) % 100:02d}"


def _identifier(value, label: str) -> str:
    text = str(value) if value is not None else ""
    if not text.strip() or text != text.strip() or any(ord(char) < 32 or char in "\x85\u2028\u2029" for char in text):
        raise ExportError(f"{label}: нужен исходный реквизит без управляющих символов")
    return text


def _account(value, label: str) -> str:
    text = _identifier(value, label)
    if not re.fullmatch(r"[0-9]{20}", text):
        raise ExportError(f"{label}: нужен расчётный счёт из 20 цифр")
    return text


def _currency(value) -> None:
    if str(value or "").strip().upper() not in {"RUB", "RUR", "643", "810", "РУБ", "РУБ.", "₽"}:
        raise ExportError("Для выгрузки в 1С должна быть явно известна рублёвая валюта (RUB); конвертация не выполняется")


def _clean(value) -> str:
    """Убирает переносы строк, но сохраняет «=» в значении: разделителем служит только первый знак."""
    text = str(value) if value is not None else ""
    if any(ord(char) < 32 and not char.isspace() for char in text):
        raise ExportError("Текстовый реквизит содержит управляющие символы")
    return " ".join(text.split())


# Эти ошибки объясняем отдельно: дата операции и дата документа не взаимозаменяемы.
_FIELD_ACTIONS = {
    "document_date": "Сверьте дату платёжного документа с источником. Если её нет в исходном файле, скачайте в интернет-банке выписку в формате «1С:КлиентБанк» или выберите выгрузку, где есть дата документа. Если колонка есть, проверьте её сопоставление в шаблоне и обработайте файл заново.",
    "document_number": "Сверьте номер платёжного документа с источником. Если номеров нет в выписке, скачайте банковскую выгрузку для 1С. Если колонка есть, проверьте её сопоставление в шаблоне.",
    "posting_date": "Сверьте дату проведения по выписке и проверьте колонку даты операции в шаблоне.",
    "direction": "Проверьте, где в источнике приход и расход, и укажите соответствующие колонки в шаблоне.",
    "amount": "Сверьте сумму с выпиской и проверьте формат денежных полей. Округление при выгрузке не выполняется.",
    "currency": "Для этого формата нужны операции в рублях. Если валюта есть в выписке, проверьте её сопоставление в шаблоне.",
}

_STATEMENT_ACTIONS = {
    "source_incomplete": "Откройте диагностику импорта. Проверьте указанные страницы, настройки шаблона и счёт; при необходимости скачайте полную выписку заново.",
    "statement_invalid": "Сверьте реквизиты и итоги с исходной выпиской. Если выбран неверный счёт или шаблон, обработайте файл заново с правильными настройками.",
    "no_operations": "Проверьте, есть ли операции в исходной выписке. Если есть, проверьте выбранный шаблон и запустите обработку заново.",
    "owner_account_invalid": "Укажите 20-значный счёт владельца в настройках импорта или используйте выписку, в которой он указан.",
    "statement_currency_invalid": _FIELD_ACTIONS["currency"],
}


def _row_errors(fields: dict, currency) -> list[tuple[str, str, str]]:
    """Проверяем независимые реквизиты за один проход, а не только первый сбой строки."""
    def direction(value):
        if value not in ("inflow", "outflow"):
            raise ExportError("Не определено направление операции")

    checks = [
        ("document_date", lambda value: _date(value, "Дата документа")),
        ("document_number", lambda value: _identifier(value, "Номер документа")),
        ("posting_date", lambda value: _date(value, "Дата операции")),
        ("direction", direction),
        ("amount", lambda value: _money(value, "Сумма операции")),
        ("currency", _currency),
    ]
    errors = []
    for field, check in checks:
        value = _value(fields, field) if field != "currency" or field in fields else currency
        try:
            check(value)
        except ExportError as exc:
            raw = (fields.get(field) or {}).get("raw")
            missing = not any(str(item).strip() for item in (value, raw) if item is not None)
            message = str(exc)
            if field == "document_date":
                message = ("Не найдена дата платёжного документа" if missing
                           else "Не удалось прочитать дату платёжного документа") + " (это не дата операции)."
            if field == "document_number" and missing:
                message = "Номер документа: не найден номер платёжного документа."
            errors.append((f"{field}_{'missing' if missing else 'invalid'}", field, message))
    return errors


def summarize_export_error(exc: ExportError) -> list[dict]:
    return exc.blockers or [{"code": exc.code, "message": str(exc),
                             "action": _STATEMENT_ACTIONS[exc.code]}]


def _document(fields: dict, account: str, currency) -> dict:
    direction = _value(fields, "direction")
    if direction not in ("inflow", "outflow"):
        raise ExportError("Не определено направление операции")
    amount = _money(_value(fields, "amount"), "Сумма операции")
    posting = _date(_value(fields, "posting_date"), "Дата операции")
    document_date = _date(_value(fields, "document_date"), "Дата документа")
    number = _identifier(_value(fields, "document_number"), "Номер документа")
    kind = _identifier(_value(fields, "document_type"), "Вид документа") if "document_type" in fields else None
    _currency(_value(fields, "currency") if "currency" in fields else currency)
    for name, expected in (("income", "inflow"), ("expense", "outflow")):
        if name in fields:
            side = _money(_value(fields, name), name)
            if side and (expected != direction or side != amount):
                raise ExportError("Сумма или направление противоречат колонкам прихода/расхода")
    selected_side = "income" if direction == "inflow" else "expense"
    if amount and any(name in fields for name in ("income", "expense")):
        if _money(_value(fields, selected_side), selected_side) != amount:
            raise ExportError("Сумма не совпадает с колонкой прихода/расхода")
    owner_side = "payee_account" if direction == "inflow" else "payer_account"
    other_side = "payer_account" if direction == "inflow" else "payee_account"
    if _value(fields, "account") not in (None, "", account):
        raise ExportError("Операция относится к другому счёту владельца")
    if _value(fields, owner_side) not in (None, "", account):
        raise ExportError("Направление противоречит счёту плательщика/получателя")
    counterparty = _value(fields, other_side)
    counterparty = _account(counterparty, "Счёт контрагента") if counterparty else ""
    if counterparty == account:
        raise ExportError("Счёт контрагента совпадает со счётом владельца; направление неоднозначно")
    bank_id = _value(fields, "bank_id")
    if bank_id is not None and bank_id != "":
        bank_id = _identifier(bank_id, "Банковский идентификатор")
    inns = {}
    for name, key in (("payer_inn", "ПлательщикИНН"), ("payee_inn", "ПолучательИНН")):
        value = _value(fields, name)
        if value is not None and value != "":
            inns[key] = _identifier(value, key)
    return {"fields": fields, "direction": direction, "amount": amount, "posting": posting, "kind": kind,
            "date": document_date, "number": number, "counterparty": counterparty, "bank_id": bank_id,
            "inns": inns}


def _document_lines(doc: dict, account: str) -> list[str]:
    fields, direction = doc["fields"], doc["direction"]
    # У банковского ордера тоже бывают оба счёта. Вид документа из выписки всегда приоритетнее.
    kind = doc["kind"] or ("Платежное поручение" if doc["counterparty"] else "Банковский ордер")
    payer_account, payee_account = ((doc["counterparty"], account) if direction == "inflow"
                                   else (account, doc["counterparty"]))
    lines = [f"СекцияДокумент={kind}", f"Номер={doc['number']}", f"Дата={doc['date']:%d.%m.%Y}",
              f"Сумма={_amount(doc['amount'])}",
              f"{'ДатаПоступило' if direction == 'inflow' else 'ДатаСписано'}={doc['posting']:%d.%m.%Y}",
              f"ПлательщикСчет={payer_account}", f"Плательщик={_clean(_value(fields, 'payer'))}",
              f"ПолучательСчет={payee_account}", f"Получатель={_clean(_value(fields, 'payee'))}",
              f"НазначениеПлатежа={_clean(_value(fields, 'purpose'))}"]
    lines.extend(f"{key}={value}" for key, value in doc["inns"].items())
    if doc["bank_id"]:
        lines.append(f"УИД={doc['bank_id']}")
    lines.append("КонецДокумента")
    try:
        # Проверяем кодировку по строкам операции, чтобы показать её номер, а не общую ошибку файла.
        "\n".join(lines).encode("cp1251")
    except UnicodeEncodeError as exc:
        raise ExportError("Реквизиты операции содержат символы вне Windows-1251") from exc
    return lines


def export_1c(result: dict, *, created: datetime | None = None) -> tuple[bytes, dict]:
    """Возвращает файл и отчёт. При ошибке любой операции прерывает выгрузку с ExportError.

    Дату и номер документа нельзя подменять датой проводки и номером строки.
    Валюту нужно подтвердить по выписке: сам выбор формата не означает, что суммы в рублях.
    """
    for issue in result.get("issues", []):
        if issue.get("code") in CONTROL_ERRORS:
            raise ExportError(issue.get("message") or "Контрольные значения выписки противоречат операциям.")
    if any(issue.get("code") in INCOMPLETE_CODES for issue in result.get("issues", [])):
        raise ExportError("Источник прочитан не полностью или его структура не распознана.",
                          code="source_incomplete")
    if not result["transactions"]:
        raise ExportError("Нет операций для выгрузки.", code="no_operations")
    try:
        account = _account(result.get("account"), "Счёт владельца выписки")
    except ExportError as exc:
        raise ExportError(str(exc), code="owner_account_invalid") from exc
    metadata = result.get("metadata", {})
    # RUB в столбце или шаблоне не подтверждает валюту расчётного счёта.
    # Проверка одна для CSV, PDF и старых заданий 1С, в том числе после правок.
    if account[5:8] != "810":
        raise ExportError(f"В номере счёта код {account[5:8]}, а не признак рубля 810. "
                          "Рублёвая выгрузка в 1С невозможна; конвертация не выполняется.",
                          code="statement_currency_invalid")
    currency = _value(metadata, "currency")
    if "currency" in metadata:
        try:
            _currency(currency)
        except ExportError as exc:
            raise ExportError(str(exc), code="statement_currency_invalid") from exc
    if _value(metadata, "account") not in (None, "", account):
        raise ExportError("Счёт в реквизитах выписки не совпадает с выбранным счётом")
    documents, problems, blockers = [], [], {}
    for index, transaction in enumerate(result["transactions"], 1):
        fields = transaction["fields"]
        try:
            document = _document(fields, account, currency)
            document["lines"] = _document_lines(document, account)
            documents.append(document)
            continue
        except ExportError as exc:
            errors = _row_errors(fields, currency) or [("operation_invalid", None, str(exc))]
        # Одна операция может попасть в несколько групп ошибок в blockers.
        # Для подсчёта операций в problems сохраняем только первую ошибку каждой строки.
        problems.append({"operation": index, "message": errors[0][2]})
        for code, field, message in errors:
            group = blockers.setdefault((code, message), {
                "code": code, "message": message,
                "action": _FIELD_ACTIONS.get(field, "Сверьте реквизиты операции с исходной выпиской."),
                "count": 0, "examples": [],
            })
            group["count"] += 1
            if len(group["examples"]) < 5:
                source = (fields.get(field) or {}).get("source") or transaction.get("source") or {}
                example = {"operation": index, "transaction_id": str(index - 1)}
                if source.get("page") is not None:
                    example["page"] = source["page"]
                if field:
                    example["field"] = field
                    example["editable"] = field in fields or field in {"document_date", "document_number"}
                group["examples"].append(example)
    if problems:
        first = problems[0]
        raise ExportError(f"Выгрузка в 1С невозможна: нужно проверить операции ({len(problems)}). "
                          f"Операция {first['operation']}: {first['message']}",
                          problems=problems, blocked_operation_count=len(problems),
                          blockers=sorted(blockers.values(), key=lambda item: -item["count"]))

    start = (_date(_value(metadata, "period_start"), "Начало периода") if "period_start" in metadata
             else min(doc["posting"] for doc in documents))
    end = (_date(_value(metadata, "period_end"), "Конец периода") if "period_end" in metadata
           else max(doc["posting"] for doc in documents))
    if start > end or any(not start <= doc["posting"] <= end for doc in documents):
        raise ExportError("Период выписки не охватывает даты всех операций")
    income = sum(doc["amount"] for doc in documents if doc["direction"] == "inflow")
    expense = sum(doc["amount"] for doc in documents if doc["direction"] == "outflow")
    balances = {name: _money(_value(metadata, name), name, negative=True)
                for name in ("opening_balance", "closing_balance") if name in metadata}
    for name, calculated in (("total_income", income), ("total_expense", expense)):
        if name in metadata and _money(_value(metadata, name), name) != calculated:
            raise ExportError("Обороты выписки не совпадают с суммами операций; выгрузка неполной выписки запрещена")
    if len(balances) == 2 and balances["opening_balance"] + income - expense != balances["closing_balance"]:
        raise ExportError("Начальный и конечный остатки не согласованы с операциями")
    if "amount" in result.get("totals", {}):
        total = _money(_value(result["totals"], "amount"), "Итоговая сумма", negative=True)
        if total not in (income + expense, income - expense):
            raise ExportError("Итоговая сумма не совпадает с операциями")
    if "closing_balance" in balances and "opening_balance" not in balances:
        raise ExportError("Для передачи конечного остатка нужен исходный начальный остаток")

    created = created or datetime.now()
    period_start, period_end = start.strftime("%d.%m.%Y"), end.strftime("%d.%m.%Y")
    lines = ["1CClientBankExchange", "ВерсияФормата=1.03", "Кодировка=Windows",
             "Отправитель=bankstat", "Получатель=1С:Предприятие",
             f"ДатаСоздания={created:%d.%m.%Y}", f"ВремяСоздания={created:%H:%M:%S}",
             f"ДатаНачала={period_start}", f"ДатаКонца={period_end}", f"РасчСчет={account}"]
    # Если в исходнике нет начального остатка, пропускаем секцию остатков, а не подставляем ноль.
    if "opening_balance" in balances:
        lines += ["СекцияРасчСчет", f"ДатаНачала={period_start}", f"ДатаКонца={period_end}",
                  f"РасчСчет={account}", f"НачальныйОстаток={_amount(balances['opening_balance'])}",
                  f"ВсегоПоступило={_amount(income)}", f"ВсегоСписано={_amount(expense)}"]
        if "closing_balance" in balances:
            lines.append(f"КонечныйОстаток={_amount(balances['closing_balance'])}")
        lines.append("КонецРасчСчет")

    for doc in documents:
        lines.extend(doc["lines"])
    lines.append("КонецФайла")
    try:
        data = ("\r\n".join(lines) + "\r\n").encode("cp1251")
    except UnicodeEncodeError as exc:
        raise ExportError("Реквизиты содержат символы вне Windows-1251; выгрузка с заменой символов запрещена") from exc
    return data, {"exported": len(documents), "skipped": [], "lossy_characters": False}
