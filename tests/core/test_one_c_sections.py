"""Lossless 1C document kinds and defensive parsing of damaged sections."""

import pytest
from fastapi.testclient import TestClient

from bankstat.extract import extract_document
from bankstat.export_1c import ExportError, export_1c
from bankstat.domain import to_dict
from bankstat.normalize import normalize


OWNER = "40702810000000000001"
OTHER = "40702810000000000002"


def mixed_orders() -> bytes:
    return (
        "1CClientBankExchange\nВерсияФормата=1.03\nКодировка=windows-1251\n"
        f"РасчСчет={OWNER}\nСекцияРасчСчет\nРасчСчет={OWNER}\n"
        "ДатаНачала=10.12.2026\nДатаКонца=10.12.2026\n"
        "НачальныйОстаток=100.50\nВсегоПоступило=10\nВсегоСписано=2.75\n"
        "КонечныйОстаток=107.75\nКонецРасчСчет\n"
        "СекцияДокумент=Платежное поручение\nНомер=ABC007\nДата=09.12.2026\n"
        f"ПлательщикСчет={OTHER}\nПолучательСчет={OWNER}\n"
        "Сумма=10\nДатаПоступило=10.12.2026\nКонецДокумента\n"
        "СекцияДокумент=Банковский ордер\nНомер=0008\nДата=10.12.2026\n"
        f"ПлательщикСчет={OWNER}\nПолучательСчет={OTHER}\n"
        "Сумма=2.75\nДатаСписано=10.12.2026\nКонецДокумента\nКонецФайла\n"
    ).encode("cp1251")


def test_one_c_mixed_order_types_survive_api_roundtrip(tmp_path):
    from bankstat.api import create_app

    data = mixed_orders()
    with TestClient(create_app(tmp_path / "db.sqlite", tmp_path / "sources")) as client:
        for iteration in range(2):
            upload = client.post("/api/documents", files={"file": (f"demo-{iteration}.txt", data)})
            assert upload.status_code == 201 and upload.json()["status"] == "ok"
            url = f"/api/jobs/{upload.json()['job_id']}"
            result = client.get(url + "/result").json()
            assert result["account"] == OWNER
            assert {"balance_ok", "turnover_ok"} <= {i["code"] for i in result["issues"]}
            rows = [t["fields"] for t in result["transactions"]]
            assert [(r["document_type"]["normalized"], r["document_number"]["normalized"],
                     r["direction"]["normalized"], r["posting_date"]["normalized"]) for r in rows] == [
                ("Платежное поручение", "ABC007", "inflow", "2026-12-10"),
                ("Банковский ордер", "0008", "outflow", "2026-12-10"),
            ]
            lines = data.decode("cp1251").splitlines()
            for row in rows:
                kind = row["document_type"]
                assert lines[kind["source"]["line"] - 1] == "СекцияДокумент=" + kind["raw"]
            assert rows[0]["document_date"]["normalized"] == "2026-12-09"
            exported = client.get(url + "/export", params={"format": "1c"})
            assert exported.status_code == 200
            data = exported.content


def test_document_type_cannot_inject_another_section():
    result = to_dict(normalize(extract_document(mixed_orders(), "one_c")))
    result["transactions"][0]["fields"]["document_type"] = {"normalized": "Ордер\nСумма=999"}
    with pytest.raises(ExportError, match="Вид документа"):
        export_1c(result)


def test_account_section_after_unclosed_document_does_not_duplicate_operation():
    data = ("1CClientBankExchange\nРасчСчет=001\n"
            "СекцияДокумент=Банковский ордер\nСумма=12\n"
            "СекцияРасчСчет\nРасчСчет=001\nКонецРасчСчет\nКонецФайла\n")
    raw = extract_document(data.encode("cp1251"), "one_c")
    assert not raw.complete
    assert [row.values["Сумма"] for row in raw.rows] == ["12"]
    assert [i.code for i in raw.issues].count("unclosed_section") == 1
    assert len(raw.account_sections) == 1

