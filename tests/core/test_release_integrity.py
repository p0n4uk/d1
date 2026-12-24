"""Retry and rerun keep their original input and extraction configuration."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import json
import sqlite3

import pytest

from bankstat.service import ProcessingError, ProcessingService


DATA = b"date;amount;purpose;direction\n2026-02-02;12.30;Source;inflow\n"


def activate_new_template(service):
    template = service.repository.create_template("New automatic template")
    version = service.create_version(template["id"], "csv", {"delimiter": ";"},
                                     {"headers": ["date", "amount", "purpose", "direction"]})
    for data in (DATA, DATA.replace(b"12.30", b"14.50")):
        assert service.test_version(version["id"], data, "bank.csv")["status"] == "ok"
    return service.activate_version(version["id"])


def test_retry_returns_original_job_after_active_template_changes(tmp_path):
    service = ProcessingService(tmp_path / "db.sqlite3", tmp_path / "sources")
    first = service.process_upload(DATA, "bank.csv", idempotency_key="retry")
    assert first["template_version_id"] is None
    activate_new_template(service)
    assert service.process_upload(DATA, "bank.csv", idempotency_key="retry") == first
    with pytest.raises(ProcessingError) as caught:
        service.process_upload(DATA.replace(b"12.30", b"14.50"), "bank.csv", idempotency_key="retry")
    assert caught.value.code == "idempotency_conflict"


def test_rerun_does_not_automatically_switch_to_a_new_template(tmp_path):
    db, sources = tmp_path / "db.sqlite3", tmp_path / "sources"
    service = ProcessingService(db, sources)
    first = service.process_upload(DATA, "bank.csv")
    active = activate_new_template(service)
    restarted = ProcessingService(db, sources)
    rerun = restarted.rerun_job(first["job_id"])
    assert rerun["job_id"] != first["job_id"] and rerun["template_version_id"] is None
    assert restarted.get_result(rerun["job_id"]) == restarted.get_result(first["job_id"])
    assert restarted.process_upload(DATA, "new.csv")["template_version_id"] == active["id"]


def test_concurrent_retries_create_one_job_and_one_stored_source(tmp_path):
    service = ProcessingService(tmp_path / "db.sqlite3", tmp_path / "sources")
    barrier = Barrier(2)

    def upload(_):
        barrier.wait(timeout=10)
        return service.process_upload(DATA, "bank.csv", idempotency_key="simultaneous")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(upload, range(2)))
    assert results[0] == results[1]
    assert len(list((tmp_path / "sources").iterdir())) == 1
    with sqlite3.connect(tmp_path / "db.sqlite3") as connection:
        assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1


def test_retry_of_legacy_job_without_request_snapshot_still_works(tmp_path):
    service = ProcessingService(tmp_path / "db.sqlite3", tmp_path / "sources")
    first = service.process_upload(DATA, "bank.csv", idempotency_key="old")
    with sqlite3.connect(tmp_path / "db.sqlite3") as connection:
        decode = json.loads(connection.execute("SELECT decode_json FROM jobs WHERE id=?", (first["job_id"],)).fetchone()[0])
        del decode["request"]
        connection.execute("UPDATE jobs SET decode_json=? WHERE id=?", (json.dumps(decode), first["job_id"]))
    assert service.process_upload(DATA, "bank.csv", idempotency_key="old") == first
