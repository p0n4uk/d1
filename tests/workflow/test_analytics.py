"""Local multi-statement analytics: exact amounts and conservative duplicate handling."""

from decimal import localcontext

import pytest
from fastapi.testclient import TestClient

from bankstat.analytics import analyze_statements
from bankstat.api import create_app


def _fields(**values):
    return {name: {"normalized": value} for name, value in values.items()}


def _row(day="2026-01-03", amount="10.00", side="outflow", **values):
    return {"fields": _fields(posting_date=day, amount=amount, direction=side, **values)}


def _entry(name, rows, *, owner=None, sha=None, doc=None, fmt="csv", **metadata):
    job = {"id": name, "filename": name + ".txt", "sha256": sha or name,
           "document_id": doc or name, "status": "ok", "review_status": "accepted"}
    result = {"format": fmt, "account": owner, "transactions": rows, "metadata": _fields(**metadata)}
    return job, result


def _codes(report):
    return {w["code"] for w in report["warnings"]}


def test_exact_currency_trends_top_five_and_earliest_tied_peak():
    rows = [_row("2026-04-04", "999999999999999999999999999999.91", "inflow", currency="rub"),
            _row("2026-04-04", "0.09", "inflow", currency="RUB"),
            _row("2026-01-01", "5.00", "outflow", currency="USD")]
    rows += [_row("2026-01-20", str(i), category=f"Cat {i}") for i in range(1, 7)]
    rows.append(_row("2026-04-05", "21", category="Cat 6"))
    with localcontext() as ctx:
        ctx.prec = 3
        report = analyze_statements([_entry("a", rows, currency="RUB")])
    rub, usd = report["by_currency"]
    assert rub["currency"] == "RUB" and rub["count"] == 9
    assert rub["inflow"] == "1000000000000000000000000000000.00"
    assert rub["outflow"] == "42" and rub["net"] == "999999999999999999999999999958.00"
    assert rub["trend_unit"] == "month"
    assert [r["period"] for r in rub["trend"]] == ["2026-01", "2026-04"]
    assert rub["peak_outflow"] == {"period": "2026-01", "outflow": "21"}
    assert rub["top_categories"][0] == {"category": "Cat 6", "count": 2, "outflow": "27"}
    assert len(rub["top_categories"]) == 5
    assert [r["index"] for r in rub["largest_outflows"]] == [9, 8, 7, 6, 5]
    assert usd["currency"] == "USD" and usd["net"] == "-5.00"
    assert usd["trend_unit"] == "day" and usd["trend"][0]["period"] == "2026-01-01"
    assert "net" not in report and "outflow" not in report


def test_invalid_values_not_counted_as_money_unknown_currencies_stay_per_file():
    report = analyze_statements([
        _entry("first", [_row(amount=None, side=None), _row(amount="NaN"), _row(amount="1E9999999"),
                         _row(amount="1E-9999999"), _row(day="2026-02-31"), _row(amount="3", side="unknown")]),
        _entry("second", [_row("2026-04-01", "0.50", "inflow")]),
    ])
    first, second = report["by_currency"]
    assert first["currency"] is second["currency"] is None
    assert first["source_job_id"] == "first" and second["source_job_id"] == "second"
    assert first["net"] == "-10.00" and first["trend"] == [] and first["peak_outflow"] is None
    assert second["net"] == "0.50" and second["largest_outflows"] == []
    quality = report["quality"]
    assert quality["invalid_amount_count"] == 4 and quality["unknown_direction_count"] == 2
    assert quality["excluded_amount_count"] == 5  # bad amount and direction on the same row count once
    assert quality["invalid_date_count"] == 1 and quality["unknown_currency_count"] == 7
    assert {"incomplete_scope", "unknown_currency", "invalid_dates", "excluded_amounts"} <= _codes(report)


def test_same_account_period_overlap_warns_but_never_drops_similar_operations():
    a = _entry("a", [_row("2026-01-02", account="001")], owner="001",
               period_start="2026-01-01", period_end="2026-01-31", currency="RUB")
    b = _entry("b", [_row("2026-01-31", account="001")], owner="001", currency="RUB")
    c = _entry("c", [_row("2026-01-31", account="001")], owner="001", currency="RUB")
    report = analyze_statements([a, b, c])
    assert report["count"] == 3 and report["by_currency"][0]["outflow"] == "30.00"
    assert _codes(report) == {"overlapping_periods"}
    assert report["warnings"][0]["job_ids"] == ["a", "b", "c"]
    assert not analyze_statements([a, _entry("d", [_row("2026-02-01")], owner="001", currency="RUB")])["warnings"]


@pytest.mark.parametrize("fmt", ["one_c", "csv"])
def test_same_source_can_only_count_separately_for_proven_distinct_accounts(fmt):
    def scoped(name, owner, **values):
        return _entry(name, [_row(**values)], owner=owner, sha="same", currency="RUB", fmt=fmt)
    def row_fields(owner):
        return {"payer_account": owner, "payee_account": "100"} if fmt == "one_c" else {"account": owner}
    a = scoped("a", "001", **row_fields("001"))
    b = scoped("b", "002", **row_fields("002"))
    ambiguous = scoped("ambiguous", "003")
    repeated = scoped("repeat", "002", **row_fields("002"))
    out = analyze_statements([a, b, ambiguous, repeated])
    assert out["included_count"] == 2 and out["count"] == 2
    assert [j["duplicate_of"] for j in out["jobs"]] == [None, None, "a", "b"]
    assert _codes(out) == {"duplicate_source", "multiple_accounts"}
    assert analyze_statements([ambiguous, a])["included_count"] == 1
    assert analyze_statements([a, _entry("new", [_row()], doc="a")])["included_count"] == 1


def test_empty_result_warns_instead_of_fabricating_totals():
    report = analyze_statements([_entry("empty", [])])
    assert report["count"] == 0 and not report["by_currency"]
    assert report["date_from"] is None and _codes(report) == {"empty_result"}


def test_analytics_api_uses_selected_version_and_corrections_without_mutating_results(tmp_path):
    with TestClient(create_app(tmp_path / "db.sqlite", tmp_path / "sources")) as c:
        data = b"date,amount,currency,purpose\n2026-01-03,-3.45,RUB,Tea\n"
        ids = [c.post("/api/documents", files={"file": (f"{i}.csv", data)}).json()["job_id"] for i in range(2)]
        url = "/api/jobs/" + ids[1]
        previous = c.get(url + "/result").json()
        for name, value in [("category", "Продукты"), ("amount", "1.25"), ("posting_date", "2026-02-01")]:
            result = c.post(url + "/corrections", json={"transaction_index": 0, "field": name,
                            "value": value, "reason": "Тест", "author": "QA"})
            assert result.status_code == 201, result.text
        original = c.post("/api/analytics", json={"job_ids": ids}).json()
        assert original["by_currency"][0]["net"] == "-3.45"
        report = c.post("/api/analytics", json={"job_ids": ids[::-1] + [ids[1]]}).json()
        assert report["requested_count"] == 3 and report["included_count"] == 1 and report["count"] == 1
        assert report["quality"]["corrected_count"] == 1
        assert report["jobs"][1]["by_currency"] == [] and report["jobs"][1]["duplicate_of"] == ids[1]
        assert report["date_from"] == report["date_to"] == "2026-02-01"
        assert report["jobs"][0]["by_currency"][0]["net"] == "-1.25"
        assert report["by_currency"][0]["top_categories"] == [
            {"category": "Продукты", "count": 1, "outflow": "1.25"}]
        assert c.get(url + "/result").json() == previous
        assert c.post("/api/analytics", json={"job_ids": ids + ["missing"]}).status_code == 404
        for bad in ([], ids * 11, [None], [1]):
            assert c.post("/api/analytics", json={"job_ids": bad}).status_code == 422
        assert c.post("/api/analytics", json={"job_ids": [ids[0]] * 20}).status_code == 200


def _legacy_rules():
    from bankstat.categorize import DEFAULT_RULES, validate_rules
    rules = validate_rules(DEFAULT_RULES)
    rules[1]["keywords"] = ["налог", "ндфл", "ндс", "уфк", "фнс", "страховые взносы", "енп", "единый налоговый"]
    return rules


def test_vat_fix_applies_to_new_runs_only_and_flags_uncorrected_old_labels(tmp_path, monkeypatch):
    db, sources = tmp_path / "db.sqlite", tmp_path / "sources"
    # Create an old result through the real upload route, before restarting with new defaults.
    with monkeypatch.context() as legacy:
        legacy.setattr("bankstat.service.DEFAULT_RULES", _legacy_rules())
        with TestClient(create_app(db, sources)) as client:
            data = ("date,amount,currency,purpose\n"
                    "2026-03-01,-100,RUB,Аренда офиса без НДС\n"
                    "2026-03-02,-100,RUB,Аренда. НДС не облагается\n"
                    "2026-03-03,-20,RUB,Уплата НДС в бюджет\n"
                    "2026-03-04,-10,RUB,Аренда в том числе НДС 2 руб.\n").encode()
            original = client.post("/api/documents", files={"file": ("sample.csv", data)}).json()["job_id"]
            url = "/api/jobs/" + original
            previous = client.get(url + "/result").json()
            correction = {"transaction_index": 0, "field": "category", "value": "Офис", "reason": "Тест", "author": "QA"}
            assert client.post(url + "/corrections", json=correction).status_code == 201
    with TestClient(create_app(db, sources)) as client:
        rules = client.get("/api/category-rules").json()
        assert len(rules["versions"]) == 2 and rules["active"]["version"] == 2
        assert rules["versions"][0]["rules"] == _legacy_rules()
        assert client.get(url + "/result").json() == previous
        old = client.post("/api/analytics", json={"job_ids": [original]}).json()
        assert old["quality"]["corrected_count"] == 1
        assert "vat_category_review" in _codes(old)
        currency = old["by_currency"][0]
        assert "НДС" in currency["insights"][0]
        assert currency["top_categories"][1]["category"] == "Офис"
        rerun = client.post(url + "/rerun").json()["job_id"]
        report = client.post("/api/analytics", json={"job_ids": [rerun]}).json()
        assert "vat_category_review" not in _codes(report)
        top = report["by_currency"][0]["top_categories"]
        assert [(r["category"], r["count"]) for r in top] == [("Аренда", 3), ("Налоги и взносы", 1)]
        assert report["by_currency"][0]["net"] == currency["net"]
        # Reactivating the old version on purpose must survive a restart.
        old_id = rules["versions"][0]["id"]
        assert client.post(f"/api/category-rules/{old_id}/activate").status_code == 200
    with TestClient(create_app(db, sources)) as client:
        rules = client.get("/api/category-rules").json()
        assert len(rules["versions"]) == 2 and rules["active"]["id"] == old_id


@pytest.mark.parametrize("origin", ["user", "builtin"])
def test_no_migration_of_custom_or_nonidentical_rules(tmp_path, origin):
    from bankstat.repository import Repository
    db = tmp_path / "db.sqlite"
    rules = _legacy_rules()
    if origin == "builtin":
        rules[-1]["keywords"].append("особое правило")
    saved = Repository(db).create_rule_set(rules, origin=origin)
    with TestClient(create_app(db, tmp_path / "sources")) as c:
        state = c.get("/api/category-rules").json()
        assert state["active"] == saved and state["versions"] == [saved]


def test_vat_warning_is_removed_after_manual_confirmation():
    row = _row(category="Налоги и взносы", currency="RUB")
    row["fields"]["category"].update(raw="ндс", transformations=["category_rule:2@v1", "manual_correction"])
    assert "vat_category_review" not in _codes(analyze_statements([_entry("a", [row])]))
