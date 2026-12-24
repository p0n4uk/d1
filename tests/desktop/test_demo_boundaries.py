"""Учебный мастер не должен добавлять шаблоны и задания в рабочую базу."""
import json
from urllib.error import HTTPError
from urllib.request import Request

import pytest
from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.desktop import DesktopServer, local_client


def test_browser_defaults_to_no_training_writes(tmp_path):
    with TestClient(create_app(tmp_path / "web.sqlite3", tmp_path / "sources")) as client:
        before = client.get("/api/templates").json()
        assert 'id="template-proof"' not in client.get("/").text
        assert client.get("/api/examples/pdf").status_code == 404
        for step in ("a", "b", "activate", "c"):
            assert client.post(f"/api/examples/pdf/{step}").status_code == 404
        assert client.get("/api/templates").json() == before
        assert client.get("/api/jobs").json()["total"] == 0


def test_desktop_work_profile_has_no_demo_routes(tmp_path):
    with DesktopServer(tmp_path / "work") as server:
        client = local_client()
        html = client.open(server.entry_url).read().decode()
        assert 'id="template-proof"' not in html and "template-proof.js" not in html
        assert 'id="reconciliation"' in html and 'id="batch-summary"' in html
        before = client.open(server.url + "/api/templates").read()
        for step in ("a", "b", "activate", "c"):
            with pytest.raises(HTTPError) as denied:
                client.open(Request(server.url + "/api/examples/pdf/" + step, data=b""))
            assert denied.value.code == 404
        assert client.open(server.url + "/api/templates").read() == before
        assert json.loads(client.open(server.url + "/api/jobs").read())["total"] == 0


def test_demo_restart_and_return_to_work(tmp_path):
    def open_demo(server):
        client = local_client()
        html = client.open(server.entry_url).read().decode()
        assert 'id="template-proof"' in html and "template-proof.js" in html
        return lambda step: json.loads(client.open(Request(
            server.url + "/api/examples/pdf/" + step, data=b""
        )).read())

    with DesktopServer(tmp_path / "demo", demo=True) as server:
        go = open_demo(server)
        go("a")
        go("b")
        previous = go("activate")
        assert previous["active"] and not previous["job_id"]
    with DesktopServer(tmp_path / "demo", demo=True) as server:
        result = open_demo(server)("c")
        assert result["job_id"] and result["version_id"] == previous["version_id"]
        assert result["samples"]["c"]["summary"]["closing"] == "56354.75"
    with DesktopServer(tmp_path / "work") as server:
        client = local_client()
        client.open(server.entry_url).close()
        assert json.loads(client.open(server.url + "/api/jobs").read())["total"] == 0
        assert "Маяк" not in client.open(server.url + "/api/templates").read().decode()
