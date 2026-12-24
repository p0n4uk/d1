"""Independent review regressions: owner-relative movement, bank orders and total labels."""

from datetime import date
from decimal import Decimal

import pytest

from bankstat.domain import RawRow, RawStatement, SourceRef, to_dict
from bankstat.export_1c import export_1c
from bankstat.extract import extract_document
from bankstat.normalize import normalize


OWNER = "40702810000000000001"
OTHER = "40702810000000000002"


def one_c(*, owner=OWNER, payer=OWNER, payee=OTHER, debit="02.02.2026", credit="03.02.2026"):
    values = {"Номер": "0007", "Дата": "01.02.2026", "Сумма": "12.30",
              "ПлательщикСчет": payer, "ПолучательСчет": payee,
              "ДатаСписано": debit, "ДатаПоступило": credit}
    text = f"1CClientBankExchange\nВерсияФормата=1.03\nРасчСчет={owner}\nСекцияДокумент=Банковский ордер\n"
    text += "\n".join(f"{key}={value}" for key, value in values.items() if value is not None)
    return (text + "\nКонецДокумента\nКонецФайла\n").encode("cp1251")


@pytest.mark.parametrize("owner,direction,posting,column", [
    (OWNER, "outflow", date(2026, 2, 2), "ДатаСписано"),
    (OTHER, "inflow", date(2026, 2, 3), "ДатаПоступило"),
])
def test_both_movement_dates_are_selected_relative_to_owner(owner, direction, posting, column):
    result = normalize(extract_document(one_c(owner=owner), "one_c"))
    assert result.status == "ok"
    fields = result.transactions[0].fields
    assert fields["direction"].normalized == direction
    assert fields["posting_date"].normalized == posting
    assert fields["posting_date"].raw == posting.strftime("%d.%m.%Y")
    assert fields["posting_date"].source.column == column
    assert fields["document_date"].normalized == date(2026, 2, 1)
    exported, _ = export_1c(to_dict(result))
    again = normalize(extract_document(exported, "one_c"))
    assert again.status == "ok"
    assert again.transactions[0].fields["posting_date"].normalized == posting
    assert again.transactions[0].fields["direction"].normalized == direction


@pytest.mark.parametrize("direction", ["inflow", "outflow"])
@pytest.mark.parametrize("counterparty", [None, "", "   "])
def test_bank_order_without_counterparty_round_trips(direction, counterparty):
    owner_key = "payee" if direction == "inflow" else "payer"
    other_key = "payer" if direction == "inflow" else "payee"
    data = one_c(**{owner_key: OWNER, other_key: counterparty,
                    "debit": "02.02.2026" if direction == "outflow" else None,
                    "credit": "03.02.2026" if direction == "inflow" else None})
    result = normalize(extract_document(data, "one_c"))
    assert result.status == "ok"
    assert result.transactions[0].fields["direction"].normalized == direction
    exported, report = export_1c(to_dict(result))
    assert b"12.30" in exported and report["exported"] == 1
    assert "СекцияДокумент=Банковский ордер" in exported.decode("cp1251")
    again = normalize(extract_document(exported, "one_c"))
    assert again.status == "ok"
    assert again.transactions[0].fields["direction"].normalized == direction
    assert again.transactions[0].fields["posting_date"].normalized == result.transactions[0].fields["posting_date"].normalized
    assert export_1c(to_dict(again))[1]["exported"] == 1


@pytest.mark.parametrize("payer,payee,debit,credit,code", [
    (OWNER, None, None, "03.02.2026", "direction_conflict"),
    (None, OWNER, "02.02.2026", None, "direction_conflict"),
    (OWNER, None, "02.02.2026", "03.02.2026", "direction_conflict"),
    (None, OWNER, "02.02.2026", "03.02.2026", "direction_conflict"),
    (OWNER, None, None, None, "direction_unresolved"),
    (None, OWNER, None, None, "direction_unresolved"),
    (OWNER, OTHER, None, None, "direction_unresolved"),
    (OWNER, OTHER, "31.02.2026", "03.02.2026", "invalid_date"),
    (OTHER, OWNER, "02.02.2026", "31.02.2026", "invalid_date"),
    (OWNER, OWNER, "02.02.2026", "03.02.2026", "direction_conflict"),
    (None, None, "02.02.2026", None, "direction_unresolved"),
])
def test_movement_is_not_guessed_when_accounts_or_dates_conflict(payer, payee, debit, credit, code):
    result = normalize(extract_document(one_c(payer=payer, payee=payee, debit=debit, credit=credit), "one_c"))
    assert result.status == "partial" and len(result.transactions) == 1
    assert code in {issue.code for issue in result.issues}
    fields = result.transactions[0].fields
    assert "direction" not in fields or fields["direction"].normalized is None
    assert "posting_date" not in fields or fields["posting_date"].normalized is None


@pytest.mark.parametrize("column", ["purpose", "payee"])
@pytest.mark.parametrize("name", ["TotalEnergies", "ИтогоСервис", "Total Inc.", "Итого Сервис"])
def test_csv_company_name_in_first_column_is_an_operation(column, name):
    data = (f"{column};date;amount;direction\n{name};2026-02-02;12.30;inflow\n"
            "Other;2026-02-03;12.30;inflow\n").encode()
    raw = extract_document(data, "csv")
    assert raw.complete and len(raw.rows) == 2 and not raw.total_rows
    result = normalize(raw)
    assert result.status == "ok" and len(result.transactions) == 2
    assert result.transactions[0].fields[column].normalized == name


@pytest.mark.parametrize("label", ["итого", "total", "total:", " ИТОГО : ", " TOTAL "])
def test_csv_actual_total_label_still_produces_control_total(label):
    data = ("purpose;date;amount;direction\nOther;2026-02-02;12.30;inflow\n"
            f"{label};;12.30;\n").encode()
    raw = extract_document(data, "csv")
    result = normalize(raw)
    assert raw.complete and len(raw.rows) == len(raw.total_rows) == 1
    assert result.status == "ok" and len(result.transactions) == 1
    assert result.totals["amount"].normalized == Decimal("12.30")


@pytest.mark.parametrize("format", ["csv", "pdf"])
@pytest.mark.parametrize("name", ["TotalEnergies", "ИтогоСервис", "Total", "Итого"])
def test_normalizer_and_running_balance_keep_companies_and_skip_actual_total(format, name):
    headers = ["payee", "date", "amount", "balance", "account"]
    rows = [RawRow(dict(zip(headers, cells)), SourceRef(format, record=i)) for i, cells in enumerate([
        [name, "2026-02-02", "12.30", "12.30", OWNER],
        ["Other", "2026-02-03", "12.30", "24.60", OWNER],
        ["Total:", "", "24.60", "", ""],
    ], 1)]
    raw = RawStatement(format, headers=headers, rows=rows, metadata={
        "opening_balance": "0.00", "closing_balance": "24.60", "currency": "RUB",
        "period_start": "2026-02-02", "period_end": "2026-02-03"})
    result = normalize(raw, {"balance_order": "asc", "unsigned_direction": "unknown"})
    assert result.status == "ok" and len(result.transactions) == 2
    assert [tx.fields["direction"].normalized for tx in result.transactions] == ["inflow", "inflow"]
    assert all("running_balance" in tx.fields["direction"].transformations for tx in result.transactions)


@pytest.mark.parametrize("name", ["Total", "Итого"])
@pytest.mark.parametrize("column", ["Payee", "Purpose"])
@pytest.mark.parametrize("mapped", [False, True])
@pytest.mark.parametrize("posting", ["2026-01-01", "not-a-date"])
@pytest.mark.parametrize("footer_date", ["", "Total"])
def test_total_named_party_with_posting_data_is_preserved(name, column, mapped, posting, footer_date):
    date_column = "Booked" if mapped else "Date"
    config = {"column_map": {"posting_date": date_column}} if mapped else {}
    data = (f"{column};{date_column};Amount;Currency\n{name};{posting};-12.30;RUB\n"
            f"Other;2026-01-02;-12.30;RUB\nTotal:;{footer_date};24.60;RUB\n").encode()
    raw = extract_document(data, "csv", config)
    assert raw.complete and len(raw.rows) == 2 and len(raw.total_rows) == 1
    result = normalize(raw, config)
    assert len(result.transactions) == 2
    assert result.transactions[0].fields[column.casefold()].normalized == name
    if posting == "not-a-date":
        assert result.status == "partial"
        assert "invalid_date" in {issue.code for issue in result.issues}
        assert result.transactions[0].fields["posting_date"].raw == posting
    else:
        assert result.status == "ok"
    assert result.totals["amount"].normalized == Decimal("24.60")
