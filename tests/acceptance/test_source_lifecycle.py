"""Stored-source access and selective deletion through the public API."""

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from bankstat.api import create_app


ROOT = Path(__file__).resolve().parents[2]


def upload(client, filename="csv_standard.csv", **data):
    payload = (ROOT / "samples" / filename).read_bytes()
    response = client.post("/api/documents", files={"file": (filename, payload)}, data=data)
    assert response.status_code == 201
    return response.json(), payload


def test_source_access_by_id_and_deleted_resources_return_404(tmp_path):
    with TestClient(create_app(tmp_path / "store.sqlite3", tmp_path / "sources")) as client:
        saved, payload = upload(client)
        document_id, job_id = saved["document_id"], saved["job_id"]
        source = client.get(f"/api/documents/{document_id}/source")
        assert source.status_code == 200
        assert source.content == payload
        assert source.headers["x-content-type-options"] == "nosniff"
        assert client.get("/api/documents/missing/source").status_code == 404

        deleted = client.delete(f"/api/documents/{document_id}")
        assert deleted.status_code == 200
        assert deleted.json()["deleted_document_id"] == document_id
        assert client.get(f"/api/documents/{document_id}/source").status_code == 404
        assert client.delete(f"/api/documents/{document_id}").status_code == 404
        for suffix in ("", "/result", "/transactions", "/corrections", "/export"):
            assert client.get(f"/api/jobs/{job_id}{suffix}").status_code == 404
        assert not list((tmp_path / "sources").iterdir())


def test_delete_is_selective_and_keeps_template_versions(tmp_path):
    db = tmp_path / "store.sqlite3"
    with TestClient(create_app(db, tmp_path / "sources")) as client:
        template = client.post("/api/templates", json={"name": "A"}).json()
        version = client.post(f"/api/templates/{template['id']}/versions", json={
            "format": "csv", "config": {}, "matcher": {}}).json()
        first, _ = upload(client, template_version_id=version["id"])
        second, payload = upload(client, template_version_id=version["id"])
        correction = client.post(f"/api/jobs/{first['job_id']}/corrections", json={
            "transaction_index": 0, "field": "purpose", "value": "ok",
            "reason": "review", "author": "local-user"})
        assert correction.status_code == 201

        assert client.delete(f"/api/documents/{first['document_id']}").status_code == 200
        assert client.get(f"/api/documents/{second['document_id']}/source").content == payload
        assert client.get(f"/api/jobs/{second['job_id']}").status_code == 200
        assert client.get(f"/api/template-versions/{version['id']}").status_code == 200
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM corrections").fetchone()[0] == 0
        assert connection.execute("SELECT document_id, job_count FROM deletion_events").fetchall() == [
            (first["document_id"], 1)]


def test_source_path_cannot_escape_storage_and_client_path_is_ignored(tmp_path):
    db = tmp_path / "store.sqlite3"
    private = tmp_path / "private.txt"
    private.write_text("private content", encoding="utf-8")
    with TestClient(create_app(db, tmp_path / "sources")) as client:
        saved, payload = upload(client)
        source_url = f"/api/documents/{saved['document_id']}/source"
        assert client.get(source_url, params={"path": str(private)}).content == payload
        with sqlite3.connect(db) as connection:
            connection.execute("UPDATE documents SET source_path=? WHERE id=?", (str(private), saved["document_id"]))
        assert client.get(source_url).status_code == 404
        assert client.delete(f"/api/documents/{saved['document_id']}").status_code == 404
        assert private.read_text(encoding="utf-8") == "private content"


def test_failed_file_unlink_preserves_document_jobs_and_source(tmp_path, monkeypatch):
    db = tmp_path / "store.sqlite3"
    source_dir = tmp_path / "sources"
    with TestClient(create_app(db, source_dir), raise_server_exceptions=False) as client:
        saved, payload = upload(client)
        document_id, job_id = saved["document_id"], saved["job_id"]
        with sqlite3.connect(db) as connection:
            source_path = Path(connection.execute(
                "SELECT source_path FROM documents WHERE id = ?", (document_id,)).fetchone()[0])
        original_unlink = Path.unlink

        def denied_unlink(path, *args, **kwargs):
            if path == source_path or path.suffix == ".deleting":
                raise PermissionError("locked source")
            return original_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", denied_unlink)
        assert client.delete(f"/api/documents/{document_id}").status_code == 500
        assert client.get(f"/api/documents/{document_id}/source").content == payload
        assert client.get(f"/api/jobs/{job_id}/result").status_code == 200
        assert list(source_dir.iterdir()) == [source_path]
        with sqlite3.connect(db) as connection:
            assert connection.execute("SELECT COUNT(*) FROM deletion_events").fetchone()[0] == 0


def test_ui_exposes_source_preview_and_explicit_delete_confirmation(tmp_path):
    with TestClient(create_app(tmp_path / "store.sqlite3", tmp_path / "sources")) as client:
        page = client.get("/").text
        script = client.get("/web/app.js").text
        assert 'id="source-panel"' in page
        assert 'id="delete-document"' in page
        assert "#page=" in script
        assert "window.confirm(" in script
