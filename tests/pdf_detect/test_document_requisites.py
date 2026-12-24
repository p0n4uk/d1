"""Проверка полей платёжного документа на синтетических PDF, без банковских данных."""
import json
from time import monotonic
from types import SimpleNamespace

from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.extract import extract_document
from bankstat.extract_pdf import _extract_table
from bankstat.normalize import normalize
from bankstat.pdf_layouts import PdfStatement
from samples.generate import make_pdf


ACCOUNT = "40702810000000000001"


def test_pdf_document_requisites_survive_1c_round_trip(tmp_path):
    pdf = make_pdf([["Posting Date", "Document Date", "Document Number", "Amount"],
                    ["2026-03-07", "2026-03-01", "0007", "-2.10"]])
    with TestClient(create_app(tmp_path / "test.sqlite3", tmp_path / "sources")) as client:
        upload = client.post("/api/documents", params={"account": ACCOUNT},
                             data={"config": json.dumps({"statement_currency": "RUB"})},
                             files={"file": ("forms.pdf", pdf)})
        assert upload.status_code == 201 and upload.json()["status"] == "ok"
        job = "/api/jobs/" + upload.json()["job_id"]
        check = client.get(job + "/export/1c-check").json()
        assert check["ready"] and not check["requires_confirmation"]
        exported = client.get(job + "/export?format=1c")
        assert exported.status_code == 200 and exported.headers["x-exported-operations"] == "1"
        fields = normalize(extract_document(exported.content, "one_c")).transactions[0].fields
        assert str(fields["posting_date"].normalized) == "2026-03-07"
        assert str(fields["document_date"].normalized) == "2026-03-01"
        assert fields["document_number"].normalized == "0007"


def test_wrapped_russian_headers_keep_identifiers_and_page_references():
    # На следующей странице подписи могут быть в одну строку и в другом порядке.
    raw = PdfStatement("pdf")
    headers = [["Дата\nоперации", "Дата\nдокумента", "№\nдокумента", "Сумма"],
               ["Дата операции", "№ документа", "Дата документа", "Сумма"]]
    values = [["07.03.2026", "06.03.2026", "0007", "-2.10"],
              ["08.03.2026", "0008", "05.03.2026", "+3.80"]]
    cells = [(i, 1, i + 1, 2) for i in range(4)]
    row = SimpleNamespace(bbox=(0, 1, 4, 2), cells=cells)
    for index in range(2):
        table = SimpleNamespace(rows=[row, row], extract=lambda: [headers[index], values[index]])
        _extract_table(raw, table, index + 1, {}, index, monotonic() + 10)
    result = normalize(raw)
    assert result.status == "ok" and len(result.transactions) == 2
    first, second = [transaction.fields for transaction in result.transactions]
    assert first["document_number"].normalized == "0007"
    assert str(first["document_date"].normalized) == "2026-03-06"
    assert second["document_number"].normalized == "0008"
    assert str(second["document_date"].normalized) == "2026-03-05"
    assert second["document_date"].source.page == 2
    assert second["document_date"].source.coordinates == cells[2]


def test_payment_account_pdf_does_not_invent_document_requisites(tmp_path):
    # Две строки в геометрии встроенного шаблона: дата, время, код авторизации,
    # описание, сумма и остаток. Это не дата и номер платёжного документа.
    pdf = make_pdf([[]] * 15 + [
        ["07.03.2026  12:00", "0017", "Demo", "-2.10" + " " * 38 + "97.90"],
        ["06.03.2026  12:00", "0016", "Demo", "+3.80" + " " * 38 + "100.00"],
    ], ruled=False)
    with TestClient(create_app(tmp_path / "test.sqlite3", tmp_path / "sources")) as client:
        template = next(item for item in client.get("/api/templates").json()
                        if item.get("builtin_key") == "sber_payment_account_pdf")
        versions = client.get(f"/api/templates/{template['id']}/versions").json()
        version = next(item for item in versions if item["active"])
        upload = client.post("/api/documents", params={"account": ACCOUNT},
                             data={"template_version_id": version["id"]},
                             files={"file": ("payment.pdf", pdf)})
        assert upload.status_code == 201 and upload.json()["status"] == "ok"
        job = "/api/jobs/" + upload.json()["job_id"]
        check = client.get(job + "/export/1c-check").json()
        assert not check["ready"] and check["blocked_operation_count"] == 2
        blockers = {item["code"]: item["count"] for item in check["blockers"]}
        assert blockers == {"document_date_missing": 2, "document_number_missing": 2}
        assert client.get(job + "/export?format=csv").status_code == 200
        assert client.get(job + "/export?format=1c").status_code == 409


def test_duplicate_document_headers_do_not_override_the_selected_column():
    raw = PdfStatement("pdf")
    headers = ["Дата операции", "Дата документа", "Дата\nдокумента", "Сумма"]
    table = SimpleNamespace(extract=lambda: [headers, ["07.03.2026", "06.03.2026", "05.03.2026", "2.10"]])
    _extract_table(raw, table, 1, {}, 0, monotonic() + 10)
    assert not raw.complete and not raw.rows
    assert {issue.code for issue in raw.issues} == {"duplicate_headers"}
