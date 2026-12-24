"""Desktop integration: data isolation, process ownership, localhost and assets."""
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from bankstat.desktop import DesktopServer, InstanceLock, activate_existing, data_root, local_client
from bankstat.demo import prepare_demo

ROOT = Path(__file__).resolve().parents[2]


def test_factory_import_does_not_create_cwd_database(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    result = subprocess.run([sys.executable, "-c", "from bankstat.api import create_app; assert callable(create_app)"],
                            cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".bankstat-data").exists()


def test_localappdata_is_independent_of_working_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.chdir(tmp_path)
    assert data_root() == tmp_path / "local" / "BankStat"


def test_os_lock_and_recovery_from_stale_metadata(tmp_path):
    first, second = InstanceLock(tmp_path), InstanceLock(tmp_path)
    first.metadata.write_text('{"url":"https://example.invalid","token":"never-send"}')
    assert not activate_existing(first, False)
    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()


def test_demo_is_idempotent_and_installs_only_bundled_templates(tmp_path):
    from bankstat.service import ProcessingService
    first = prepare_demo(tmp_path)
    second = prepare_demo(tmp_path)
    assert [j["job_id"] for j in first] == [j["job_id"] for j in second]
    service = ProcessingService(tmp_path / "bankstat.sqlite3", tmp_path / "sources")
    templates = service.repository.list_templates()
    expected_keys = {json.loads(path.read_text(encoding="utf-8"))["key"]
                     for path in (ROOT / "bankstat" / "builtin_templates").glob("*.json")}
    assert "sber_payment_account_pdf" in expected_keys
    assert {row["builtin_key"] for row in templates} == expected_keys
    assert len(templates) == len(expected_keys)
    for row in templates:
        versions = service.repository.list_versions(row["id"])
        assert len(versions) == 1 and versions[0]["origin"] == "builtin" and versions[0]["active"]
    assert [j["status"] for j in first] == ["ok", "ok", "ok", "partial"]
    assert not any("vypiska" in p.name for p in tmp_path.rglob("*"))


def test_session_origin_mode_and_port_shutdown(tmp_path):
    lock = InstanceLock(tmp_path)
    assert lock.acquire()
    try:
        with DesktopServer(tmp_path / "work") as server:
            lock.publish(server)
            with pytest.raises(HTTPError) as missing:
                local_client().open(server.url + "/desktop/info")
            assert missing.value.code == 403
            for suffix, headers in (("/?desktop_token=%D1%91", {}),
                                    ("/desktop/info", {"Cookie": "bankstat_desktop=\xff"})):
                with pytest.raises(HTTPError) as invalid:
                    local_client().open(Request(server.url + suffix, headers=headers))
                assert invalid.value.code == 403
            client = local_client()
            client.open(server.entry_url).close()
            info = json.loads(client.open(server.url + "/desktop/info").read())
            assert info["pid"] == os.getpid() and info["jobs"] == []
            with pytest.raises(HTTPError) as origin:
                client.open(Request(server.url + "/desktop/info", headers={"Origin": "https://example.invalid"}))
            assert origin.value.code == 403
            assert activate_existing(lock, False)
            with pytest.raises(RuntimeError, match="другой режим"):
                activate_existing(lock, True)
        assert not server.thread.is_alive()
    finally:
        lock.release()


def test_source_selftest(tmp_path):
    pytest.importorskip("webview")
    from bankstat.desktop_smoke import self_test
    report = tmp_path / "smoke.json"
    assert self_test(report) == 0, report.read_text(encoding="utf-8")
    result = json.loads(report.read_text(encoding="utf-8"))
    assert result["server_stopped"] and result["upload"] and result["pdf_png"]
    assert all(result["template_workflow"].values())


def test_openapi_stays_local_and_requires_desktop_session(tmp_path):
    with DesktopServer(tmp_path / "work") as server:
        protected = ("/docs", "/redoc", "/openapi.json", "/web/openapi.js", "/api/jobs")
        for path in protected:
            with pytest.raises(HTTPError) as denied:
                local_client().open(server.url + path)
            assert denied.value.code == 403
        client = local_client()
        home = client.open(server.entry_url).read().decode()
        assert 'id="desktop-openapi-link"' in home
        assert 'href="/docs" target="_blank"' not in home
        assert server.token not in home
        for path in ("/docs", "/redoc"):
            with client.open(server.url + path) as response:
                assert response.headers["Cache-Control"] == "no-store"
                assert "default-src 'self'" in response.headers["Content-Security-Policy"]
                html = response.read().decode()
            assert 'id="openapi-search"' in html
            assert 'src="/web/openapi.js"' in html
            assert "https://" not in html and "http://" not in html and server.token not in html
        script = client.open(server.url + "/web/openapi.js").read().decode()
        assert 'fetch("/openapi.json"' in script
        assert client.open(server.url + "/web/desktop-docs.css").status == 200
        schema = json.loads(client.open(server.url + "/openapi.json").read())
        assert "post" in schema["paths"]["/api/documents"]
        assert not any(path.startswith("/desktop/") for path in schema["paths"])
        assert server.token not in json.dumps(schema)
        for headers in ({"Origin": "https://example.invalid"}, {"Host": "example.invalid"}):
            with pytest.raises(HTTPError) as denied:
                client.open(Request(server.url + "/docs", headers=headers))
            assert denied.value.code == 403
