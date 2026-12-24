"""Сверка на вымышленных данных без подключения к пользовательской базе."""
from copy import deepcopy
from decimal import Decimal, localcontext
import json

import pytest
from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.demo import OWNER, fictional_1c, manual_pdf
from bankstat.domain import to_dict
from bankstat.extract import extract_document
from bankstat.normalize import normalize
from bankstat.reconciliation import build_reconciliation


@pytest.fixture
def result():
    return to_dict(normalize(extract_document(fictional_1c(), "one_c")))


def test_control_amounts_sources_and_no_writes(result):
    before = deepcopy(result)
    export = {"ready": True, "requires_confirmation": False, "warnings": [], "blockers": []}
    report = build_reconciliation(result, export)
    assert report["status"] == "ok" and report["alerts"] == []
    assert report["currency"] == "RUB" and report["operation_count"] == 3
    assert report["opening_balance"] == "10000.00" and report["opening_source"]["line"] == 17
    assert [v["key"] for v in report["checks"]] == ["income", "expense", "closing_balance"]
    assert [v["actual"] for v in report["checks"]] == ["15000.00", "3150.00", "21850.00"]
    assert [v["source"]["line"] for v in report["checks"]] == [18, 19, 20]
    assert all(v["actual"] == v["expected"] and Decimal(v["diff"]) == 0 for v in report["checks"])
    assert result == before and report["export"] == export
    json.dumps(report, allow_nan=False)


def test_effective_rows_not_stale_success_and_no_rounding(result):
    result["transactions"][2]["fields"]["amount"]["normalized"] = "150.019"
    result["transactions"][2]["fields"]["amount"]["transformations"].append("manual_correction")
    with localcontext() as ctx:
        ctx.prec = 3
        report = build_reconciliation(result, {})
    assert report["status"] == "mismatch"
    income, expense, balance = report["checks"]
    assert income["status"] == "ok"
    assert expense["diff"] == "0.019" and balance["diff"] == "-0.019"
    assert balance["actual"] == "21849.981"


def test_no_implicit_zero_and_no_fake_statement_total(result):
    meta = result["metadata"]
    del meta["total_income"], meta["opening_balance"]
    report = build_reconciliation(result, {})
    assert report["status"] == "partial"
    income, expense, balance = report["checks"]
    assert income["expected"] is income["diff"] is None and income["actual"] == "15000.00"
    assert expense["status"] == "ok"
    assert report["opening_balance"] is balance["actual"] is balance["diff"] is None
    assert balance["status"] == "unavailable" and "начальный" in balance["reason"]


def test_printed_turnovers_do_not_confirm_balance_when_account_unknown(result):
    result.update(account=None, format="pdf")
    del result["metadata"]["account"]
    report = build_reconciliation(result, {})
    assert report["status"] == "partial"
    assert [v["status"] for v in report["checks"]] == ["ok", "ok", "unavailable"]
    assert report["checks"][2]["actual"] is None


@pytest.mark.parametrize(("field", "value"), [
    ("amount", None), ("amount", "-10"), ("amount", "NaN"), ("amount", "sNaN"),
    ("amount", "1E+999999999"), ("amount", "1E-999999999"), ("amount", "не число"),
    ("direction", None), ("account", "00000000000000000000"), ("currency", "USD"),
    ("payer_account", OWNER), ("currency", None), ("posting_date", "2026-03-30"),
])
def test_one_unreliable_row_invalidates_combined_total(result, field, value):
    result["transactions"][0]["fields"][field] = {"normalized": value}
    report = build_reconciliation(result, {})
    assert report["status"] == "unavailable"
    assert all(v["actual"] is v["diff"] is None and v["reason"] for v in report["checks"])
    if field == "currency":
        assert report["currency"] is None


@pytest.mark.parametrize("code", [
    "incomplete_source", "multiple_accounts", "mixed_accounts", "account_unresolved",
    "account_currency_conflict", "section_turnover_mismatch", "account_sections_overlap",
])
def test_incomplete_or_contradictory_input_is_not_green(result, code):
    result["issues"].append({"code": code, "severity": "error", "message": "Сверьте источник"})
    assert build_reconciliation(result, {})["status"] == "unavailable"


def test_currency_aliases_and_negative_balance(result):
    result["transactions"][0]["fields"]["currency"]["normalized"] = "RUR"
    result["transactions"][1]["fields"]["currency"]["normalized"] = "643"
    result["metadata"]["opening_balance"]["normalized"] = "-20000.00"
    result["metadata"]["closing_balance"]["normalized"] = "-8150.00"
    report = build_reconciliation(result, {})
    assert report["status"] == "ok" and report["checks"][2]["actual"] == "-8150.00"


def test_excluded_rows_never_link_to_an_unrelated_operation(result):
    result["transactions"][0]["source"] = {"kind": "csv", "record": 10, "line": 12}
    result["issues"] = [
        {"code": "card_payment_unconfirmed", "message": "Не проведено", "severity": "warning",
         "source": {"kind": "csv", "record": 9, "line": 11}},
        {"code": "possible_duplicate", "message": "Проверьте дубль", "severity": "warning",
         "source": {"kind": "csv", "record": 10, "line": 12, "column": "Сумма"}},
    ]
    notices = build_reconciliation(result, {})["alerts"]
    assert notices[0]["examples"] == [] and notices[0]["source"]["line"] == 11
    assert notices[1]["examples"] == [{"transaction_id": "0", "operation": 1}]
    assert all(v["kind"] == "warning" and v["action"] for v in notices)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "test.sqlite3", tmp_path / "sources")) as api:
        yield api


def _upload(client, name, data, config=None):
    response = client.post("/api/documents", files={"file": (name, data)},
                           data={"config": json.dumps(config or {})})
    assert response.status_code == 201, response.text
    return "/api/jobs/" + response.json()["job_id"]


def _get(client, job):
    response = client.get(job + "/reconciliation")
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["export"] == client.get(job + "/export/1c-check").json()
    return report


def test_api_fails_closed_for_missing_or_tampered_source(client, tmp_path):
    assert client.get("/api/jobs/absent/reconciliation").status_code == 404
    job = _upload(client, "test.txt", fictional_1c())
    assert _get(client, job)["export"]["ready"]
    next((tmp_path / "sources").iterdir()).write_bytes(b"synthetic-changed")
    snapshot = _get(client, job)
    assert not snapshot["export"]["ready"]
    assert snapshot["status"] == "unavailable" and not snapshot["opening_source"]
    assert all(not row["source"] and row["diff"] is None for row in snapshot["checks"])
    assert snapshot["alerts"][0]["kind"] == "blocker" and snapshot["alerts"][0]["action"]
    assert client.get(job + "/export?format=1c").status_code != 200


def test_api_separates_totals_review_and_export_after_correction(client):
    data = fictional_1c().replace("\r\nДата=03.04.2026\r\n".encode("cp1251"), b"\r\n")
    job = _upload(client, "no-document-date.txt", data)
    report = _get(client, job)
    assert report["status"] == "ok" and not report["export"]["ready"]
    blocker = report["alerts"][0]
    assert blocker["code"] == "document_date_missing" and blocker["kind"] == "blocker"
    assert "нет в PDF" not in blocker["action"] and "1С:КлиентБанк" in blocker["action"]
    assert blocker["examples"][0]["operation"] == 3 and blocker["examples"][0]["transaction_id"] == "2"
    assert client.get(job + "/export?format=1c").status_code == 409
    correction = {"transaction_index": 2, "field": "document_date", "value": "2026-04-03",
                  "reason": "Проверка синтетического примера", "author": "Тест"}
    assert client.post(job + "/corrections", json=correction).status_code == 201
    report = _get(client, job)
    assert report["export"]["ready"] and report["export"]["requires_confirmation"]
    assert client.get(job + "/export?format=1c").status_code == 409
    assert client.post(job + "/accept").status_code == 200
    assert not _get(client, job)["export"]["requires_confirmation"]
    assert client.get(job + "/export?format=1c").status_code == 200


def test_api_two_page_pdf_keeps_operation_numbers_and_page(client):
    config = {"table_strategy": "manual", "table_bbox": [42, 94, 560, 161],
              "first_page_bbox": [42, 264, 560, 360], "column_splits": [155, 305],
              "column_map": {"posting_date": "Date", "amount": "Amount", "purpose": "Purpose"},
              "account": OWNER, "statement_currency": "RUB", "unsigned_direction": "inflow"}
    report = _get(client, _upload(client, "two-pages.pdf", manual_pdf(), config))
    assert report["status"] == "unavailable" and report["operation_count"] == 3
    assert report["export"]["blocked_operation_count"] == 3
    assert [a["code"] for a in report["alerts"]] == ["document_date_missing", "document_number_missing"]
    for alert in report["alerts"]:
        assert [e["page"] for e in alert["examples"]] == [1, 1, 2]
        assert [e["operation"] for e in alert["examples"]] == [1, 2, 3]
        assert alert["count"] == 3 and alert["action"]


def test_api_bad_csv_does_not_count_an_invalid_amount_as_zero(client):
    payload = f"Дата;Сумма;Счет;Валюта\n99.99.2026;НЕ_СУММА;{OWNER};RUB\n".encode()
    report = _get(client, _upload(client, "broken.csv", payload))
    assert report["status"] == "unavailable" and report["export"]["blocked_operation_count"] == 1
    assert all(row["actual"] is None for row in report["checks"])
    assert any(a["kind"] == "blocker" and a["code"] == "amount_invalid" for a in report["alerts"])
    assert not any(a["kind"] == "warning" for a in report["alerts"])
    assert not any("posting_date" in a["message"] or "amount" in a["message"] for a in report["alerts"])


def test_correction_cannot_cancel_other_rows_conflicts(result):
    fields = result["transactions"][0]["fields"]
    fields["amount"]["transformations"].append("manual_correction")
    result["issues"].append({"code": "amount_side_mismatch", "message": "Суммы не совпадают",
                             "severity": "error", "source": result["transactions"][1]["source"]})
    assert build_reconciliation(result, {})["status"] == "unavailable"


def test_api_wrong_control_sum_links_to_its_own_line(client):
    data = fictional_1c().replace(b"=15000.00", b"=15999.99", 1)
    report = _get(client, _upload(client, "wrong-turnover.txt", data))
    income, expense, balance = report["checks"]
    assert income["status"] == "mismatch" and income["diff"] == "-999.99"
    assert income["source"]["line"] == 18
    assert expense["status"] == balance["status"] == "ok"
    assert report["status"] == "mismatch" and report["export"]["ready"] is False


def test_section_total_is_not_a_link_to_the_first_day():
    data = fictional_1c().decode("cp1251")
    split = (
        f"СекцияРасчСчет\r\nРасчСчет={OWNER}\r\nДатаНачала=01.04.2026\r\nДатаКонца=02.04.2026\r\n"
        "НачальныйОстаток=10000.00\r\nВсегоПоступило=15000.00\r\nВсегоСписано=3000.00\r\n"
        "КонечныйОстаток=22000.00\r\nКонецРасчСчет\r\n"
        f"СекцияРасчСчет\r\nРасчСчет={OWNER}\r\nДатаНачала=03.04.2026\r\nДатаКонца=03.04.2026\r\n"
        "НачальныйОстаток=22000.00\r\nВсегоПоступило=0.00\r\nВсегоСписано=150.00\r\n"
        "КонечныйОстаток=21850.00\r\nКонецРасчСчет\r\n"
    )
    text = data[:data.index("СекцияРасчСчет")] + split + data[data.index("СекцияДокумент"):]
    result = to_dict(normalize(extract_document(text.encode("cp1251"), "one_c")))
    report = build_reconciliation(result, {})
    income, expense, balance = report["checks"]
    assert report["status"] == "ok" and expense["expected"] == "3150.00"
    assert income["source"] is expense["source"] is None
    assert text.splitlines()[report["opening_source"]["line"] - 1] == "НачальныйОстаток=10000.00"
    assert text.splitlines()[balance["source"]["line"] - 1] == "КонечныйОстаток=21850.00"


def test_repaired_amount_rechecks_originally_unavailable_control_totals():
    data = fictional_1c().replace(b"=150.00\r\n", b"=NOT_MONEY\r\n")
    result = to_dict(normalize(extract_document(data, "one_c")))
    assert build_reconciliation(result, {})["status"] == "unavailable"
    amount = result["transactions"][2]["fields"]["amount"]
    amount.update(normalized="150.00", transformations=["manual_correction"])
    report = build_reconciliation(result, {})
    assert report["status"] == "ok"
    assert not any(item["code"] == "invalid_amount" for item in report["alerts"])
