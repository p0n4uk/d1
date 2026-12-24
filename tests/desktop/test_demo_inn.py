"""Demo revision upgrades retain old jobs and remain repeatable."""

from bankstat.demo import CASES, fictional_1c, prepare_demo
from bankstat.service import ProcessingService


def test_demo_inn_revision_preserves_v1_jobs_and_reuses_v2_jobs(tmp_path):
    prefixes = tuple(key.encode("cp1251") for key in ("ПлательщикИНН=", "ПолучательИНН="))
    legacy = b"\r\n".join(line for line in fictional_1c().split(b"\r\n") if not line.startswith(prefixes))
    service = ProcessingService(tmp_path / "bankstat.sqlite3", tmp_path / "sources")
    case = CASES[0]
    old = service.process_upload(legacy, case["file"], config=case["config"],
                                 idempotency_key="desktop-demo-v1:" + case["file"])
    old_result = service.get_result(old["job_id"])
    first, second = prepare_demo(tmp_path), prepare_demo(tmp_path)
    assert len(first) == len(second) == 4
    assert [job["job_id"] for job in first] == [job["job_id"] for job in second]
    assert first[0]["job_id"] != old["job_id"]
    assert [job["status"] for job in first] == ["ok", "ok", "ok", "partial"]
    assert service.get_result(old["job_id"]) == old_result
    result = service.get_result(first[0]["job_id"])
    assert [(tx["fields"]["payer_inn"]["normalized"], tx["fields"]["payee_inn"]["normalized"])
            for tx in result["transactions"]] == [
        ("0000000025", "0000000018"), ("0000000018", "0000000032"), ("0000000018", "0000000040")]
