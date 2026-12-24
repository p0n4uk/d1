"""Saved job history stays paginated, persistent and limited to public metadata."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.repository import Repository


HISTORY_FIELDS = {
    "id", "document_id", "filename", "format", "status", "review_status",
    "created_at", "template_version_id",
}
SAMPLE = b"date,amount,purpose\n2026-01-01,12.50,Private transaction text\n"


def client_for(tmp_path):
    return TestClient(create_app(tmp_path / "history.sqlite3", tmp_path / "sources"))


def upload(client, filename="history.csv", **data):
    response = client.post("/api/documents", files={"file": (filename, SAMPLE)}, data=data)
    assert response.status_code == 201, response.text
    return response.json()


def history(client, **params):
    response = client.get("/api/jobs", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_empty_history_and_page_boundaries(tmp_path):
    with client_for(tmp_path) as client:
        assert history(client) == {"total": 0, "limit": 20, "offset": 0, "items": []}
        for limit, offset in ((1, 0), (100, 7), (20, 10**25)):
            assert history(client, limit=limit, offset=offset) == {
                "total": 0, "limit": limit, "offset": offset, "items": [],
            }


@pytest.mark.parametrize("params", [
    {"limit": 0}, {"limit": 101}, {"limit": -1}, {"limit": "invalid"},
    {"offset": -1}, {"offset": "invalid"}, {"offset": "1.5"},
])
def test_history_rejects_invalid_query_parameters(tmp_path, params):
    with client_for(tmp_path) as client:
        response = client.get("/api/jobs", params=params)
        assert response.status_code == 422, response.text
        assert response.json()["detail"][0]["loc"][0] == "query"


def test_history_metadata_and_template_survive_restart(tmp_path):
    with client_for(tmp_path) as client:
        template = client.post("/api/templates", json={"name": "History template"}).json()
        version = client.post(f"/api/templates/{template['id']}/versions", json={
            "format": "csv", "config": {}, "matcher": {},
        })
        assert version.status_code == 201, version.text
        version_id = version.json()["id"]
        saved = upload(client, "История.csv", template_version_id=version_id)
        job = client.get(f"/api/jobs/{saved['job_id']}").json()
        expected = {
            "id": saved["job_id"], "document_id": saved["document_id"],
            "filename": "История.csv", "format": "csv", "status": job["status"],
            "review_status": "pending", "created_at": job["created_at"],
            "template_version_id": version_id,
        }
        assert history(client)["items"] == [expected]

    with client_for(tmp_path) as restarted:
        page = history(restarted)
        assert page == {"total": 1, "limit": 20, "offset": 0, "items": [expected]}
        assert set(page["items"][0]) == HISTORY_FIELDS
        assert restarted.get(f"/api/jobs/{saved['job_id']}/result").status_code == 200
        response = restarted.get("/api/jobs")
        for internal in ("source_path", "result_json", "decode_json", "sha256",
                         "Private transaction text", str(tmp_path)):
            assert internal not in response.text

    stored = Repository(tmp_path / "history.sqlite3").list_jobs(20, 0)
    assert stored == page  # The repository itself returns only the public fields.


def test_history_pages_are_stable_when_timestamps_match(tmp_path):
    with client_for(tmp_path) as client:
        ids = [upload(client, f"statement-{index}.csv")["job_id"] for index in range(5)]
        with sqlite3.connect(tmp_path / "history.sqlite3") as connection:
            connection.execute("UPDATE jobs SET created_at = '2026-01-01 00:00:00'")
            connection.execute("UPDATE jobs SET created_at = '2026-01-02 00:00:00' WHERE id = ?",
                               (ids[0],))
        offsets = (0, 2, 4, 6, 10**25)
        pages = [history(client, limit=2, offset=offset) for offset in offsets]
        assert [len(page["items"]) for page in pages] == [2, 2, 1, 0, 0]
        assert all(page["total"] == 5 and page["limit"] == 2 for page in pages)
        assert [page["offset"] for page in pages] == list(offsets)
        actual = [job["id"] for page in pages for job in page["items"]]
        assert actual == [ids[0], *sorted(ids[1:], reverse=True)]
        assert actual == [job["id"] for job in history(client, limit=100)["items"]]


def test_history_reflects_accept_rerun_and_document_deletion(tmp_path):
    with client_for(tmp_path) as client:
        kept = upload(client, "keep.csv")
        saved = upload(client, "delete.csv")
        job_id = saved["job_id"]
        assert client.post(f"/api/jobs/{job_id}/accept").status_code == 200
        rerun = client.post(f"/api/jobs/{job_id}/rerun")
        assert rerun.status_code == 201, rerun.text
        new_id = rerun.json()["job_id"]
        page = history(client)
        assert page["total"] == 3
        jobs = {item["id"]: item for item in page["items"]}
        assert jobs[job_id]["review_status"] == "accepted"
        assert jobs[new_id]["review_status"] == "pending"
        assert jobs[new_id]["filename"] == "delete.csv"
        remaining = [item for item in page["items"]
                     if item["document_id"] != saved["document_id"]]

        deleted = client.delete(f"/api/documents/{saved['document_id']}")
        assert deleted.status_code == 200, deleted.text
        after = history(client)
        assert after["total"] == len(remaining)
        assert after["items"] == remaining
        assert client.get(f"/api/jobs/{job_id}").status_code == 404
        assert client.get(f"/api/jobs/{kept['job_id']}").status_code == 200

    with client_for(tmp_path) as restarted:
        assert history(restarted) == after


def test_history_opens_legacy_database_without_manual_migration(tmp_path):
    database = tmp_path / "history.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE documents (
                id TEXT PRIMARY KEY, original_filename TEXT NOT NULL,
                source_path TEXT NOT NULL, sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL, format TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
                template_version_id TEXT, status TEXT NOT NULL,
                result_json TEXT NOT NULL, issues_json TEXT NOT NULL,
                accepted_at TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO documents (id, original_filename, source_path, sha256, size_bytes, format)
                VALUES ('legacy-document', 'old.csv', 'private/source.csv', 'private-hash', 17, 'csv');
            INSERT INTO jobs (id, document_id, status, result_json, issues_json, created_at)
                VALUES ('legacy-job', 'legacy-document', 'partial', 'not decoded by history', '[]',
                        '2025-01-01 00:00:00');
        """)
    with client_for(tmp_path) as client:
        assert history(client)["items"] == [{
            "id": "legacy-job", "document_id": "legacy-document", "filename": "old.csv",
            "format": "csv", "status": "partial", "review_status": "pending",
            "created_at": "2025-01-01 00:00:00", "template_version_id": None,
        }]
