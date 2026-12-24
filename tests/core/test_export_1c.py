"""Financial export must preserve every operation, exact money and source identifiers."""

from copy import deepcopy
from decimal import localcontext

import pytest

from bankstat.export_1c import ExportError, export_1c
from bankstat.extract import extract_document
from bankstat.normalize import normalize


OWNER = "40702810000000000001"
OTHER = "40702810000000000002"


def field(value):
    return {"raw": value, "normalized": value}


def statement():
    fields = {name: field(value) for name, value in {
        "posting_date": "2026-02-02", "document_date": "2026-02-01", "document_number": "0007",
        "amount": "12.30", "direction": "inflow", "payer_account": OTHER, "payee_account": OWNER,
        "purpose": "Договор А=Б", "bank_id": "000009",
    }.items()}
    return {"account": OWNER, "transactions": [{"fields": fields}],
            "metadata": {"currency": field("RUB")}, "totals": {}}


def test_round_trip_preserves_dates_identifiers_and_duplicate_operations():
    result = statement()
    result["transactions"].append(deepcopy(result["transactions"][0]))
    original = deepcopy(result)
    data, report = export_1c(result)
    assert report == {"exported": 2, "skipped": [], "lossy_characters": False}
    assert result == original
    again = normalize(extract_document(data, "one_c"))
    assert len(again.transactions) == 2
    for tx in again.transactions:
        assert tx.fields["document_number"].normalized == "0007"
        assert tx.fields["bank_id"].normalized == "000009"
        assert tx.fields["purpose"].normalized == "Договор А=Б"
        assert str(tx.fields["document_date"].normalized) == "2026-02-01"
        assert str(tx.fields["posting_date"].normalized) == "2026-02-02"
        assert str(tx.fields["amount"].normalized) == "12.30"
    assert "СекцияРасчСчет" not in data.decode("cp1251")  # no invented opening balance


@pytest.mark.parametrize("name,value", [
    ("amount", "NaN"), ("amount", "sNaN"), ("amount", "Infinity"), ("amount", "-Infinity"),
    ("amount", "-1"), ("amount", "0.001"), ("amount", "12.305"), ("amount", None),
    ("amount", "1E+999999999"), ("posting_date", "bad"), ("posting_date", None),
    ("document_date", "2026-02-30"), ("document_date", None),
    ("direction", None), ("direction", "unknown"), ("document_number", None),
    ("document_number", ""), ("document_number", "7\nКонецДокумента"),
    ("bank_id", "9\r\nСумма=999"), ("currency", "USD"), ("currency", None),
    ("payee_account", OTHER), ("payer_account", OWNER), ("account", OTHER),
])
def test_invalid_operation_aborts_whole_file_and_identifies_row(name, value):
    result = statement()
    bad = deepcopy(result["transactions"][0])
    bad["fields"][name] = field(value)
    result["transactions"].append(bad)
    with pytest.raises(ExportError) as caught:
        export_1c(result)
    assert [problem["operation"] for problem in caught.value.problems] == [2]


@pytest.mark.parametrize("amount", ["0", "-0.00", "12.3000", "1E+3", "0.010000"])
def test_cent_exact_values_are_not_rejected_for_redundant_zeroes(amount):
    result = statement()
    result["transactions"][0]["fields"]["amount"] = field(amount)
    assert export_1c(result)[1]["exported"] == 1


def test_turnovers_are_exact_even_with_small_decimal_context():
    result = statement()
    result["transactions"][0]["fields"]["amount"] = field("123456789012345678901234567890.01")
    second = deepcopy(result["transactions"][0])
    second["fields"]["amount"] = field("0.02")
    result["transactions"].append(second)
    result["metadata"].update({name: field(value) for name, value in {
        "opening_balance": "-1.00", "closing_balance": "123456789012345678901234567889.03",
        "total_income": "123456789012345678901234567890.03", "total_expense": "0.00",
    }.items()})
    with localcontext() as context:
        context.prec = 4
        data, _ = export_1c(result)
    assert "ВсегоПоступило=123456789012345678901234567890.03" in data.decode("cp1251")


@pytest.mark.parametrize("name,value", [
    ("currency", "USD"), ("currency", ""), ("currency", None),
    ("opening_balance", "NaN"), ("closing_balance", "Infinity"),
    ("opening_balance", "0.001"), ("closing_balance", "12.305"),
    ("total_income", "12.31"), ("total_expense", "1.00"),
    ("period_start", "bad"), ("period_start", "2026-02-03"), ("period_end", "2026-02-01"),
    ("account", OTHER),
])
def test_invalid_metadata_cannot_be_hidden_by_export(name, value):
    result = statement()
    result["metadata"][name] = field(value)
    with pytest.raises(ExportError):
        export_1c(result)


def test_unknown_currency_is_not_assumed_to_be_rubles():
    result = statement()
    result["metadata"].clear()
    with pytest.raises(ExportError, match="RUB"):
        export_1c(result)
    result["transactions"][0]["fields"]["currency"] = field("643")
    assert export_1c(result)[1]["exported"] == 1


@pytest.mark.parametrize("target", ["balances", "total"])
def test_inconsistent_controls_are_rejected(target):
    result = statement()
    if target == "balances":
        result["metadata"].update(opening_balance=field("0.00"), closing_balance=field("12.31"))
    else:
        result["totals"]["amount"] = field("12.31")
    with pytest.raises(ExportError):
        export_1c(result)


def test_missing_document_number_is_not_replaced_with_bank_id_or_row_index():
    result = statement()
    del result["transactions"][0]["fields"]["document_number"]
    with pytest.raises(ExportError, match="Номер документа"):
        export_1c(result)


@pytest.mark.parametrize("name", ["document_number", "bank_id", "purpose"])
def test_unencodable_characters_are_not_replaced_with_question_marks(name):
    result = statement()
    result["transactions"][0]["fields"][name] = field("源")
    with pytest.raises(ExportError, match="Windows-1251"):
        export_1c(result)


@pytest.mark.parametrize("name,value", [("income", "12.31"), ("expense", "12.30"), ("income", None)])
def test_conflicting_income_expense_columns_are_not_ignored(name, value):
    result = statement()
    result["transactions"][0]["fields"][name] = field(value)
    with pytest.raises(ExportError):
        export_1c(result)


def test_document_number_zero_is_a_source_number():
    result = statement()
    result["transactions"][0]["fields"]["document_number"] = field("0")
    data, _ = export_1c(result)
    assert "Номер=0\r\n" in data.decode("cp1251")


@pytest.mark.parametrize("code", ["incomplete_source", "column_count_mismatch", "missing_file_end",
                                  "row_limit_exceeded", "pdf_timeout", "corrupted_text", "account_unresolved"])
def test_incomplete_results_including_legacy_jobs_cannot_be_exported(code):
    result = statement()
    result["issues"] = [{"code": code}]
    with pytest.raises(ExportError, match="Источник"):
        export_1c(result)
