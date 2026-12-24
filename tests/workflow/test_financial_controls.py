"""Регрессии допуска к 1С на вымышленных реквизитах. Пользовательская БД не нужна."""

import json
from decimal import Decimal
import sqlite3

from fastapi.testclient import TestClient
import pytest

from bankstat.api import create_app
from bankstat.domain import to_dict
from bankstat.export_1c import ExportError, export_1c
from bankstat.extract import extract_document
from bankstat.normalize import normalize

OWNER = "40702810000000000001"
OTHER = "40702810000000000002"


def _csv(side="inflow", closing="110", descending=False):
    first = f"01.02.2026;01.02.2026;001;20;inflow;{OWNER};RUB;100"
    second = f"02.02.2026;02.02.2026;002;10;{side};{OWNER};RUB;{closing}"
    rows = (second, first) if descending else (first, second)
    return ("date;document date;document number;amount;direction;account;currency;balance\n"
            + "\n".join(rows) + "\n").encode()


def _section(day, opening, closing, income="10"):
    return (f"СекцияРасчСчет\nРасчСчет={OWNER}\nДатаНачала={day}.02.2026\nДатаКонца={day}.02.2026\n"
            f"НачальныйОстаток={opening}\nВсегоПоступило={income}\nВсегоСписано=0.00\n"
            f"КонечныйОстаток={closing}\nКонецРасчСчет\n")


def _doc(day, amount="10.00"):
    return (f"СекцияДокумент=Платежное поручение\nНомер=00{day}\nДата={day}.02.2026\n"
            f"ПлательщикСчет={OTHER}\nПолучательСчет={OWNER}\n"
            f"Сумма={amount}\nДатаПоступило={day}.02.2026\nКонецДокумента\n")


def _txt(body):
    return (f"1CClientBankExchange\nВерсияФормата=1.03\nКодировка=Windows\nРасчСчет={OWNER}\n"
            + body + "КонецФайла\n").encode("cp1251")


def _upload(api, data, config=None):
    uploaded = api.post("/api/documents", files={"file": ("sample", data)},
                        data={"config": json.dumps(config or {})})
    assert uploaded.status_code == 201, uploaded.text
    return "/api/jobs/" + uploaded.json()["job_id"]


def _check(api, job, *, ready, review=False):
    frame = api.get(job + "/reconciliation").json()
    preflight = api.get(job + "/export/1c-check").json()
    assert frame["export"] == preflight and preflight["ready"] is ready
    response = api.get(job + "/export?format=1c")
    if ready and not review:
        assert response.status_code == 200 and "content-disposition" in response.headers
        restored = normalize(extract_document(response.content, "one_c"))
        assert restored.status == "ok" and restored.account == OWNER
        return restored
    assert response.status_code == 409 and "content-disposition" not in response.headers
    error = response.json()["detail"]
    assert error["code"] == ("review_required" if review else "export_not_possible")
    if not review:
        assert error["blockers"] == preflight["blockers"]
        assert frame["status"] != "ok"
    return frame


def _correct(api, job, index, field, value):
    correction = {"transaction_index": index, "field": field, "value": value,
                  "reason": "Сверено с учебным оригиналом", "author": "Тест"}
    assert api.post(job + "/corrections", json=correction).status_code == 201


@pytest.mark.parametrize("kind", ["csv", "pdf", "one_c"])
@pytest.mark.parametrize("code", ["000", "156", "840", "978", "999"])
def test_account_currency_overrides_rub_label_for_every_input(kind, code):
    # Прежняя версия могла сохранить RUB для любых 20-значных счетов.
    account = OWNER[:5] + code + OWNER[8:]
    result = to_dict(normalize(extract_document(_csv().replace(OWNER.encode(), account.encode()), "csv")))
    result["format"] = kind
    assert result["account"] == account
    with pytest.raises(ExportError, match="код " + code):
        export_1c(result)


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("closing,field,value", [("90", "direction", "outflow"), ("120", "amount", "20")])
def test_running_balance_uses_signed_movement_and_current_corrections(tmp_path, order, closing, field, value):
    source = _csv(closing=closing, descending=order == "desc")
    index = 0 if order == "desc" else 1
    with TestClient(create_app(tmp_path / "test.db", tmp_path / "files")) as api:
        job = _upload(api, source, {"balance_order": order})
        issues = {i["code"] for i in api.get(job + "/result").json()["issues"]}
        assert "balance_step_mismatch" in issues and "running_balance_ok" not in issues
        assert api.post(job + "/accept").status_code == 200
        _check(api, job, ready=False)
        _correct(api, job, index, field, value)
        _check(api, job, ready=True, review=True)
        assert api.post(job + "/accept").status_code == 200
        restored = _check(api, job, ready=True)
        assert len(restored.transactions) == 2
        fields = restored.transactions[index].fields
        assert fields["document_number"].normalized == "002"
        assert fields["direction"].normalized == ("outflow" if closing == "90" else "inflow")
        assert fields["amount"].normalized == Decimal("10" if closing == "90" else "20")
        _correct(api, job, index, "direction", "inflow" if closing == "90" else "outflow")
        assert api.post(job + "/accept").status_code == 200
        _check(api, job, ready=False)


@pytest.mark.parametrize("line", ["Сумма=1.00", "Дата=14.02.2026", "Номер=999", f"ПолучательСчет={OTHER}"])
def test_two_conflicting_values_in_one_document_are_not_silently_overwritten(line):
    data = _txt(_doc("01", "10.00\n" + line))
    statement = normalize(extract_document(data, "one_c"))
    assert any(i.code == "conflicting_requisite" and i.source.record == 1 for i in statement.issues)
    with pytest.raises(ExportError):
        export_1c(to_dict(statement))


def test_repeated_headers_equal_amounts_and_identical_sections_are_allowed():
    first = _section("01", 100, 110)
    data = _txt(f"РасчСчет={OTHER}\n" + first + first + _section("02", 110, 120)
                + _doc("01", "10.00\nСумма=10,0") + _doc("02"))
    original = normalize(extract_document(data, "one_c"), account=OWNER)
    assert original.status == "ok" and len(original.transactions) == 2
    exchange, _ = export_1c(to_dict(original))
    restored = normalize(extract_document(exchange, "one_c"))
    assert restored.status == "ok" and restored.account == OWNER
    assert restored.metadata["total_income"].normalized == Decimal("20.00")
    assert [tx.fields["document_number"].normalized for tx in restored.transactions] == ["0001", "0002"]


@pytest.mark.parametrize("body,expected", [
    (_section("01", 100, 109) + _section("02", 109, 120), "section_balance_mismatch"),
    (_section("01", 100, 110) + _section("xx", 110, 120), "duplicate_account_section"),
    (_section("01", 100, 110) + _section("02", 110, 120, "?"), "section_amount_invalid"),
])
def test_overall_totals_do_not_hide_local_section_errors(tmp_path, body, expected):
    with TestClient(create_app(tmp_path / "test.db", tmp_path / "files")) as api:
        job = _upload(api, _txt(body + _doc("01") + _doc("02")))
        assert expected in {i["code"] for i in api.get(job + "/result").json()["issues"]}
        assert api.post(job + "/accept").status_code == 200
        _check(api, job, ready=False)


def test_date_correction_must_keep_daily_turnovers_and_can_restore_them(tmp_path):
    with TestClient(create_app(tmp_path / "test.db", tmp_path / "files")) as api:
        data = _txt(_section("01", 100, 110) + _section("02", 110, 120) + _doc("01") + _doc("02"))
        job = _upload(api, data)
        _check(api, job, ready=True)
        _correct(api, job, 0, "posting_date", "2026-02-02")
        assert api.post(job + "/accept").status_code == 200
        _check(api, job, ready=False)
        _correct(api, job, 0, "posting_date", "2026-02-01")
        _check(api, job, ready=True, review=True)
        assert api.post(job + "/accept").status_code == 200
        restored = _check(api, job, ready=True)
        assert [t.fields["posting_date"].normalized.day for t in restored.transactions] == [1, 2]


def test_legacy_accepted_job_rechecked_without_altering_history(tmp_path):
    # Старая версия сохраняла последнее значение повторного реквизита без ошибки.
    database = tmp_path / "test.db"
    with TestClient(create_app(database, tmp_path / "files")) as api:
        job = _upload(api, _txt(_doc("01", "12.30\nСумма=1.00")))
        old_result = to_dict(normalize(extract_document(_txt(_doc("01", "1.00")), "one_c")))
        with sqlite3.connect(database) as db:
            db.execute("UPDATE jobs SET status='ok', review_status='accepted', result_json=?, issues_json='[]'",
                       (json.dumps(old_result, ensure_ascii=False),))
    with TestClient(create_app(database, tmp_path / "files")) as api:
        _check(api, job, ready=False)
        assert api.get(job + "/result").json() == old_result
