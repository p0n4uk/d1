"""Optional party INNs survive imports, editable rules and strict 1C export."""

from copy import deepcopy
import csv
import io

import pytest
from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.export_1c import ExportError, export_1c


OWNER = "40702810000000000001"
OTHER = "40702810000000000002"
INN_HEADERS = ("ИННплательщика", "ИНН получателя")


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "db.sqlite3", tmp_path / "sources")) as client:
        yield client


def csv_data(rows, inn_headers=INN_HEADERS):
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";", lineterminator="\n")
    writer.writerow(["date", "document date", "document number", "amount", "direction",
                     "account", "currency", "purpose", "payer account", "payee account", *inn_headers])
    for index, inns in enumerate(rows, 1):
        writer.writerow(["2026-02-02", "2026-02-01", f"{index:04d}", "12.30", "inflow",
                         OWNER, "RUB", "Neutral source", OTHER, OWNER, *inns])
    return output.getvalue().encode()


def upload(client, data, name="inn.csv", **form):
    response = client.post("/api/documents", files={"file": (name, data)}, data=form)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "ok", response.text
    job = response.json()["job_id"]
    result = client.get(f"/api/jobs/{job}/result")
    assert result.status_code == 200, result.text
    return job, result.json()


def test_csv_party_inns_are_strings_with_leading_zeroes_and_source(client):
    data = csv_data([(" 0012345678 ", "009876543210"), ("0", "0")])
    job, result = upload(client, data)
    first, second = (tx["fields"] for tx in result["transactions"])
    for name, raw, column in (("payer_inn", " 0012345678 ", INN_HEADERS[0]),
                              ("payee_inn", "009876543210", INN_HEADERS[1])):
        assert first[name]["raw"] == raw
        assert first[name]["normalized"] == raw.strip()
        assert first[name]["source"] == {**first[name]["source"], "kind": "csv", "record": 2,
                                         "line": 2, "column": column}
        assert second[name]["raw"] == second[name]["normalized"] == "0"
    assert client.get(f"/api/jobs/{job}/export?format=json").json()["transactions"] == result["transactions"]
    exported = client.get(f"/api/jobs/{job}/export?format=csv")
    rows = list(csv.DictReader(io.StringIO(exported.text)))
    assert [(row["payer_inn"], row["payee_inn"]) for row in rows] == [
        ("0012345678", "009876543210"), ("0", "0")]
    document = client.get(f"/api/jobs/{job}").json()["document_id"]
    assert client.get(f"/api/documents/{document}/source").content == data


def test_one_c_party_inns_keep_zeroes_and_exact_source_lines(client):
    text = ("1CClientBankExchange\r\nВерсияФормата=1.03\r\nКодировка=Windows\r\n"
            f"РасчСчет={OWNER}\r\nСекцияДокумент=Платежное поручение\r\n"
            "Номер=0007\r\nДата=01.02.2026\r\nДатаСписано=02.02.2026\r\nСумма=12.30\r\n"
            f"ПлательщикСчет={OWNER}\r\nПолучательСчет={OTHER}\r\n"
            "ПлательщикИНН=0012345678\r\nПолучательИНН=0\r\nКонецДокумента\r\nКонецФайла\r\n")
    _, result = upload(client, text.encode("cp1251"), "inn.txt")
    fields = result["transactions"][0]["fields"]
    assert fields["direction"]["normalized"] == "outflow"
    for name, key, value in (("payer_inn", "ПлательщикИНН", "0012345678"),
                             ("payee_inn", "ПолучательИНН", "0")):
        field = fields[name]
        assert field["raw"] == field["normalized"] == value
        assert field["source"]["kind"] == "one_c" and field["source"]["record"] == 1
        assert field["source"]["column"] == key
        assert field["source"]["line"] == text.splitlines().index(f"{key}={value}") + 1


def test_template_mapping_and_versioned_keyword_rules_support_both_inns(client):
    headers = ("Код отправителя", "Код адресата")
    config = {"column_map": {"payer_inn": headers[0], "payee_inn": headers[1], "direction": "direction"}}
    template = client.post("/api/templates", json={"name": "Party INNs"}).json()
    version = client.post(f"/api/templates/{template['id']}/versions", json={"format": "csv", "config": config})
    assert version.status_code == 201, version.text
    data = csv_data([("0012345678", "0"), ("0077777777", "009876543210"), ("", "")], headers)
    job, original = upload(client, data, template_version_id=version.json()["id"])
    assert "payer_inn" not in original["transactions"][2]["fields"]
    before = client.get("/api/category-rules").json()["active"]
    rules = [{"category": "Payer match", "keywords": ["123456"], "fields": ["payer_inn"]},
             {"category": "Payee match", "keywords": ["987654"], "fields": ["payee_inn"]}]
    saved = client.post("/api/category-rules", json={"rules": rules})
    assert saved.status_code == 201, saved.text
    rerun = client.post(f"/api/jobs/{job}/rerun")
    assert rerun.status_code == 201, rerun.text
    result = client.get(f"/api/jobs/{rerun.json()['job_id']}/result").json()
    for tx, name, category in zip(result["transactions"], ("payer_inn", "payee_inn"),
                                   ("Payer match", "Payee match")):
        fields = tx["fields"]
        assert fields["category"]["normalized"] == category
        assert fields["category"]["source"] == fields[name]["source"]
        assert fields["category"]["transformations"][0].endswith(f"@v{saved.json()['version']}")
    assert "category" not in result["transactions"][2]["fields"]
    assert client.get(f"/api/jobs/{job}/result").json() == original
    versions = client.get("/api/category-rules").json()["versions"]
    assert next(item for item in versions if item["id"] == before["id"])["rules"] == before["rules"]


def test_export_reimport_preserves_known_inns_and_never_invents_missing_ones(client):
    expected = [("0012345678", "0"), ("", "009876543210"), ("0", ""), ("", "")]
    job, _ = upload(client, csv_data(expected))
    exported = client.get(f"/api/jobs/{job}/export?format=1c")
    assert exported.status_code == 200, exported.text
    sections = exported.content.decode("cp1251").split("СекцияДокумент=")[1:]
    _, again = upload(client, exported.content, "roundtrip.txt")
    assert len(sections) == len(again["transactions"]) == len(expected)
    for inns, section, tx in zip(expected, sections, again["transactions"]):
        for (name, key), value in zip((("payer_inn", "ПлательщикИНН"), ("payee_inn", "ПолучательИНН")), inns):
            lines = [line for line in section.splitlines() if line.startswith(key + "=")]
            assert lines == ([f"{key}={value}"] if value else [])
            if value:
                assert tx["fields"][name]["raw"] == tx["fields"][name]["normalized"] == value
            else:
                assert name not in tx["fields"]
    generic_job, generic = upload(client, csv_data([("1234567890", "9876543210")], ("ИНН", "Tax ID")))
    assert not {"payer_inn", "payee_inn"} & generic["transactions"][0]["fields"].keys()
    no_inns = client.get(f"/api/jobs/{generic_job}/export?format=1c")
    assert no_inns.status_code == 200 and "ИНН=" not in no_inns.content.decode("cp1251")


def test_optional_inns_keep_identifier_and_encoding_guards(client):
    _, original = upload(client, csv_data([("0012345678", "009876543210")]))
    for name in ("payer_inn", "payee_inn"):
        for value in ("001\r\nСумма=999", "001\x00", "001\x85", "001\u2028", "001\u2029", " 001", "源"):
            result = deepcopy(original)
            bad = deepcopy(result["transactions"][0])
            bad["fields"][name]["normalized"] = value
            result["transactions"].append(bad)
            with pytest.raises(ExportError, match="Windows-1251" if value == "源" else "управляющих символов"):
                export_1c(result)
