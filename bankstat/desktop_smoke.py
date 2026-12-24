"""Самопроверка локального сервера из исходников и собранного EXE без открытия окна."""
import json
import os
from pathlib import Path
import platform
import secrets
import socket
import sys
import tempfile
import traceback
from urllib.error import HTTPError
from urllib.request import Request

from .desktop import DesktopServer, InstanceLock, activate_existing, configure_webview, local_client


def multipart(filename: str, content: bytes, fields: dict | None = None):
    boundary = "bankstat-" + secrets.token_hex(12)
    chunks = []
    for key, value in (fields or {}).items():
        chunks.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n').encode())
    chunks += [(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                'Content-Type: application/octet-stream\r\n\r\n').encode(),
               content, f"\r\n--{boundary}--\r\n".encode()]
    return b"".join(chunks), {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def self_test(report_path: Path | None = None) -> int:
    """Проверяет API во временной демобазе. Наличие WebView2 не заменяет проверку самого окна."""
    report = {"ok": False, "frozen": bool(getattr(sys, "frozen", False)),
              "python": sys.version.split()[0], "platform": platform.platform(),
              "native_ui_tested": False}
    try:
        webview = configure_webview()
        report["downloads_enabled"] = webview.settings["ALLOW_DOWNLOADS"]
        if os.name == "nt":
            from webview.platforms.winforms import _is_chromium
            report["webview2_available"] = bool(_is_chromium())
            assert report["webview2_available"], "WebView2 Runtime not found"
        with tempfile.TemporaryDirectory(prefix="bankstat-selftest-") as temporary:
            root = Path(temporary)
            lock, contender = InstanceLock(root), InstanceLock(root)
            assert lock.acquire()
            try:
                assert not contender.acquire(), "Duplicate instance acquired the lock"
                with DesktopServer(root / "demo", demo=True) as server:
                    lock.publish(server)
                    client = local_client()
                    with client.open(server.entry_url, timeout=10) as response:
                        assert b"/web/desktop.js" in response.read()
                    def get(path):
                        with client.open(server.url + path, timeout=10) as response:
                            return response.read()
                    def post_json(path, payload=None, *, upload=None, content=None):
                        if upload:
                            body, headers = multipart(upload, content)
                        else:
                            body = json.dumps(payload or {}).encode()
                            headers = {"Content-Type": "application/json"}
                        with client.open(Request(server.url + path, data=body, headers=headers), timeout=15) as response:
                            return json.loads(response.read())
                    info = json.loads(get("/desktop/info"))
                    assert info["pid"] == os.getpid() and len(info["jobs"]) == 4
                    for asset in ("app.js", "desktop.js", "style.css"):
                        assert get("/web/" + asset)
                    assert activate_existing(lock, True) and server.activation.is_set()
                    try:
                        local_client().open(server.url + "/desktop/info", timeout=3)
                        raise AssertionError("Unauthenticated request accepted")
                    except HTTPError as exc:
                        assert exc.code == 403
                    for suffix, headers in (("/?desktop_token=%D1%91", {}),
                                            ("/desktop/info", {"Cookie": "bankstat_desktop=\xff"})):
                        try:
                            local_client().open(Request(server.url + suffix, headers=headers), timeout=3)
                            raise AssertionError("Non-ASCII token accepted")
                        except HTTPError as exc:
                            assert exc.code == 403
                    results = []
                    for job in info["jobs"]:
                        result = json.loads(get(f"/api/jobs/{job['job_id']}/result"))
                        assert result["transactions"]
                        assert get(f"/api/jobs/{job['job_id']}/export?format=json")
                        assert get(f"/api/jobs/{job['job_id']}/export?format=csv")
                        assert get("/desktop/samples/" + job["file"])
                        results.append({"file": job["file"], "status": result["status"],
                                        "transactions": len(result["transactions"])})
                    good = next(j for j in info["jobs"] if j["file"] == "synthetic_success.txt")
                    exported = get(f"/api/jobs/{good['job_id']}/export?format=1c")
                    assert exported.startswith(b"1CClientBankExchange")
                    assert exported.decode("cp1251").count("КонецДокумента") == 3
                    summary = json.loads(get(f"/api/jobs/{good['job_id']}/categories"))
                    assert summary["categorized"] == 3
                    bad = next(j for j in info["jobs"] if j["file"] == "synthetic_error.csv")
                    assert bad["status"] != "ok"
                    try:
                        get(f"/api/jobs/{bad['job_id']}/export?format=1c")
                        raise AssertionError("Invalid example exported to 1C")
                    except HTTPError as exc:
                        assert exc.code == 409
                    templates = json.loads(get("/api/templates"))
                    bundled_keys = [row["builtin_key"] for row in templates]
                    assert "sber_payment_account_pdf" in bundled_keys
                    assert all(bundled_keys) and len(bundled_keys) == len(set(bundled_keys)), "Presets were auto-installed"
                    template = post_json("/api/templates", {"name": "Учебный CSV self-test"})
                    version = post_json(f"/api/templates/{template['id']}/versions", {
                        "format": "csv", "config": info["jobs"][1]["config"],
                        "matcher": {"headers": ["Дата записи", "Оборот", "Содержание"]}})
                    for filename in ("synthetic_new.csv", "synthetic_new_train2.csv"):
                        checked = post_json(f"/api/template-versions/{version['id']}/test", upload=filename,
                                            content=get("/desktop/samples/" + filename))
                        assert checked["status"] == "ok" and all(checked["required_fields"].values())
                    assert post_json(f"/api/template-versions/{version['id']}/activate")["active"]
                    holdout = get("/desktop/samples/synthetic_new_holdout.csv")
                    detected = post_json("/api/detect", upload="synthetic_new_holdout.csv", content=holdout)
                    assert detected["selection"]["selected"] == version["id"]
                    held_job = post_json("/api/documents", upload="synthetic_new_holdout.csv", content=holdout)
                    assert held_job["template_version_id"] == version["id"] and held_job["status"] == "ok"
                    held_result = json.loads(get(f"/api/jobs/{held_job['job_id']}/result"))
                    assert len(held_result["transactions"]) == 1
                    assert held_result["transactions"][0]["fields"]["amount"]["normalized"] == "85.20"
                    report["template_workflow"] = {"two_samples_tested": True, "activated": True,
                                                   "holdout_detected": True, "holdout_processed": True}
                    pdf = get("/desktop/samples/synthetic_table.pdf")
                    body, headers = multipart("synthetic_table.pdf", pdf, {"page": "1"})
                    with client.open(Request(server.url + "/api/pdf/page", data=body, headers=headers), timeout=15) as response:
                        assert response.read().startswith(b"\x89PNG\r\n\x1a\n")
                    csv = get("/desktop/samples/synthetic_new.csv")
                    body, headers = multipart("new.csv", csv, {"config": json.dumps(info["jobs"][1]["config"])})
                    with client.open(Request(server.url + "/api/documents", data=body, headers=headers), timeout=10) as response:
                        assert response.status == 201
                    report.update({"port": server.port, "single_instance": True, "activation": True,
                                   "jobs": results, "export_1c": True, "pdf_png": True,
                                   "upload": True, "categories": True})
                assert not server.thread.is_alive()
                with socket.socket() as probe:
                    probe.settimeout(1)
                    assert probe.connect_ex(("127.0.0.1", server.port)) != 0
                report["server_stopped"] = True
            finally:
                lock.release()
                contender.release()
            assert contender.acquire(), "Lock was not released"
            contender.release()
            report["ok"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    if report_path:
        report_path = report_path.resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if sys.stdout:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1
