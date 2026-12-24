"""Contract checks for text-layout rows and source-column preview."""

import json
import time

from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.domain import RawStatement
from bankstat.extract_csv import extract_csv
from bankstat.extract_pdf import _extract_manual_layout
from bankstat.normalize import normalize


def word(text, x, top):
    return {"text": text, "x0": x, "x1": x + max(len(text) * 4, 10),
            "top": top, "bottom": top + 8}


class Page:
    width = 595
    height = 842
    chars = [1]

    def crop(self, bbox):
        return self

    def extract_words(self):
        return [
            word("01.07.2025", 48, 100), word("12:00", 105, 100),
            word("Перевод", 185, 100), word("+20,00", 425, 100), word("125,00", 525, 100),
            word("01.07.2025", 48, 111), word("получателю", 185, 111),
            word("01.07.2025", 48, 150), word("11:00", 105, 150),
            word("Пополнение", 185, 150), word("5,00", 430, 150),
            word("105,00", 525, 150),
            word("Продолжение", 239, 400),
        ]


class Pdf:
    pages = [Page()]


LAYOUT = {
    "table_strategy": "manual", "table_bbox": [35, 75, 580, 812],
    "column_splits": [99, 145, 184, 372, 493],
    "column_names": ["Дата", "Время", "Код", "Описание", "Сумма", "Остаток"],
    "row_start_columns": ["Дата", "Время"], "join_continuations": True,
    "continuation_columns": ["Описание"], "max_row_height": 46,
    "column_map": {"posting_date": "Дата", "amount": "Сумма", "purpose": "Описание",
                   "balance_after": "Остаток"},
    "balance_order": "desc", "unsigned_direction": "outflow", "statement_currency": "RUB",
}


def test_template_layout_rules_build_rows_and_infer_direction_from_balance():
    raw = RawStatement("pdf", metadata={"opening_balance": "100,00",
                                        "total_income": "25,00", "total_expense": "0,00"})
    _extract_manual_layout(Pdf(), raw, LAYOUT, time.monotonic() + 5)
    assert len(raw.rows) == 2
    # The second line repeats the processing date but has no time, so it continues the row.
    assert raw.rows[0].values["Описание"] == "Перевод\nполучателю"
    assert raw.rows[0].values["Дата"] == "01.07.2025"
    assert raw.rows[0].field_sources["Сумма"].coordinates is not None
    assert [issue.code for issue in raw.issues] == ["pdf_lines_outside_rows"]
    statement = normalize(raw, LAYOUT)
    older = statement.transactions[1].fields["direction"]
    assert older.normalized == "inflow" and older.transformations == ["running_balance"]
    assert statement.metadata["currency"].normalized == "RUB"
    assert any(issue.code == "running_balance_ok" for issue in statement.issues)


def test_running_balance_reports_amount_that_does_not_match_balance_change():
    raw = RawStatement("pdf", metadata={"opening_balance": "100,00"})
    _extract_manual_layout(Pdf(), raw, LAYOUT, time.monotonic() + 5)
    raw.rows[1].values["Сумма"] = "6,00"
    statement = normalize(raw, LAYOUT)
    assert any(issue.code == "balance_step_mismatch" for issue in statement.issues)
    assert statement.status == "partial"


def test_structure_preview_and_named_mapping_do_not_store_document(tmp_path):
    csv = "First,Second,Third\n2025-07-01,Получатель,12.50\n".encode()
    with TestClient(create_app(tmp_path / "db.sqlite3", tmp_path / "sources")) as client:
        response = client.post("/api/structure-preview", files={"file": ("sample.csv", csv, "text/csv")})
        assert response.status_code == 200
        assert response.json()["headers"] == ["First", "Second", "Third"]
        assert response.json()["rows"][0]["values"]["Second"] == "Получатель"
        assert not list((tmp_path / "sources").iterdir())
        config = {"column_map": {"posting_date": "First", "payee": "Second", "amount": "Third"}}
        preview = client.post("/api/templates/preview", data={"format": "csv", "config": json.dumps(config)},
                              files={"file": ("sample.csv", csv, "text/csv")})
        assert preview.status_code == 200
        fields = preview.json()["result"]["transactions"][0]["fields"]
        assert fields["posting_date"]["normalized"] == "2025-07-01"
        assert fields["payee"]["normalized"] == "Получатель"
        assert fields["amount"]["normalized"] == "12.50"


def test_headerless_csv_maps_positions_after_preamble(tmp_path):
    csv = "Отчёт банка\nПериод: июль 2025\n01.07.2025;Получатель;125,50\n02.07.2025;Плательщик;-10,00\n".encode()
    config = {"headerless": True, "header_row": 3, "delimiter": ";",
              "column_map": {"posting_date": "Столбец 1", "payee": "Столбец 2", "amount": "Столбец 3"}}
    with TestClient(create_app(tmp_path / "db.sqlite3", tmp_path / "sources")) as client:
        inspection = client.post("/api/structure-preview", data={"config": json.dumps(config)},
                                 files={"file": ("bank.csv", csv, "text/csv")})
        assert inspection.status_code == 200
        assert inspection.json()["headers"] == ["Столбец 1", "Столбец 2", "Столбец 3"]
        preview = client.post("/api/templates/preview", data={"format": "csv", "config": json.dumps(config)},
                              files={"file": ("bank.csv", csv, "text/csv")})
        assert preview.status_code == 200
        assert preview.json()["transactions_count"] == 2
        assert preview.json()["result"]["transactions"][1]["fields"]["direction"]["normalized"] == "outflow"


def test_named_positional_template_survives_new_client(tmp_path):
    csv = "01.07.2025;Получатель;125,50\n".encode("cp1251")
    config = {"headerless": True, "delimiter": ";", "encoding": "cp1251",
              "column_map": {"posting_date": "Столбец 1", "payee": "Столбец 2", "amount": "Столбец 3"}}
    app = lambda: create_app(tmp_path / "db.sqlite3", tmp_path / "sources")
    with TestClient(app()) as client:
        template = client.post("/api/templates", json={"name": "Банк А — CSV без заголовка"}).json()
        version_response = client.post(f"/api/templates/{template['id']}/versions", json={
            "format": "csv", "config": config, "matcher": {"headers": ["Столбец 1", "Столбец 2", "Столбец 3"]}})
        assert version_response.status_code == 201, version_response.text
        version_id = version_response.json()["id"]
    with TestClient(app()) as client:
        assert client.get(f"/api/template-versions/{version_id}").json()["config"] == config
        result = client.post("/api/documents", data={"template_version_id": version_id},
                             files={"file": ("bank.csv", csv, "text/csv")})
        assert result.status_code == 201, result.text
        assert result.json()["template_version_id"] == version_id
        job = client.get(f"/api/jobs/{result.json()['job_id']}/result").json()
        assert job["transactions"][0]["fields"]["payee"]["normalized"] == "Получатель"


def test_one_c_account_section_balances_and_cp1251(tmp_path):
    one_c = ("1CClientBankExchange\nВерсияФормата=1.03\nКодировка=Windows\n"
             "ДатаНачала=01.07.2025\nДатаКонца=31.07.2025\nРасчСчет=40702810000000000001\n"
             "СекцияРасчСчет\nРасчСчет=40702810000000000001\n"
             "НачальныйОстаток=100.00\nВсегоПоступило=25.00\nВсегоСписано=0.00\n"
             "КонечныйОстаток=125.00\nКонецРасчСчет\n"
             "СекцияДокумент=Платежное поручение\nНомер=1\nДата=02.07.2025\n"
             "ДатаПоступило=02.07.2025\nСумма=25.00\n"
             "ПлательщикСчет=40702810000000000002\nПолучательСчет=40702810000000000001\n"
             "НазначениеПлатежа=Оплата услуг\nКонецДокумента\nКонецФайла\n").encode("cp1251")
    with TestClient(create_app(tmp_path / "db.sqlite3", tmp_path / "sources")) as client:
        response = client.post("/api/documents", files={"file": ("bank.txt", one_c, "text/plain")})
        assert response.status_code == 201, response.text
        result = client.get(f"/api/jobs/{response.json()['job_id']}/result").json()
        assert result["status"] == "ok"
        assert result["metadata"]["opening_balance"]["normalized"] == "100.00"
        assert result["metadata"]["closing_balance"]["source"]["line"] == 12
        assert result["metadata"]["total_income"]["normalized"] == "25.00"
        assert result["transactions"][0]["fields"]["direction"]["normalized"] == "inflow"
        assert not any(issue["code"] == "unknown_section" for issue in result["issues"])


def test_headerless_semicolon_detection_with_decimal_comma():
    raw = extract_csv("01.07.2025;12,50\n02.07.2025;13,75\n".encode(),
                      {"headerless": True})
    assert raw.headers == ["Столбец 1", "Столбец 2"]
    assert [row.values["Столбец 2"] for row in raw.rows] == ["12,50", "13,75"]
