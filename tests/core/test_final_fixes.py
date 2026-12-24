"""Regression checks for final statement and evaluation repairs."""

import json
from pathlib import Path

from bankstat.extract import extract_document
from bankstat.normalize import normalize
from bankstat.service import ProcessingService

from samples.evaluate import evaluate, match_operations
from samples.generate import generate


def test_saved_template_missing_required_header_is_not_selected(tmp_path):
    service = ProcessingService(tmp_path / "db.sqlite3", tmp_path / "sources")
    template = service.repository.create_template("strict csv")
    version = service.create_version(template["id"], "csv", {"delimiter": ";"},
                                     {"headers": ["Date", "Amount", "Purpose", "Account"]})
    for amount in ("1", "2"):
        training = f"Date;Amount;Purpose;Account\n2026-02-01;{amount};A;001\n".encode()
        service.test_version(version["id"], training, "train.csv")
    service.activate_version(version["id"])
    result = service.classify_upload(b"Date;Amount;Purpose\n2026-02-01;3;A\n", "holdout.csv")
    assert result["selection"]["candidates"][0]["score"] == 0.8
    assert "header:account" in result["selection"]["candidates"][0]["missing"]
    assert result["selection"]["selected"] is None


def test_one_c_counterparty_account_cannot_be_owner_context():
    data = ("1CClientBankExchange\nРасчСчет=001\n"
            "СекцияДокумент=Поручение\nДата=01.02.2026\nСумма=7\n"
            "ПлательщикСчет=001\nПолучательСчет=009\n"
            "КонецДокумента\nКонецФайла\n").encode("utf-8")
    statement = normalize(extract_document(data, "one_c"), account="009")
    assert statement.status != "ok"
    assert any(issue.code == "invalid_account_selection" for issue in statement.issues)
    assert all(tx.fields.get("direction") is None for tx in statement.transactions)


def test_one_c_multiple_owner_accounts_make_balance_inapplicable():
    data = ("1CClientBankExchange\nРасчСчет=001\nРасчСчет=002\n"
            "ДатаНачала=01.02.2026\nДатаКонца=28.02.2026\n"
            "НачальныйОстаток=10\nКонечныйОстаток=13\nВалюта=RUB\n"
            "СекцияДокумент=Поручение\nДата=02.02.2026\nСумма=3\n"
            "ПлательщикСчет=009\nПолучательСчет=001\n"
            "КонецДокумента\nКонецФайла\n").encode("utf-8")
    raw = extract_document(data, "one_c")
    statement = normalize(raw, account="001")
    assert len(raw.accounts) == 2
    assert any(issue.code == "balance_not_applicable" for issue in statement.issues)
    assert not any(issue.code == "balance_ok" for issue in statement.issues)


def test_unknown_one_c_section_fields_do_not_leak_into_metadata():
    data = ("1CClientBankExchange\nРасчСчет=001\n"
            "СекцияПакет=1\nНачальныйОстаток=999\nРасчСчет=009\n"
            "КонецПакета\nКонецФайла\n").encode("utf-8")
    raw = extract_document(data, "one_c")
    assert raw.accounts == ["001"]
    assert "НачальныйОстаток" not in raw.metadata
    assert any(issue.code == "unknown_section" for issue in raw.issues)


def test_unknown_one_c_section_ignores_end_prefixed_field_until_exact_boundary():
    data = ("1CClientBankExchange\nРасчСчет=001\n"
            "СекцияПакет=1\nКонецПериода=28.02.2026\nРасчСчет=009\n"
            "КонецПакета\nРасчСчет=002\nКонецФайла\n").encode("utf-8")
    raw = extract_document(data, "one_c")
    assert raw.accounts == ["001", "002"]
    assert "КонецПериода" not in raw.metadata
    assert raw.metadata["РасчСчет"] == "002"
    assert any(issue.code == "unknown_section" for issue in raw.issues)


def test_possible_duplicate_operations_are_flagged_and_retained():
    raw = extract_document(
        b"date,amount,purpose,account\n2026-02-01,3.00,Rent,001\n"
        b"2026-02-01,3.00,Rent,001\n", "csv")
    statement = normalize(raw)
    assert len(statement.transactions) == 2
    assert any(issue.code == "possible_duplicate" and issue.source.record == 3
               for issue in statement.issues)


def test_unknown_structure_has_reference_operation_and_manual_review():
    generate()
    root = Path(__file__).resolve().parents[2]
    manifest = json.loads((root / "samples" / "manifest.json").read_text(encoding="utf-8"))
    case = next(case for case in manifest["cases"] if case["file"] == "unknown_structure.csv")
    assert len(case["expected"]) == 1
    report = evaluate()
    assessed = next(row for row in report["cases"] if row["file"] == case["file"])
    assert assessed["status"] == "manual_review"
    assert assessed["found"] == 0
    assert report["metrics"]["manual_review_count"] == 1
    assert report["metrics"]["manual_review_share"] > 0


def test_operation_matching_counts_wrong_row_as_false_positive_and_negative():
    expected = [{"posting_date": "2026-04-01", "amount": "10.00",
                 "direction": "inflow", "purpose": "Rent"}]
    actual = [{**expected[0], "amount": "11.00"}]
    assert match_operations(expected, actual) == (0, 1, 1)
