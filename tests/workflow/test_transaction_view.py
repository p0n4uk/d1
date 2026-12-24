from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.transaction_view import transactions_page


def operation(**values):
    return {"fields": {key: {"normalized": value} for key, value in values.items()}}


def test_statement_filters_keep_original_indices_and_totals_across_pages():
    statement = {"schema_version": "1", "metadata": {"currency": {"normalized": "RUB"}},
                 "transactions": [
                     operation(posting_date="2026-01-01", amount="100.01", direction="inflow", purpose="Зачёт"),
                     operation(posting_date="2026-01-02", amount="20.01", direction="outflow", payee="Зачет", currency="RUB"),
                     operation(posting_date="2026-01-02", amount="3.01", direction="inflow", purpose="Зачет", currency="USD"),
                     operation(posting_date="2026-01-02", amount="123.40", purpose="Зачет"),
                     operation(posting_date="2026-01-02", amount=None, direction="outflow", purpose="Зачет"),
                 ]}
    page = transactions_page(statement, limit=1, offset=1, q="ЗАЧЁТ", currency="rub", date_to="2026-01-02")
    assert page["indices"] == [1]
    assert page["total"] == 4
    assert page["currencies"] == ["RUB", "USD"]
    assert page["stats"] == {
        "count": 4, "unknown_direction_count": 1, "invalid_amount_count": 1,
        "by_currency": [{"currency": "RUB", "count": 4, "inflow": "100.01", "outflow": "20.01", "net": "80.00"}],
    }
    assert transactions_page(statement, limit=10, offset=0, direction="outflow", date_from="2026-01-02",
                             amount_min="20,01", amount_max="20.01")["indices"] == [1]
    grouped = transactions_page(statement, limit=1, offset=0)["stats"]["by_currency"]
    assert [x["currency"] for x in grouped] == ["RUB", "USD"]
    assert Decimal(grouped[1]["net"]) == Decimal("3.01")
    assert transactions_page(statement, limit=10, offset=0, direction="unknown")["indices"] == [3]


@pytest.mark.parametrize("opts", [{"date_from": "2026-02-31"}, {"date_from": "2026-02-01", "date_to": "2026-01-01"},
                                 {"amount_min": "NaN"}, {"amount_max": "1", "amount_min": "2"}, {"direction": "bad"}])
def test_bad_filters_rejected(opts):
    with pytest.raises(ValueError):
        transactions_page({"schema_version": "1", "transactions": []}, limit=10, offset=0, **opts)


def test_api_keeps_original_index_after_search_and_sees_correction(tmp_path):
    with TestClient(create_app(tmp_path / "data.sqlite3", tmp_path / "sources")) as client:
        upload = client.post("/api/documents", files={"file": (
            "sample.csv", b"date,amount,purpose\n2026-01-01,10,One\n2026-01-01,12,Two\n")})
        assert upload.status_code == 201, upload.text
        end = f"/api/jobs/{upload.json()['job_id']}"
        found = client.get(f"{end}/transactions", params={"q": "two"})
        assert found.status_code == 200 and found.json()["indices"] == [1]
        correction = client.post(f"{end}/corrections", json={"transaction_index": 1, "field": "purpose",
                                 "value": "Checked", "reason": "Compared with synthetic source", "author": "Local"})
        assert correction.status_code == 201, correction.text
        assert client.get(f"{end}/transactions", params={"q": "two"}).json()["total"] == 0
        assert client.get(f"{end}/transactions", params={"q": "checked"}).json()["indices"] == [1]
        assert client.get(f"{end}/transactions", params={"amount_min": "-1"}).json()["detail"]["code"] == "invalid_filters"


def test_ocr_review_is_required_for_1c_export(tmp_path, monkeypatch):
    from bankstat import service
    from bankstat.demo import OWNER, fictional_1c
    from bankstat.domain import Issue

    original = service.extract_document

    def flagged(*args, **kwargs):
        raw = original(*args, **kwargs)
        raw.issues.append(Issue("ocr_review", "warning", "page", "Synthetic review marker"))
        return raw

    monkeypatch.setattr(service, "extract_document", flagged)
    with TestClient(create_app(tmp_path / "data.sqlite3", tmp_path / "sources")) as client:
        upload = client.post("/api/documents", params={"account": OWNER},
                             files={"file": ("sample.txt", fictional_1c())})
        assert upload.status_code == 201 and upload.json()["status"] == "ok", upload.text
        end = f"/api/jobs/{upload.json()['job_id']}"
        blocked = client.get(f"{end}/export", params={"format": "1c"})
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "review_required"
        assert client.post(f"{end}/accept").status_code == 200
        assert client.get(f"{end}/export", params={"format": "1c"}).content.startswith(b"1CClientBankExchange")


def test_csv_export_uses_statement_currency_without_rewriting_explicit_row_currency(tmp_path):
    import csv
    import io
    import json

    with TestClient(create_app(tmp_path / "data.sqlite3", tmp_path / "sources")) as client:
        upload = client.post("/api/documents", files={"file": (
            "sample.csv", b"date,amount,currency\n2026-01-01,10,\n2026-01-02,-12,EUR\n")},
            data={"config": json.dumps({"statement_currency": "USD"})})
        assert upload.status_code == 201, upload.text
        end = f"/api/jobs/{upload.json()['job_id']}"
        exported = client.get(end + "/export", params={"format": "csv"})
        assert exported.status_code == 200
        assert [row["currency"] for row in csv.DictReader(io.StringIO(exported.text))] == ["USD", "EUR"]
