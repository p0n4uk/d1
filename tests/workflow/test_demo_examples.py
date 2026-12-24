"""Воспроизводимость показа: проверяем теми же маршрутами, что и в настольном окне."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import sqlite3

from fastapi.testclient import TestClient

from bankstat import demo_examples as proof
from bankstat.api import create_app

URL = "/api/examples/pdf"


def client_for(tmp_path):
    return TestClient(create_app(tmp_path / "proof.sqlite3", tmp_path / "sources", demo=True))


def run(client, *steps):
    for step in steps:
        response = client.post(f"{URL}/{step}")
        assert response.status_code == 200, response.text
    return response.json()


def test_reading_does_not_save_or_import_examples(tmp_path):
    with client_for(tmp_path) as client:
        before = client.get("/api/templates").json()
        state = client.get(URL).json()
        assert not state["active"] and not state["version_id"] and not state["job_id"]
        assert len({sample["sha256"] for sample in state["samples"].values()}) == 3
        for key in ("a", "b", "c"):
            for page in [1, 2]:
                response = client.get(f"{URL}/{key}/page/{page}")
                assert response.status_code == 200 and response.content.startswith(b"\x89PNG")
        assert client.get(URL + "/a/page/3").status_code == 404
        assert client.get(URL + "/other/page/1").status_code == 404
        assert client.get("/api/templates").json() == before
        assert client.get("/api/jobs").json()["total"] == 0


def test_duplicate_a_cannot_unlock_and_only_c_is_saved_after_restart(tmp_path):
    with client_for(tmp_path) as client:
        count = len(client.get("/api/templates").json())
        assert client.post(URL + "/unknown").status_code == 404
        for step in ("b", "activate", "c"):
            assert client.post(f"{URL}/{step}").status_code == 409
        first = run(client, "a", "a")
        assert first["samples"]["a"]["summary"]["closing"] == "21850.00"
        assert not first["active"] and first["version"] == 1
        assert client.post(URL + "/activate").status_code == 409
        assert client.post(f"/api/template-versions/{first['version_id']}/activate").status_code == 409
        second = run(client, "b")
        assert second["samples"]["b"]["summary"]["closing"] == "36130.00"
        assert client.post(URL + "/c").status_code == 409
        before = run(client, "activate", "activate")
        assert before["active"] and first["version_id"] == before["version_id"]
        assert len(client.get("/api/templates").json()) == count + 1
        assert client.get("/api/jobs").json()["total"] == 0

    with client_for(tmp_path) as restarted:
        current = restarted.get(URL).json()
        assert current["active"] and current["version_id"] == before["version_id"]
        after = run(restarted, "c")
        assert not after["reused"]
        assert after["samples"]["c"]["summary"] == {
            "count": 3, "opening": "36130.00", "income": "24800.00", "expense": "4575.25", "closing": "56354.75",
        }
        job_url = "/api/jobs/" + after["job_id"]
        job = restarted.get(job_url).json()
        assert job["template_version_id"] == before["version_id"] and job["filename"] == "C.pdf"
        assert job["decode"]["request"] == {"sha256": proof.CHECKSUMS["c"], "config": {}, "version": None, "account": None}
        result = restarted.get(job_url + "/result").json()
        assert {"running_balance_ok", "balance_ok", "turnover_ok"} <= {i["code"] for i in result["issues"]}
        rows = result["transactions"]
        assert [r["fields"]["amount"]["normalized"] for r in rows] == ["24800.00", "4500.00", "75.25"]
        assert rows[0]["fields"]["document_date"]["normalized"] == "2026-06-03"
        assert rows[0]["fields"]["posting_date"]["normalized"] == "2026-06-04"
        assert rows[2]["source"]["page"] == 2 and rows[2]["fields"]["amount"]["source"]["coordinates"]
        check = restarted.get(job_url + "/export/1c-check").json()
        assert check["ready"] and not check["requires_confirmation"]
        exported = restarted.get(job_url + "/export?format=1c").content.decode("cp1251")
        assert exported.count("СекцияДокумент=") == 3 and "Номер=603" in exported and "Сумма=75.25" in exported
        assert "Дата=03.06.2026" in exported and "ДатаПоступило=04.06.2026" in exported
        assert run(restarted, "c")["reused"]

    with client_for(tmp_path) as again:
        assert again.get(URL).json()["job_id"] == after["job_id"]
        assert run(again, "a", "b", "activate", "c")["job_id"] == after["job_id"]
        assert again.get("/api/jobs").json()["total"] == 1
        with sqlite3.connect(tmp_path / "proof.sqlite3") as db:
            rows = db.execute("SELECT sha256 FROM template_tests WHERE version_id=?", (first["version_id"],))
            assert {row[0] for row in rows} == {proof.CHECKSUMS["a"], proof.CHECKSUMS["b"]}
        assert again.delete("/api/documents/" + job["document_id"]).status_code == 200
        assert not again.get(URL).json()["job_id"]
        assert run(again, "c")["job_id"] != after["job_id"]
        assert again.get("/api/jobs").json()["total"] == 1


def test_unassisted_upload_of_renamed_c_selects_template(tmp_path):
    with client_for(tmp_path) as client:
        data = proof._sample("c")
        files = {"file": ("Чужое имя.pdf", data, "application/pdf")}
        assert client.post("/api/detect", files=files).json()["selection"]["selected"] is None
        active = run(client, "a", "b", "activate")
    with client_for(tmp_path) as client:
        selection = client.post("/api/detect", files=files).json()["selection"]
        assert selection["selected"] == active["version_id"] and selection["reason"] == "confident_match"
        job = client.post("/api/documents", files=files).json()
        assert job["template_version_id"] == active["version_id"] and job["status"] == "ok"
        auto = client.get("/api/jobs/" + job["job_id"]).json()["applied_template"]
        assert auto["automatic"] is True and auto["version"] == 1 and "Маяк" in auto["name"]

        # Одна и та же версия может быть выбрана автоматически или самим пользователем.
        # Нельзя приписывать алгоритму результат выбора из раскрывающегося списка.
        manual = client.post("/api/documents", files=files, data={"template_version_id": active["version_id"]})
        assert manual.status_code == 201
        details = client.get("/api/jobs/" + manual.json()["job_id"]).json()
        assert details["applied_template"] == {**auto, "automatic": False}


def add_similar_version(client, template_id):
    template_url = f"/api/templates/{template_id}/versions"
    version = client.post(template_url, json={"format": "pdf", "config": proof.CONFIG, "matcher": proof.MATCHER}).json()
    url = f"/api/template-versions/{version['id']}"
    for key in ("a", "b"):
        response = client.post(url + "/test", files={"file": (f"{key}.pdf", proof._sample(key))})
        assert response.json()["status"] == "ok"
    assert client.post(url + "/activate").status_code == 200
    return version["id"]


def test_same_name_and_ambiguous_match_never_silently_overwrite(tmp_path):
    with client_for(tmp_path) as client:
        custom = client.post("/api/templates", json={"name": proof.TITLE}).json()
        own = add_similar_version(client, custom["id"])
        training = run(client, "a", "b", "activate")
        assert training["template_id"] != custom["id"]
        assert client.post(URL + "/c").json()["detail"]["code"] == "sample_no_match"
        assert client.get(f"/api/template-versions/{own}").json()["active"]
        assert client.get("/api/jobs").json()["total"] == 0


def test_newer_active_version_is_not_replaced(tmp_path):
    with client_for(tmp_path) as client:
        active = run(client, "a", "b", "activate")
        newer = add_similar_version(client, active["template_id"])
        assert client.post(URL + "/activate").json()["detail"]["code"] == "version_changed"
        assert client.get(f"/api/template-versions/{newer}").json()["active"]
        assert client.post(URL + "/c").status_code == 409


def test_concurrent_clicks_create_one_training_version_and_one_job(tmp_path):
    with client_for(tmp_path) as client, ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(lambda key: run(client, key), ["a", "a"])
        assert a["version_id"] == b["version_id"]
        run(client, "b", "activate")
        c, d = pool.map(lambda key: run(client, key), ["c", "c"])
        assert c["job_id"] == d["job_id"] and (c["reused"] != d["reused"])
        assert client.get("/api/jobs").json()["total"] == 1


def test_incomplete_or_corrupt_bundle_does_not_break_startup(tmp_path, monkeypatch):
    proof.write_proof_examples(tmp_path)
    folder = tmp_path / proof.FOLDER
    for key, expected in proof.CHECKSUMS.items():
        assert sha256((folder / f"{key.upper()}.pdf").read_bytes()).hexdigest() == expected
    monkeypatch.setattr(proof, "_sample_directory", lambda: folder)
    (folder / "A.pdf").write_bytes(b"Changed")
    with client_for(tmp_path) as client:
        assert client.get("/").status_code == 200
        assert client.post(URL + "/a").json()["detail"]["code"] == "sample_missing"
        assert client.get("/api/jobs").json()["total"] == 0
        assert client.get(URL).json()["version_id"] is None
        assert client.get(f"{URL}/a/page/1").status_code == 409

