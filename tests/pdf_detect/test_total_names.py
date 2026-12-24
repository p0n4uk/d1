"""Real text PDF paths must not interpret a company name as a summary row."""

import pytest

from bankstat.extract import extract_document
from bankstat.normalize import normalize
from samples.generate import make_pdf


@pytest.mark.parametrize("name_column", [0, 1])
@pytest.mark.parametrize("strategy", ["lines", "text"])
def test_pdf_company_names_in_either_leading_column_are_retained(name_column, strategy):
    headers = ["Payee", "Date", "Amount", "Account"] if name_column == 0 else ["Date", "Payee", "Amount", "Account"]
    rows = [headers]
    for name, day in (("TotalEnergies", "2026-02-02"), ("Other", "2026-02-03")):
        row = [name, day, "12.30", "001"] if name_column == 0 else [day, name, "12.30", "001"]
        rows.append(row)
    rows.append(["Total:", "", "24.60", ""])
    raw = extract_document(make_pdf(rows), "pdf", {"table_strategy": strategy})
    assert raw.complete and len(raw.rows) == 2 and len(raw.total_rows) == 1
    result = normalize(raw)
    assert result.status == "ok" and len(result.transactions) == 2
    assert result.transactions[0].fields["payee"].normalized == "TotalEnergies"


@pytest.mark.parametrize("strategy", ["lines", "text", "manual"])
@pytest.mark.parametrize("mapped", [False, True])
@pytest.mark.parametrize("posting", ["2026-01-01", "not-a-date"])
def test_pdf_total_named_party_with_posting_data_is_not_a_footer(strategy, mapped, posting):
    date_column = "Booked" if mapped else "Date"
    rows = [["Payee", date_column, "Amount", "Account"],
            ["Total", posting, "12.30", "001"],
            ["Other", "2026-01-02", "12.30", "001"],
            ["Total:", "", "24.60", ""]]
    config = {"table_strategy": strategy}
    if mapped:
        config["column_map"] = {"posting_date": date_column}
    if strategy == "manual":
        config.update(table_bbox=[45, 20, 555, 140], column_splits=[160, 270, 370],
                      start_column=date_column, row_start_columns=[date_column])
    raw = extract_document(make_pdf(rows), "pdf", config)
    assert raw.complete and len(raw.rows) == 2 and len(raw.total_rows) == 1
    result = normalize(raw, config)
    assert len(result.transactions) == 2
    assert result.transactions[0].fields["payee"].normalized == "Total"
    assert result.status == ("partial" if posting == "not-a-date" else "ok")
    if posting == "not-a-date":
        assert "invalid_date" in {issue.code for issue in result.issues}
