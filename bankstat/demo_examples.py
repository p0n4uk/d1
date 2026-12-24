"""Учебный сценарий: проверка версии на A и B, независимый автоподбор для C.

Проверки, активацию и загрузку выполняет тот же сервис, что и при ручном
импорте. Простое открытие окна не создаёт версий и не меняет историю.
"""

import hashlib
from pathlib import Path
import sys
from threading import RLock

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response

from .extract_pdf import render_pdf_page
from .service import ProcessingError, ProcessingService
from .templates import validate_config

FOLDER = "Повторный шаблон"
ORIGIN = "example-pdf-m03-v1"
CHECKSUMS = {
    "a": "a73651f9e365b13ee70d9719516103be74d95d2e38fb874a0502b25371182740",
    "b": "09b60b8c7ec7cc7ff6034f335bce3da57040d98b64cc9bd92da7221903ff81f1",
    "c": "ef535cd3918145e4d7b3ab61a254a91c4a9ae59c431c408f7faaa5b6ae0e4298",
}
TITLE = "Маяк · учебная выписка (PDF)"
MATCHER = {"markers": ["МАЯК / УЧЕБНЫЙ БАНК", "Выписка по расчётному счёту", "BankStat / M-03"]}
COLUMN_MAP = {
    "posting_date": "Проведено", "document_date": "Дата документа", "document_number": "Номер",
    "purpose": "Назначение", "amount": "Сумма", "balance_after": "Остаток",
}
CONFIG = {
    "table_strategy": "manual", "table_bbox": [26, 219, 646, 293],
    "column_splits": [117, 226, 290, 433, 534],
    "column_map": COLUMN_MAP, "column_names": list(COLUMN_MAP.values()),
    "date_format": "%d.%m.%Y", "balance_order": "asc", "unsigned_direction": "unknown",
    "required_fields": ["document_date", "document_number", "purpose", "balance_after"],
    "metadata_regions": {
        "account": [26, 95, 200, 115], "currency": [200, 95, 332, 115],
        "period_start": [332, 95, 475, 115], "period_end": [475, 95, 646, 115],
        "opening_balance": [26, 150, 200, 173], "total_income": [200, 150, 332, 173],
        "total_expense": [332, 150, 475, 173], "closing_balance": [475, 150, 646, 173],
    },
}


def _sample_directory() -> Path:
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    return base / "demo" / FOLDER


def _sample(key: str) -> bytes:
    """Читаем только три комплектных файла. Подмена не должна стать учебным импортом."""
    if key not in CHECKSUMS:
        raise ProcessingError("sample_unknown", 404, "Такого учебного файла нет.")
    name = f"{key.upper()}.pdf"
    path = _sample_directory() / name
    try:
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 512_000:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == CHECKSUMS[key]:
                return data
    except OSError:
        pass
    raise ProcessingError("sample_missing", 409,
                          f"Не удалось проверить {name}. Восстановите папку «demo/{FOLDER}» из комплекта BankStat.")


def write_proof_examples(directory: Path) -> None:
    """Только для сборки. Образцы не генерируются и не меняются при старте EXE."""
    target = directory / FOLDER
    target.mkdir(parents=True, exist_ok=True)
    for key in CHECKSUMS:
        data = _sample(key)
        if target.resolve() != _sample_directory().resolve():
            (target / f"{key.upper()}.pdf").write_bytes(data)


def _summary(result: dict) -> dict:
    meta = result["metadata"]
    return {
        "count": len(result["transactions"]),
        "opening": meta["opening_balance"]["normalized"],
        "closing": meta["closing_balance"]["normalized"],
        "income": meta["total_income"]["normalized"],
        "expense": meta["total_expense"]["normalized"],
    }


def _verified(result: dict) -> None:
    codes = {issue["code"] for issue in result["issues"]}
    if result["status"] != "ok" or len(result["transactions"]) != 3 or not {
        "balance_ok", "turnover_ok", "running_balance_ok"
    }.issubset(codes):
        raise ProcessingError("sample_invalid", 409, "Не совпали итоги или число операций. Проверьте разметку.")


class _Proof:
    def __init__(self, service: ProcessingService):
        self.service = service
        self.repo = service.repository
        self.lock = RLock()

    def _version(self) -> dict | None:
        # Не используем поиск по имени: пользователь может дать своему шаблону то же название.
        return next((v for v in self.repo.list_versions() if v["origin"] == ORIGIN and
                     v["config"] == CONFIG and v["matcher"] == MATCHER and v["format"] == "pdf"), None)

    def _passed(self, version: dict | None) -> set[str]:
        if not version:
            return set()
        with self.repo._connect() as connection:
            rows = connection.execute(
                "SELECT sha256 FROM template_tests WHERE version_id=? AND status='ok'", (version["id"],)
            )
            hashes = {row[0] for row in rows}
        return {key for key in ("a", "b") if CHECKSUMS[key] in hashes}

    @staticmethod
    def _job_key(version: dict) -> str:
        return f"{ORIGIN}:{version['id']}:{CHECKSUMS['c']}"

    def snapshot(self) -> dict:
        version = self._version()
        passed = self._passed(version)
        samples = {}
        for key in ("a", "b"):
            summary = None
            if key in passed:
                result = self.service.preview_template(_sample(key), f"{key.upper()}.pdf", "pdf", CONFIG)["result"]
                _verified(result)
                summary = _summary(result)
            samples[key] = {"sha256": CHECKSUMS[key], "summary": summary}
        job = self.repo.get_job_by_key(self._job_key(version)) if version else None
        summary = None
        if job:
            saved = self.service.get_job(job["id"])
            original = saved["decode"]["request"]
            if (saved["sha256"] != CHECKSUMS["c"] or saved["template_version_id"] != version["id"]
                    or original["version"] or original["config"] or original["account"]):
                raise ProcessingError("sample_conflict", 409, "В истории найден другой результат. Автоподбор не подтверждён.")
            result = self.service.get_result(job["id"])
            _verified(result)
            summary = _summary(result)
        samples["c"] = {"sha256": CHECKSUMS["c"], "summary": summary}
        return {
            "name": TITLE,
            "template_id": version["template_id"] if version else None,
            "version_id": version["id"] if version else None,
            "version": version["version"] if version else None,
            "active": bool(version and version["active"]),
            "samples": samples,
            "job_id": job["id"] if job else None,
            "markers": MATCHER["markers"],
            "geometry": {key: CONFIG[key] for key in ("table_bbox", "column_splits", "metadata_regions")},
        }

    def run(self, step: str) -> dict:
        """Проверяем порядок на сервере, в том числе при повторном нажатии и перезапуске."""
        if step not in ("a", "b", "activate", "c"):
            raise ProcessingError("sample_unknown", 404, "Такого шага нет.")
        version = self._version()
        passed = self._passed(version)
        repeated = False
        if step == "a" or (step == "b" and "a" in passed):
            data = _sample(step)
            if not version:
                validate_config("pdf", CONFIG, MATCHER)
                template = self.repo.create_template(TITLE)
                version = self.repo.create_version(template["id"], "pdf", CONFIG, MATCHER, origin=ORIGIN)
            report = self.service.test_version(version["id"], data, f"{step.upper()}.pdf")
            _verified(report["result"])
        elif step == "activate" and len(passed) == 2:
            if not version["active"]:
                if self.repo.list_versions(version["template_id"], active=True):
                    raise ProcessingError("version_changed", 409,
                                          "Для этого шаблона действует другая версия. Верните учебную v1 в разделе шаблонов.")
                self.service.activate_version(version["id"])
        elif step == "c" and len(passed) == 2 and version["active"]:
            # Версию не подсказываем ни при определении формата, ни при обработке.
            # При повторной проверке подбор происходит заново, история не дублируется.
            data = _sample("c")
            selection = self.service.classify_upload(data, "C.pdf")["selection"]
            if selection["selected"] != version["id"]:
                raise ProcessingError("sample_no_match", 409,
                                      "Однозначный выбор невозможен. Проверьте признаки других активных PDF-шаблонов.")
            key = self._job_key(version)
            repeated = bool(self.repo.get_job_by_key(key))
            self.service.process_upload(data, "C.pdf", idempotency_key=key)
        else:
            raise ProcessingError("sample_order", 409, "Проверьте A и B, затем активируйте эту версию перед загрузкой C.")
        return {**self.snapshot(), "reused": repeated}


def mount_demo_examples(app: FastAPI, service: ProcessingService) -> None:
    """Привязываем учебные действия к базе текущего экземпляра приложения."""
    proof = _Proof(service)

    def perform(step: str | None = None):
        try:
            with proof.lock:
                return proof.run(step) if step else proof.snapshot()
        except ProcessingError as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": str(exc)}) from exc

    @app.get("/api/examples/pdf", summary="Состояние проверки учебного PDF-шаблона")
    def proof_status():
        return perform()

    @app.post("/api/examples/pdf/{step}", summary="Выполнить шаг a, b, activate или c")
    def proof_step(step: str):
        return perform(step)

    @app.get("/api/examples/pdf/{key}/page/{page}", summary="Показать страницу учебной выписки")
    def proof_page(key: str, page: int):
        if page not in (1, 2):
            raise HTTPException(404, detail="Страница не найдена.")
        try:
            image, _, _, _ = render_pdf_page(_sample(key), page, detail=True)
        except ProcessingError as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": str(exc)}) from exc
        return Response(image, media_type="image/png", headers={"X-Content-Type-Options": "nosniff"})
