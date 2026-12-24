import json

from fastapi.testclient import TestClient

from bankstat.api import create_app


SAMPLE_A = b"When;Value;Memo\n2026-01-01;12.50;First\n"
SAMPLE_B = b"When;Value;Memo\n2026-01-02;13.75;Second\n"
CONFIG = {"delimiter": ";", "header_row": 1,
          "column_map": {"posting_date": "When", "amount": "Value", "purpose": "Memo"}}
MATCHER = {"headers": ["When", "Value", "Memo"]}


def client_for(tmp_path):
    return TestClient(create_app(tmp_path / "data.sqlite3", tmp_path / "sources"))


def create_version(client, name="Bank", config=CONFIG):
    template = client.post("/api/templates", json={"name": name}).json()
    response = client.post(f"/api/templates/{template['id']}/versions",
                           json={"format": "csv", "config": config, "matcher": MATCHER})
    assert response.status_code == 201, response.text
    return template, response.json()


def test_template_requires_two_distinct_samples_and_persists_versions(tmp_path):
    with client_for(tmp_path) as client:
        template, version = create_version(client)
        assert client.post(f"/api/template-versions/{version['id']}/activate").status_code == 409
        for data in (SAMPLE_A, SAMPLE_B):
            response = client.post(f"/api/template-versions/{version['id']}/test",
                                   files={"file": ("sample.csv", data)})
            assert response.status_code == 200, response.text
            assert response.json()["transactions_count"] == 1
        assert client.post(f"/api/template-versions/{version['id']}/activate").status_code == 200
        second = client.post(f"/api/templates/{template['id']}/versions",
                             json={"format": "csv", "config": CONFIG, "matcher": MATCHER}).json()
        assert second["version"] == 2
        assert not second["active"]
    with client_for(tmp_path) as client:
        versions = client.get(f"/api/templates/{template['id']}/versions").json()
        assert [(v["version"], v["active"]) for v in versions] == [(1, True), (2, False)]
        assert client.get(f"/api/template-versions/{version['id']}").json()["config"] == CONFIG


def test_transaction_pages_cover_long_statement_and_keep_global_indices(tmp_path):
    csv = ("date,amount,purpose\n" + "".join(
        f"2026-01-01,1.00,Operation {number}\n" for number in range(205))).encode()
    with client_for(tmp_path) as client:
        upload = client.post("/api/documents", files={"file": ("long.csv", csv, "text/csv")})
        assert upload.status_code == 201, upload.text
        job_id = upload.json()["job_id"]
        summary = client.get(f"/api/jobs/{job_id}/summary").json()
        assert summary["transactions_count"] == 205
        assert "transactions" not in summary
        pages = [client.get(f"/api/jobs/{job_id}/transactions?limit=100&offset={offset}").json()
                 for offset in (0, 100, 200)]
        assert [len(page["items"]) for page in pages] == [100, 100, 5]
        assert all(page["total"] == 205 for page in pages)
        correction = client.post(f"/api/jobs/{job_id}/corrections", json={
            "transaction_index": 100, "field": "purpose", "value": "Checked",
            "reason": "Compared with source", "author": "Local reviewer"})
        assert correction.status_code == 201, correction.text
        middle = client.get(f"/api/jobs/{job_id}/transactions?limit=100&offset=100").json()
        assert middle["items"][0]["fields"]["purpose"]["normalized"] == "Checked"
        assert middle["items"][0]["source"]["record"] == 102


def test_saved_direction_mapping_reused_after_restart(tmp_path):
    config = {"delimiter": ";", "column_map": {"posting_date": "Day", "amount": "Value",
                                                "direction": "Kind", "purpose": "Memo"},
              "direction_values": {"outflow": ["DB"], "inflow": ["CR"]},
              "unsigned_direction": "unknown"}
    samples = [f"Day;Value;Kind;Memo\n2026-01-0{day};12.50;DB;Sample {day}\n".encode()
               for day in (1, 2, 3)]
    with client_for(tmp_path) as client:
        template = client.post("/api/templates", json={"name": "Bank type CSV"}).json()
        created = client.post(f"/api/templates/{template['id']}/versions", json={
            "format": "csv", "config": config,
            "matcher": {"headers": ["Day", "Value", "Kind", "Memo"]}})
        assert created.status_code == 201, created.text
        version_id = created.json()["id"]
        for sample in samples[:2]:
            report = client.post(f"/api/template-versions/{version_id}/test",
                                 files={"file": ("sample.csv", sample)})
            assert report.json()["status"] == "ok"
        assert client.post(f"/api/template-versions/{version_id}/activate").status_code == 200
    with client_for(tmp_path) as client:
        upload = client.post("/api/documents", data={"template_version_id": version_id},
                             files={"file": ("next.csv", samples[2])})
        assert upload.status_code == 201, upload.text
        result = client.get(f"/api/jobs/{upload.json()['job_id']}/result").json()
        assert result["transactions"][0]["fields"]["direction"]["normalized"] == "outflow"
        assert result["transactions"][0]["fields"]["amount"]["normalized"] == "12.50"
        bad = client.post("/api/templates/preview", data={"format": "csv", "config": json.dumps({
            **config, "direction_values": {"inflow": ["DB"], "outflow": ["DB"]}})},
            files={"file": ("sample.csv", samples[2])})
        assert bad.status_code == 422


def test_auto_selection_idempotency_rerun_correction_and_export(tmp_path):
    with client_for(tmp_path) as client:
        _, version = create_version(client)
        for data in (SAMPLE_A, SAMPLE_B):
            client.post(f"/api/template-versions/{version['id']}/test",
                        files={"file": ("sample.csv", data)})
        client.post(f"/api/template-versions/{version['id']}/activate")
        headers = {"Idempotency-Key": "same-request"}
        first = client.post("/api/documents", files={"file": ("new.csv", SAMPLE_B)}, headers=headers)
        assert first.status_code == 201, first.text
        payload = first.json()
        assert payload["template_version_id"] == version["id"]
        repeated = client.post("/api/documents", files={"file": ("new.csv", SAMPLE_B)}, headers=headers)
        assert repeated.json()["job_id"] == payload["job_id"]
        changed = client.post("/api/documents", files={"file": ("new.csv", SAMPLE_A)}, headers=headers)
        assert changed.status_code == 409
        job_id = payload["job_id"]
        assert client.get(f"/api/jobs/{job_id}").json()["review_status"] == "pending"
        correction = client.post(f"/api/jobs/{job_id}/corrections", json={
            "transaction_index": 0, "field": "purpose", "value": "Corrected",
            "reason": "Checked source", "author": "Local reviewer"})
        assert correction.status_code == 201, correction.text
        assert correction.json()["old_value"] == "Second"
        assert client.get(f"/api/jobs/{job_id}/result").json()["transactions"][0]["fields"]["purpose"]["raw"] == "Second"
        page = client.get(f"/api/jobs/{job_id}/transactions?limit=1&offset=0").json()
        assert page["total"] == 1 and page["items"][0]["fields"]["purpose"]["normalized"] == "Corrected"
        assert "Corrected" in client.get(f"/api/jobs/{job_id}/export?format=csv").text
        assert client.post(f"/api/jobs/{job_id}/accept").status_code == 200
        rerun = client.post(f"/api/jobs/{job_id}/rerun")
        assert rerun.status_code == 201, rerun.text
        assert rerun.json()["job_id"] != job_id
        assert client.get(f"/api/jobs/{rerun.json()['job_id']}").json()["template_version_id"] == version["id"]


def test_draft_preview_and_invalid_declarative_config(tmp_path):
    with client_for(tmp_path) as client:
        response = client.post("/api/templates/preview", data={"format": "csv", "config": json.dumps(CONFIG)},
                               files={"file": ("sample.csv", SAMPLE_A)})
        assert response.status_code == 200 and response.json()["transactions_count"] == 1
        bad = client.post("/api/templates/preview", data={"format": "csv", "config": json.dumps({"execute": "x"})},
                          files={"file": ("sample.csv", SAMPLE_A)})
        assert bad.status_code == 422
        assert bad.json()["detail"]["code"] == "invalid_config"


def test_correction_validates_financial_value_and_preserves_source(tmp_path):
    with client_for(tmp_path) as client:
        job = client.post("/api/documents", files={"file": ("sample.csv",
            b"date,amount\n2026-01-01,12.50\n")}).json()["job_id"]
        bad = client.post(f"/api/jobs/{job}/corrections", json={
            "transaction_index": 0, "field": "amount", "value": "not money",
            "reason": "Source review", "author": "Local reviewer"})
        assert bad.status_code == 422
        good = client.post(f"/api/jobs/{job}/corrections", json={
            "transaction_index": 0, "field": "amount", "value": "13.75",
            "reason": "Source review", "author": "Local reviewer"})
        assert good.status_code == 201, good.text
        assert good.json()["old_value"] == "12.50"
        assert client.get(f"/api/jobs/{job}/result").json()["transactions"][0]["fields"]["amount"]["normalized"] == "12.50"
        assert client.get(f"/api/jobs/{job}/transactions").json()["items"][0]["fields"]["amount"]["normalized"] == "13.75"
        assert client.get(f"/api/jobs/{job}").json()["decode"]["encoding"] == "utf-8-sig"


def test_openapi_declares_workflow_errors_and_version_is_immutable(tmp_path):
    with client_for(tmp_path) as client:
        template, version = create_version(client)
        schema = client.get("/openapi.json").json()
        assert "409" in schema["paths"]["/api/template-versions/{version_id}/activate"]["post"]["responses"]
        assert "422" in schema["paths"]["/api/jobs/{job_id}/corrections"]["post"]["responses"]
        assert "schema_version" in schema["components"]["schemas"]["ResultResponse"]["properties"]
        assert client.patch(f"/api/template-versions/{version['id']}", json={"config": {}}).status_code == 405
        assert client.get(f"/api/templates/{template['id']}/versions").json()[0]["config"] == CONFIG


def test_detection_uses_active_custom_header_template(tmp_path):
    with client_for(tmp_path) as client:
        _, version = create_version(client)
        for data in (SAMPLE_A, SAMPLE_B):
            client.post(f"/api/template-versions/{version['id']}/test",
                        files={"file": ("sample.csv", data)})
        client.post(f"/api/template-versions/{version['id']}/activate")
        response = client.post("/api/detect", files={"file": ("next.csv", SAMPLE_B)})
        assert response.status_code == 200, response.text
        assert response.json()["selection"]["selected"] == version["id"]


def test_invalid_core_fields_do_not_count_as_activation_samples(tmp_path):
    with client_for(tmp_path) as client:
        _, version = create_version(client)
        for data in (b"When;Value;Memo\n2026-01-01;bad;First\n",
                     b"When;Value;Memo\n2026-01-02;bad;Second\n"):
            report = client.post(f"/api/template-versions/{version['id']}/test",
                                 files={"file": ("bad.csv", data)})
            assert report.status_code == 200
            assert report.json()["required_fields"]["amount"] is False
        assert client.post(f"/api/template-versions/{version['id']}/activate").status_code == 409


def test_template_amount_format_applies_to_preview_and_processing(tmp_path):
    config = {**CONFIG, "amount_format": {"decimal_separator": ",", "thousands_separator": "."}}
    sample = b"When;Value;Memo\n2026-01-01;1.234,56;First\n"
    with client_for(tmp_path) as client:
        _, version = create_version(client, config=config)
        preview = client.post("/api/templates/preview", data={"format": "csv", "config": json.dumps(config)},
                              files={"file": ("sample.csv", sample)})
        assert preview.status_code == 200, preview.text
        assert preview.json()["result"]["transactions"][0]["fields"]["amount"]["normalized"] == "1234.56"
        job = client.post("/api/documents", data={"template_version_id": version["id"]},
                          files={"file": ("sample.csv", sample)})
        assert job.status_code == 201, job.text
        result = client.get(f"/api/jobs/{job.json()['job_id']}/result").json()
        assert result["transactions"][0]["fields"]["amount"]["normalized"] == "1234.56"
        invalid = client.post("/api/templates/preview", data={"format": "csv", "config": json.dumps({
            **CONFIG, "amount_format": {"decimal_separator": ",", "thousands_separator": ","}})},
            files={"file": ("sample.csv", sample)})
        assert invalid.status_code == 422


def test_financial_corrections_cannot_conflict_with_transaction_or_total(tmp_path):
    with client_for(tmp_path) as client:
        job = client.post("/api/documents", files={"file": ("sample.csv",
            b"date;income;expense\n2026-01-01;12.50;\n")}).json()["job_id"]
        base = {"transaction_index": 0, "reason": "Source review", "author": "Local reviewer"}
        for field, value in (("income", "-100"), ("income", "100"),
                             ("amount", "100"), ("direction", "outflow")):
            response = client.post(f"/api/jobs/{job}/corrections", json={**base, "field": field, "value": value})
            assert response.status_code == 422, (field, response.text)
        assert client.get(f"/api/jobs/{job}/corrections").json() == []
        fields = client.get(f"/api/jobs/{job}/transactions").json()["items"][0]["fields"]
        assert fields["amount"]["normalized"] == fields["income"]["normalized"] == "12.50"
        assert fields["direction"]["normalized"] == "inflow"

        total_job = client.post("/api/documents", files={"file": ("total.csv",
            b"date;amount\n2026-01-01;12.50\nTotal;12.50\n")}).json()["job_id"]
        mismatch = client.post(f"/api/jobs/{total_job}/corrections", json={
            **base, "field": "amount", "value": "13.75"})
        assert mismatch.status_code == 422
        assert client.get(f"/api/jobs/{total_job}/result").json()["totals"]["amount"]["normalized"] == "12.50"


def test_openapi_declares_paged_transactions_and_export_formats(tmp_path):
    with client_for(tmp_path) as client:
        paths = client.get("/openapi.json").json()["paths"]
        page = paths["/api/jobs/{job_id}/transactions"]["get"]["responses"]["200"]
        assert page["content"]["application/json"]["schema"]
        export = paths["/api/jobs/{job_id}/export"]["get"]
        assert {"application/json", "text/csv"} <= set(export["responses"]["200"]["content"])
        assert set(export["parameters"][1]["schema"].get("enum", [])) == {"json", "csv", "1c"}
