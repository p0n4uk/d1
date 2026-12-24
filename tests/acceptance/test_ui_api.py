"""Browser-facing workflow through the public HTTP API and served assets."""

from pathlib import Path

from fastapi.testclient import TestClient

from bankstat.api import create_app


ROOT = Path(__file__).resolve().parents[2]


def send(client, route, filename, **data):
    return client.post(route, files={"file": (filename, (ROOT / "samples" / filename).read_bytes())}, data=data)


def test_local_ui_and_full_template_review_flow(tmp_path):
    with TestClient(create_app(tmp_path / "store.sqlite3", tmp_path / "sources")) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Настройка без кода" in page.text
        assert 'id="decimal-separator"' in page.text
        assert 'id="correction-area"' in page.text
        script = client.get("/web/app.js")
        assert script.status_code == 200
        assert "?account=${encodeURIComponent(account)}" in script.text

        template = client.post("/api/templates", json={"name": "Тестовая форма"}).json()
        version_response = client.post(f"/api/templates/{template['id']}/versions", json={
            "format": "csv", "config": {"delimiter": ";", "amount_format": {
                "decimal_separator": ".", "thousands_separator": ","}},
            "matcher": {"headers": ["Date", "Amount", "Purpose", "Account"]}})
        assert version_response.status_code == 201
        version = version_response.json()
        for filename in ("csv_standard.csv", "csv_standard_train2.csv"):
            report = send(client, f"/api/template-versions/{version['id']}/test", filename)
            assert report.status_code == 200
            assert report.json()["required_fields"] == {"posting_date": True, "amount": True}
        assert client.post(f"/api/template-versions/{version['id']}/activate").status_code == 200

        detected = send(client, "/api/detect", "csv_standard_holdout.csv").json()
        assert detected["selection"]["selected"] == version["id"]
        processed = send(client, "/api/documents?account=0001", "csv_standard_holdout.csv",
                         template_version_id=version["id"])
        assert processed.status_code == 201
        job_id = processed.json()["job_id"]
        result = client.get(f"/api/jobs/{job_id}/result").json()
        field = result["transactions"][0]["fields"]["amount"]
        assert field["raw"] == "-4.50"
        assert field["source"]["record"] is not None
        assert client.get(f"/api/jobs/{job_id}/transactions?limit=1000").json()["total"] == 1
        correction = client.post(f"/api/jobs/{job_id}/corrections", json={
            "transaction_index": 0, "field": "purpose", "value": "Проверено", "reason": "Ручная сверка", "author": "local-user"})
        assert correction.status_code == 201
        assert client.get(f"/api/jobs/{job_id}/transactions").json()["items"][0]["fields"]["purpose"]["normalized"] == "Проверено"
        assert client.post(f"/api/jobs/{job_id}/accept").json()["review_status"] == "accepted"
        assert "Проверено" in client.get(f"/api/jobs/{job_id}/export?format=csv").text


def test_unknown_structure_requires_manual_template_choice(tmp_path):
    with TestClient(create_app(tmp_path / "store.sqlite3", tmp_path / "sources")) as client:
        detected = send(client, "/api/detect", "unknown_structure.csv")
        assert detected.status_code == 200
        assert detected.json()["format"] == "csv"
        assert detected.json()["selection"]["selected"] is None
        empty = send(client, "/api/detect", "empty.csv")
        assert empty.status_code == 422
        damaged = send(client, "/api/detect", "damaged.csv")
        assert damaged.status_code == 200
        assert damaged.json()["format"] is None
