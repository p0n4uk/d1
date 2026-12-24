"""Локальный HTTP API и веб-интерфейс для работы с выписками."""

from asyncio import to_thread
import json
import csv
import io
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .analytics import analyze_statements
from .reconciliation import build_reconciliation
from .demo_examples import mount_demo_examples
from .service import MAX_FILE_BYTES, ProcessingError, ProcessingService
from .extract_pdf import render_pdf_page
from .export_1c import ExportError, export_1c, summarize_export_error
from .transaction_view import transactions_page
from .validate import refresh_controls


class TemplateInput(BaseModel):
    name: str = Field(min_length=1)


class VersionInput(BaseModel):
    format: str
    config: dict = Field(default_factory=dict)
    matcher: dict = Field(default_factory=dict)


class RulesInput(BaseModel):
    rules: list[dict]


class AnalyticsInput(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=20)


class CorrectionInput(BaseModel):
    transaction_index: int
    field: str
    value: str
    reason: str
    author: str


class ResultResponse(BaseModel):
    schema_version: str
    format: str
    account: str | None
    transactions: list[dict]
    metadata: dict
    totals: dict
    issues: list[dict]
    status: str


class JobSummary(BaseModel):
    id: str
    document_id: str
    filename: str
    format: str
    status: str
    review_status: str
    created_at: str
    template_version_id: str | None


class JobsPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[JobSummary]


class TransactionsPage(BaseModel):
    schema_version: str
    total: int
    limit: int
    offset: int
    items: list[dict]
    indices: list[int]
    currencies: list[str]
    stats: dict


class ExportExample(BaseModel):
    operation: int = Field(ge=1, description="Номер операции, начиная с 1")
    transaction_id: str = Field(description="Индекс операции в исходном порядке, начиная с 0")
    page: int | None = None
    field: str | None = None
    editable: bool | None = None


class ExportNotice(BaseModel):
    code: str
    message: str
    action: str | None = None
    count: int | None = None
    examples: list[ExportExample] | None = None


class ExportCheckResponse(BaseModel):
    ready: bool = Field(description="Нет ошибок, блокирующих выгрузку; отдельно проверьте requires_confirmation")
    operation_count: int
    blocked_operation_count: int = Field(description="Число строк с выявленной ошибкой, без повторного подсчёта")
    requires_confirmation: bool
    blockers: list[ExportNotice]
    warnings: list[ExportNotice]


class ReconciliationCheck(BaseModel):
    key: Literal["income", "expense", "closing_balance"]
    status: Literal["ok", "mismatch", "unavailable"]
    expected: str | None = Field(description="Контрольное значение из выписки")
    actual: str | None = Field(description="Результат по полному списку операций с ручными исправлениями")
    diff: str | None = Field(description="Рассчитано минус указано в выписке. Нет сравнения — нет разницы")
    reason: str | None
    source: dict | None


class ReconciliationResponse(BaseModel):
    status: Literal["ok", "partial", "mismatch", "unavailable"]
    currency: str | None
    opening_balance: str | None
    opening_source: dict | None
    operation_count: int
    checks: list[ReconciliationCheck]
    export: ExportCheckResponse
    alerts: list[dict]


ERROR_RESPONSES = {
    code: {"description": description, "content": {"application/json": {"example": {
        "detail": {"code": error_code, "message": description}}}}}
    for code, error_code, description in (
        (404, "not_found", "Ресурс не найден"),
        (409, "conflict", "Конфликт состояния или ключа повтора"),
        (413, "file_too_large", "Файл превышает лимит"),
        (422, "invalid_request", "Недопустимый запрос"),
    )
}


def fail(exc: ProcessingError):
    raise HTTPException(exc.status_code, detail={"code": exc.code, "message": str(exc)}) from exc


async def read_upload(file: UploadFile) -> bytes:
    """Проверяет лимит по фактически прочитанным байтам, не полагаясь на Content-Length."""
    parts = []
    size = 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_FILE_BYTES:
            raise HTTPException(413, detail={"code": "file_too_large", "message": "Файл превышает 10 МБ"})
        parts.append(chunk)
    return b"".join(parts)


def create_app(db_path: str | Path = ".bankstat-data/bankstat.sqlite3",
               source_dir: str | Path = ".bankstat-data/sources", *, demo: bool = False) -> FastAPI:
    service = ProcessingService(db_path, source_dir)
    app = FastAPI(title="Bank Statement Parser", version="0.2.1", responses=ERROR_RESPONSES)
    web_dir = Path(__file__).parent / "web"
    app.mount("/web", StaticFiles(directory=web_dir), name="web")
    # Упражнение может записывать тестовый шаблон и пример. В обычном режиме
    # его маршруты не регистрируются, даже если обратиться к ним напрямую.
    if demo:
        mount_demo_examples(app, service)

    @app.get("/", include_in_schema=False)
    def web_index():
        return FileResponse(web_dir / "index.html")

    @app.post("/api/documents", status_code=201)
    async def upload_document(file: UploadFile = File(...), account: str | None = None,
                              config: str = Form("{}"), template_version_id: str | None = Form(None),
                              idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
        try:
            parsed_config = json.loads(config)
            if not isinstance(parsed_config, dict):
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, detail={"code": "invalid_config", "message": "Недопустимая конфигурация"}) from exc
        if idempotency_key is not None and (not idempotency_key.strip() or len(idempotency_key) > 200):
            raise HTTPException(422, detail={"code": "invalid_idempotency_key", "message": "Недопустимый ключ"})
        try:
            return await to_thread(service.process_upload, await read_upload(file), file.filename or "upload",
                                          config=parsed_config, account=account,
                                          template_version_id=template_version_id,
                                          idempotency_key=idempotency_key)
        except ProcessingError as exc:
            fail(exc)

    @app.get("/api/documents/{document_id}/source", responses={200: {
        "description": "Исходные байты документа; PDF открывается внутри локального интерфейса",
        "content": {"application/pdf": {}, "application/octet-stream": {}},
    }})
    def get_document_source(document_id: str):
        try:
            source, format = service.get_source(document_id)
        except ProcessingError as exc:
            fail(exc)
        return Response(source, media_type="application/pdf" if format == "pdf" else "application/octet-stream",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
                                 "Content-Security-Policy": "sandbox"})

    @app.delete("/api/documents/{document_id}")
    def delete_document(document_id: str):
        try:
            return service.delete_document(document_id)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/detect")
    async def detect_document(file: UploadFile = File(...), versions: str = Form("[]")):
        try:
            parsed_versions = json.loads(versions)
            if not isinstance(parsed_versions, list) or any(not isinstance(item, dict) for item in parsed_versions):
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, detail={"code": "invalid_versions", "message": "Недопустимый список версий"}) from exc
        try:
            return await to_thread(service.classify_upload, await read_upload(file), file.filename or "upload", parsed_versions)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/templates/preview")
    async def preview_template(file: UploadFile = File(...), format: str = Form(...), config: str = Form("{}")):
        try:
            parsed = json.loads(config)
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, detail={"code": "invalid_config", "message": "Недопустимая конфигурация"}) from exc
        try:
            return await to_thread(service.preview_template, await read_upload(file), file.filename or "upload", format, parsed)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/structure-preview")
    async def structure_preview(file: UploadFile = File(...), config: str = Form("{}")):
        try:
            parsed = json.loads(config)
            if not isinstance(parsed, dict):
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, detail={"code": "invalid_config", "message": "Недопустимая конфигурация"}) from exc
        try:
            return await to_thread(service.inspect_upload, await read_upload(file), file.filename or "upload", parsed)
        except ProcessingError as exc:
            fail(exc)

    def pdf_image_response(data: bytes, page: int, *, detail: bool = False):
        try:
            image, width, height, count = render_pdf_page(data, page, detail=detail)
        except ValueError as exc:
            raise HTTPException(422, detail={"code": "invalid_pdf_page", "message": str(exc)}) from exc
        except Exception as exc:
            raise HTTPException(422, detail={"code": "invalid_pdf", "message": "PDF не удалось показать"}) from exc
        return Response(image, media_type="image/png", headers={
            "X-PDF-Width": str(width), "X-PDF-Height": str(height), "X-PDF-Pages": str(count),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @app.post("/api/pdf/page", responses={200: {"description": "PNG страницы PDF без сохранения файла",
                                              "content": {"image/png": {}}}})
    async def preview_pdf_page(file: UploadFile = File(...), page: int = Form(1)):
        return await to_thread(pdf_image_response, await read_upload(file), page)

    @app.get("/api/documents/{document_id}/pages/{page}", responses={200: {
        "description": "Страница сохранённого PDF с проверкой целостности", "content": {"image/png": {}}}})
    def source_pdf_page(document_id: str, page: int):
        try:
            data, kind = service.get_source(document_id)
        except ProcessingError as exc:
            fail(exc)
        if kind != "pdf":
            raise HTTPException(422, detail={"code": "not_pdf", "message": "Исходный документ не является PDF"})
        return pdf_image_response(data, page, detail=True)

    @app.post("/api/templates/import", status_code=201)
    async def import_template(file: UploadFile = File(...)):
        """Создаёт новый шаблон с черновой версией; для автоподбора её нужно проверить на образцах."""
        try:
            payload = json.loads((await read_upload(file)).decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise HTTPException(422, detail={"code": "invalid_template_file", "message": "Файл шаблона не читается"}) from exc
        try:
            return service.import_template(payload)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/templates", status_code=201)
    def create_template(payload: TemplateInput):
        return service.repository.create_template(payload.name.strip())

    @app.get("/api/templates")
    def list_templates():
        return service.repository.list_templates()

    @app.get("/api/templates/{template_id}")
    def get_template(template_id: str):
        template = service.repository.get_template(template_id)
        if template is None:
            raise HTTPException(404, detail={"code": "template_not_found", "message": "Шаблон не найден"})
        return template

    @app.post("/api/templates/{template_id}/versions", status_code=201)
    def create_version(template_id: str, payload: VersionInput):
        try:
            return service.create_version(template_id, payload.format, payload.config, payload.matcher)
        except ProcessingError as exc:
            fail(exc)

    @app.get("/api/templates/{template_id}/export")
    def export_template(template_id: str, version_id: str | None = None):
        """Выбранная версия шаблона в JSON; без выбора — действующая или последняя."""
        try:
            exported = service.export_template(template_id, version_id=version_id)
        except ProcessingError as exc:
            fail(exc)
        return Response(json.dumps(exported, ensure_ascii=False, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="template-{template_id}.json"'})

    @app.get("/api/templates/{template_id}/versions")
    def list_versions(template_id: str):
        if service.repository.get_template(template_id) is None:
            raise HTTPException(404, detail={"code": "template_not_found", "message": "Шаблон не найден"})
        return service.repository.list_versions(template_id)

    @app.get("/api/template-versions/{version_id}")
    def get_version(version_id: str):
        version = service.repository.get_version(version_id)
        if version is None:
            raise HTTPException(404, detail={"code": "version_not_found", "message": "Версия не найдена"})
        return version

    @app.post("/api/template-versions/{version_id}/test")
    async def test_version(version_id: str, file: UploadFile = File(...)):
        try:
            return await to_thread(service.test_version, version_id, await read_upload(file), file.filename or "upload")
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/template-versions/{version_id}/activate")
    def activate_version(version_id: str):
        try:
            return service.activate_version(version_id)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/analytics")
    def analytics(payload: AnalyticsInput):
        """Сводка по 1–20 заданиям без конвертации валют, с ручными исправлениями.

        Для повторов одного файла приоритет имеет первое задание в списке.
        Анализируются полные сохранённые результаты, без фильтров таблицы.
        """
        def selected():
            for job_id in payload.job_ids:
                job = service.repository.analytics_job(job_id)
                result = service.effective_result(job_id) if job else None
                if result is None:
                    raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
                yield job, result

        return analyze_statements(selected())

    @app.get("/api/jobs", response_model=JobsPage)
    def list_jobs(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
        return service.repository.list_jobs(limit, offset)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = service.get_job(job_id)
        if job is None:
            raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
        # Отображаем версию, действительно использованную для этого импорта,
        # а не ту, которая активна сейчас. Для старых заданий не гадаем о способе выбора.
        if job["template_version_id"]:
            version = service.repository.get_version(job["template_version_id"])
            template = service.repository.get_template(version["template_id"]) if version else None
            if template:
                original = job["decode"].get("request") or {}
                automatic = "version" in original and not original.get("version") and not original.get("config")
                job["applied_template"] = {"name": template["name"], "version": version["version"],
                                           "automatic": automatic}
        return job

    @app.get("/api/jobs/{job_id}/result", response_model=ResultResponse)
    def get_result(job_id: str):
        result = service.get_result(job_id)
        if result is None:
            raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
        return result

    @app.get("/api/jobs/{job_id}/summary")
    def get_summary(job_id: str):
        result = service.get_result(job_id)
        if result is None:
            raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
        return {key: value for key, value in result.items() if key != "transactions"} | {
            "transactions_count": len(result["transactions"])}

    @app.get("/api/jobs/{job_id}/transactions", response_model=TransactionsPage)
    def list_transactions(job_id: str, limit: int = 100, offset: int = 0, q: str | None = None,
                          direction: str | None = None, date_from: str | None = None,
                          date_to: str | None = None, currency: str | None = None,
                          amount_min: str | None = None, amount_max: str | None = None):
        if limit < 1 or limit > 1000 or offset < 0:
            raise HTTPException(422, detail={"code": "invalid_page", "message": "Недопустимая страница"})
        result = service.effective_result(job_id)
        if result is None:
            raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
        try:
            return transactions_page(result, limit=limit, offset=offset, q=q, direction=direction,
                                     date_from=date_from, date_to=date_to, currency=currency,
                                     amount_min=amount_min, amount_max=amount_max)
        except ValueError as exc:
            raise HTTPException(422, detail={"code": "invalid_filters", "message": str(exc)}) from exc

    @app.get("/api/jobs/{job_id}/categories")
    def get_categories(job_id: str):
        """Сводка операций задания по категориям с учётом ручных исправлений."""
        try:
            return service.category_summary(job_id)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/jobs/{job_id}/categories/preview")
    def preview_categories(job_id: str, payload: RulesInput):
        """Применяет черновик правил к результату задания без сохранения."""
        try:
            return service.preview_rules(job_id, payload.rules)
        except ProcessingError as exc:
            fail(exc)

    @app.get("/api/category-rules")
    def list_category_rules():
        """Все версии таблицы правил; новые задания используют действующую."""
        return {"active": service.repository.active_rule_set(), "versions": service.repository.list_rule_sets()}

    @app.post("/api/category-rules", status_code=201)
    def save_category_rules(payload: RulesInput):
        try:
            return service.save_rule_set(payload.rules)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/category-rules/{rule_set_id}/activate")
    def activate_category_rules(rule_set_id: str):
        if not service.repository.activate_rule_set(rule_set_id):
            raise HTTPException(404, detail={"code": "rules_not_found", "message": "Версия правил не найдена"})
        return service.repository.get_rule_set(rule_set_id)

    @app.get("/api/jobs/{job_id}/corrections")
    def list_corrections(job_id: str):
        if service.get_job(job_id) is None:
            raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
        return service.repository.list_corrections(job_id)

    @app.post("/api/jobs/{job_id}/corrections", status_code=201)
    def add_correction(job_id: str, payload: CorrectionInput):
        try:
            return service.add_correction(job_id, payload.transaction_index, payload.field,
                                          payload.value, payload.reason, payload.author)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/jobs/{job_id}/accept")
    def accept_job(job_id: str):
        try:
            return service.accept_job(job_id)
        except ProcessingError as exc:
            fail(exc)

    @app.post("/api/jobs/{job_id}/rerun", status_code=201)
    def rerun_job(job_id: str):
        try:
            return service.rerun_job(job_id)
        except ProcessingError as exc:
            fail(exc)

    def _1c_requires_confirmation(job_id: str, job: dict, result: dict) -> bool:
        """Определяет, нужна ли сверка человеком. Принятие результата не отменяет проверок формата 1С."""
        review_codes = {"direction_assumed", "ocr_review"}
        return job["review_status"] != "accepted" and (
            result["status"] != "ok"
            or any(issue.get("code") in review_codes for issue in result.get("issues", []))
            or bool(service.repository.list_corrections(job_id))
        )

    def _checked_job(job_id: str) -> tuple[dict, dict]:
        """Один набор операций для сверки и проверки реквизитов; без повторного чтения файла."""
        result = service.effective_result(job_id)
        job = service.get_job(job_id)
        if result is None or job is None:
            raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
        blockers, blocked_count = [], 0
        try:
            # Та же проверка исходника и реквизитов, что при скачивании. Байты не сохраняем.
            source, _ = service.get_source(job["document_id"])
            refresh_controls(result, source, job["decode"].get("config") or {})
            export_1c(result)
        except ProcessingError as exc:
            blockers = [{"code": exc.code, "message": str(exc),
                         "action": "Загрузите исходную выписку заново. Сохранённые операции можно открыть из истории."}]
        except ExportError as exc:
            blockers, blocked_count = summarize_export_error(exc), exc.blocked_operation_count
        requires_confirmation = _1c_requires_confirmation(job_id, job, result)
        warnings = []
        if not blockers and "opening_balance" not in result.get("metadata", {}):
            warnings.append({"code": "balances_not_included",
                             "message": "В выписке нет начального остатка. В файл войдут все операции, но без раздела с остатками."})
        return result, {
            "ready": not blockers, "operation_count": len(result["transactions"]),
            "blocked_operation_count": blocked_count, "blockers": blockers,
            "requires_confirmation": requires_confirmation,
            "warnings": warnings,
        }

    @app.get("/api/jobs/{job_id}/export/1c-check", response_model=ExportCheckResponse,
             response_model_exclude_none=True,
             summary="Проверить готовность к выгрузке в 1С без скачивания файла")
    def check_export_1c(job_id: str):
        _, export_check = _checked_job(job_id)
        return export_check

    @app.get("/api/jobs/{job_id}/reconciliation", response_model=ReconciliationResponse,
             response_model_exclude_unset=True,
             summary="Сверить обороты и остаток выписки, проверить допуск к выгрузке в 1С")
    def reconcile_job(job_id: str):
        result, export_check = _checked_job(job_id)
        return build_reconciliation(result, export_check)

    @app.get("/api/jobs/{job_id}/export", responses={200: {
        "description": "Выписка в JSON, таблица операций в CSV или файл обмена 1С:КлиентБанк (kl_to_1c.txt)",
        "content": {
            "application/json": {"schema": ResultResponse.model_json_schema()},
            "text/csv": {"schema": {"type": "string", "description": "CSV с заголовками полей"}},
            "text/plain": {"schema": {"type": "string", "description":
                "1CClientBankExchange 1.03 в CP1251, только RUB. Все операции передаются точно; "
                "при неполных реквизитах, долях копейки или расхождении итогов — 409 без файла. "
                "X-Exported-Operations показывает число операций; X-Skipped-Operations всегда пуст"}},
        },
    }})
    def export_job(job_id: str, format: Literal["json", "csv", "1c"] = "json"):
        result = service.effective_result(job_id)
        if result is None:
            raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
        if format == "1c":
            job = service.get_job(job_id)
            if job is None:
                raise HTTPException(404, detail={"code": "job_not_found", "message": "Задание не найдено"})
            try:
                source, _ = service.get_source(job["document_id"])
                refresh_controls(result, source, job["decode"].get("config") or {})
                data, report = export_1c(result)
            except ProcessingError as exc:
                fail(exc)
            except ExportError as exc:
                raise HTTPException(409, detail={"code": "export_not_possible", "message": str(exc),
                                                  "problems": exc.problems,
                                                  "blockers": summarize_export_error(exc),
                                                  "blocked_operation_count": exc.blocked_operation_count}) from exc
            if _1c_requires_confirmation(job_id, job, result):
                raise HTTPException(409, detail={"code": "review_required", "message":
                    "Сверьте операции и нажмите «Принять результат» перед выгрузкой в 1С: "
                    "есть ручные исправления, данные OCR или замечания, требующие проверки."})
            return Response(data, media_type="text/plain; charset=windows-1251", headers={
                "Content-Disposition": f'attachment; filename="kl_to_1c_{job_id[:8]}.txt"',
                "X-Exported-Operations": str(report["exported"]),
                "X-Skipped-Operations": ",".join(map(str, report["skipped"])),
                "X-Lossy-Characters": "1" if report["lossy_characters"] else "0"})
        if format == "json":
            return Response(json.dumps(result, ensure_ascii=False), media_type="application/json",
                            headers={"Content-Disposition": f'attachment; filename="{job_id}.json"'})
        if format != "csv":
            raise HTTPException(422, detail={"code": "invalid_export_format", "message": "Формат экспорта не поддерживается"})
        output = io.StringIO()
        columns = {field for tx in result["transactions"] for field in tx["fields"]}
        statement_currency = (result.get("metadata") or {}).get("currency", {}).get("normalized")
        if statement_currency and result["transactions"]:
            columns.add("currency")
        fields = sorted(columns)
        writer = csv.writer(output)
        writer.writerow(fields)
        for tx in result["transactions"]:
            values = {name: item.get("normalized") for name, item in tx["fields"].items()}
            if statement_currency:
                values.setdefault("currency", statement_currency)
            writer.writerow([values.get(field) for field in fields])
        return Response(output.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{job_id}.csv"'})

    return app


def __getattr__(name: str):
    # Для uvicorn bankstat.api:app создаём приложение только при обращении к app.
    # Импорт create_app в настольной версии не должен создавать БД в каталоге установки.
    if name == "app":
        application = create_app()
        globals()[name] = application
        return application
    raise AttributeError(name)
