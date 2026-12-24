"""Card and checking account exports: auto selection, explicit versions and traceability."""

import pytest
from fastapi.testclient import TestClient

from bankstat.api import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "test.sqlite3", tmp_path / "files")) as api:
        yield api


def _processed(client, source):
    files = {"file": ("unrelated-name.csv", source)}
    detected = client.post("/api/detect", files=files).json()
    assert detected["selection"]["reason"] == "confident_match"
    version = detected["selection"]["selected"]
    assert version
    results = []
    for options in ({}, {"template_version_id": version}):
        response = client.post("/api/documents", files=files, data=options)
        assert response.status_code == 201, response.text
        job = response.json()
        assert job["template_version_id"] == version
        endpoint = "/api/jobs/" + job["job_id"]
        results.append(client.get(endpoint + "/result").json())
    assert results[0] == results[1]
    return results[0], endpoint


@pytest.mark.parametrize(("source", "expected"), [
    ("Date,Description,Amount,Running Bal.\n"
     '01/05/2026,Deposit,12.34,"1,012.34"\n'
     '01/22/2026,Debit,-2.14,"1,010.20"\n',
     [("2026-01-05", "12.34", "inflow"), ("2026-01-22", "2.14", "outflow")]),
    ("Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #\n"
     "DEBIT,04/06/2026,Shop,-8.25,DEBIT_CARD,15.00,\n"
     "CREDIT,04/14/2026,Reward,1.20,REFUND,16.20,\n",
     [("2026-04-06", "8.25", "outflow"), ("2026-04-14", "1.20", "inflow")]),
    ("Transaction Date,Posted Date,Card No.,Description,Category,Debit,Credit\n"
     "2026-03-01,2026-03-02,0000,Order,Shopping,40.90,\n"
     "2026-03-02,2026-03-04,0000,Payment,Payment,,18.10\n",
     [("2026-03-02", "40.90", "outflow"), ("2026-03-04", "18.10", "inflow")]),
])
def test_us_csv_layouts(client, source, expected):
    result, _ = _processed(client, source.encode())
    assert result["status"] == "ok" and result["metadata"]["currency"]["normalized"] == "USD"
    assert [tuple(row["fields"][key]["normalized"] for key in ("posting_date", "amount", "direction"))
            for row in result["transactions"]] == expected
    if "Running Bal." in source:
        assert result["transactions"][0]["fields"]["balance_after"]["normalized"] == "1012.34"
    if "Transaction Date" in source:
        assert result["transactions"][0]["fields"]["document_date"]["normalized"] == "2026-03-01"


CARD = ("Дата операции;Дата платежа;Статус;Сумма операции;Валюта операции;"
        "Сумма платежа;Валюта платежа;Описание\n")


@pytest.mark.parametrize("encoding", ["cp1251", "utf-8-sig"])
def test_card_status_amount_and_original_row_numbers(client, encoding):
    source = (CARD +
              "02.03.2026 10:11:12;03.03.2026;OK;-2,00;EUR;-210,00;RUB;Покупка\n"
              "02.03.2026 11:10:00;;FAILED;-49,80;RUB;-49,80;RUB;Отказ\n"
              "02.03.2026 12:00:00;;PENDING;-1,20;RUB;-1,20;RUB;Ожидает\n"
              "03.03.2026 10:00:00;03.03.2026;OK;20,00;RUB;20,00;RUB;Возврат\n").encode(encoding)
    result, endpoint = _processed(client, source)
    assert result["status"] == "ok"
    assert [(issue["code"], issue["source"]["line"]) for issue in result["issues"]] == [
        ("card_payment_failed", 3), ("card_payment_unconfirmed", 4)]
    assert [row["source"]["line"] for row in result["transactions"]] == [2, 5]
    first = result["transactions"][0]["fields"]
    assert first["posting_date"]["normalized"] == "2026-03-02"
    assert first["posting_date"]["raw"] == "02.03.2026 10:11:12"
    assert first["amount"]["source"]["column"] == "Сумма платежа"
    stats = client.get(endpoint + "/transactions?limit=1").json()["stats"]
    assert stats["by_currency"] == [{"currency": "RUB", "count": 2, "inflow": "20.00",
                                      "outflow": "210.00", "net": "-190.00"}]
    exported = client.get(endpoint + "/export?format=csv").content.decode("utf-8")
    assert "Отказ" not in exported and "Ожидает" not in exported and "Возврат" in exported


def test_unrelated_status_and_day_first_dates_are_untouched(client):
    source = "Date;Amount;Статус\n01/05/2026;-1;FAILED\n".encode()
    response = client.post("/api/documents", files={"file": ("card.csv", source)})
    assert response.status_code == 201 and response.json()["template_version_id"] is None
    result = client.get(f"/api/jobs/{response.json()['job_id']}/result").json()
    assert len(result["transactions"]) == 1
    assert result["transactions"][0]["fields"]["posting_date"]["normalized"] == "2026-05-01"

def test_distinct_times_are_not_duplicate_but_repeated_timestamp_is(client):
    source = (CARD +
              "02.03.2026 10:11:12;03.03.2026;OK;-2,00;RUB;-2,00;RUB;Проезд\n"
              "02.03.2026 11:10:00;03.03.2026;OK;-2,00;RUB;-2,00;RUB;Проезд\n"
              "02.03.2026 11:10:00;03.03.2026;OK;-2,00;RUB;-2,00;RUB;Проезд\n").encode()
    result, _ = _processed(client, source)
    assert len(result["transactions"]) == 3
    assert [issue["source"]["line"] for issue in result["issues"]
            if issue["code"] == "possible_duplicate"] == [4]
