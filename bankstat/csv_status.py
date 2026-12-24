"""Status-aware CSV rules, applied after extraction so all rows remain inspectable."""

import re

from .domain import Issue, RawStatement, SourceRef


# A generic «Статус» column does not imply T-Bank semantics.
_CARD_HEADERS = {"Дата операции", "Дата платежа", "Статус", "Сумма операции",
                 "Валюта операции", "Сумма платежа", "Валюта платежа", "Описание"}


_VTB_HEADERS = {"Номер карты/счета/договора", "Дата операции", "Дата обработки", "Сумма операции",
                "Валюта операции", "Сумма пересчитанная в валюту счета", "Валюта счета", "Основание", "Статус"}
_ALFA_HEADERS = {"Номер счета", "Референс проводки", "Валюта", "Дата операции", "Описание операции",
                 "Приход", "Расход"}
_LEDGER_HEADERS = {"Дата проводки", "Счет Дебет", "Счет Кредит", "Сумма по дебету",
                   "Сумма по кредиту", "№ документа", "Контрагент", "Назначение платежа"}


def _vtb_rules(raw) -> None:
    """Отложенные покупки не проведены. Суммы в валюте операции не подменяют валюту счёта."""
    booked = []
    for row in raw.rows:
        status = row.values["Статус"].strip()
        if status.casefold() == "исполнено":
            booked.append(row)
            continue
        amount = row.values["Сумма пересчитанная в валюту счета"].strip()
        currency = row.values["Валюта счета"].strip()
        raw.issues.append(Issue(
            "card_payment_unconfirmed", "warning", "row",
            f"Статус «{status or 'не указан'}»: операция {amount} {currency} не подтверждена "
            "как исполненная и не включена в обороты. Сверьте статус в банке.",
            row.field_sources.get("Статус", row.source)))
    raw.rows = booked
    labels = ["Валюта", "Баланс на конец периода", "Поступления", "Списания", "Заблокировано"]
    # Сводка карты и список покупок могут описывать разные объёмы данных.
    # Не считаем её доказательством баланса на конкретном банковском счёте.
    summaries = []
    preamble = getattr(raw, "preamble", [])
    for (_, _, names), record in zip(preamble, preamble[1:]):
        if [name.strip() for name in names] == labels and len(record[2]) == len(labels):
            summaries.append(record)
    if len(summaries) == 1:
        record, line, cells = summaries[0]
        if cells[0].strip() and all(row.values["Валюта счета"].strip() == cells[0].strip() for row in booked):
            raw.printed_turnovers = "card"
            for index, key in ((2, "total_income"), (3, "total_expense")):
                if key not in raw.metadata:
                    raw.metadata[key] = cells[index]
                    raw.metadata_sources[key] = SourceRef("csv", record=record, line=line, column=labels[index])


def _ledger_rules(raw) -> None:
    """Если шапка противоречит проводкам, не выбираем счёт по большинству строк."""
    preamble = getattr(raw, "preamble", [])
    if not preamble:
        return
    record, line, cells = preamble[0]
    match = re.match(r"Выписка по сч[её]ту\s+([0-9]{20})(?=[,\s]|$)", cells[0].strip(), re.I)
    if not match:
        return
    account = match[1]
    raw.metadata["account"] = account
    raw.metadata_sources["account"] = SourceRef("csv", record=record, line=line, column="Счёт в шапке")
    for row in raw.rows:
        payer, payee = (row.values[key].strip() for key in ("Счет Дебет", "Счет Кредит"))
        debit, credit = (row.values[key].strip() for key in ("Сумма по дебету", "Сумма по кредиту"))
        debit_only = bool(debit and not credit)
        credit_only = bool(credit and not debit)
        if ((account == payer) == (account == payee)
                or (debit_only and account != payer) or (credit_only and account != payee)):
            raw.issues.append(Issue("account_unresolved", "error", "row",
                                    "Счёт из шапки выписки не совпадает со стороной проводки. "
                                    "Сверьте счета дебета и кредита с исходным документом.", row.source))


def filter_card_status(raw: RawStatement) -> None:
    """Only booked card operations belong in totals, search and exports."""
    if _VTB_HEADERS.issubset(raw.headers) and "выписка по счету/карте" in raw.marker_text.casefold():
        _vtb_rules(raw)
        return
    if _ALFA_HEADERS.issubset(raw.headers):
        kept = []
        for row in raw.rows:
            # «0;0» в комиссионной строке не означает приход. Пустую или испорченную
            # сумму не скрываем: она должна дойти до обычной проверки полей.
            if all(re.fullmatch(r"[+-]?0+(?:[.,]0+)?", row.values[key].strip()) for key in ("Приход", "Расход")):
                raw.issues.append(Issue("zero_turnover_row", "info", "row",
                                        "Приход и расход равны нулю: строка не включена в операции.", row.source))
            else:
                kept.append(row)
        raw.rows = kept
        return
    if _LEDGER_HEADERS.issubset(raw.headers):
        _ledger_rules(raw)
        return
    if not _CARD_HEADERS.issubset(raw.headers):
        return
    booked = []
    for row in raw.rows:
        status = row.values["Статус"].strip().upper()
        if status == "OK":
            booked.append(row)
            continue
        failed = status == "FAILED"
        raw.issues.append(Issue(
            "card_payment_failed" if failed else "card_payment_unconfirmed",
            "info" if failed else "warning", "row",
            "Отклонённая операция (FAILED) исключена из выписки." if failed else
            "Статус операции не подтверждён (нет OK). Строка не включена в обороты; проверьте источник.",
            row.field_sources.get("Статус", row.source),
        ))
    raw.rows = booked
