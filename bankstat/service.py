"""Импорт выписок, выбор версий шаблонов и проверка ручных исправлений."""

import hashlib
import json
import re
from threading import RLock
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from .categorize import DEFAULT_RULES, RuleError, categorize, is_legacy_builtin, summarize, validate_rules
from .detect import detect_format, rank_templates
from .domain import to_dict
from .extract import extract_document
from .extract_csv import extract_csv, has_preamble_mapping
from .extract_pdf import extract_pdf
from .normalize import normalize
from .ocr import ocr_session
from .repository import Repository
from .templates import TemplateConfigError, apply_raw_rules, validate_config

MAX_FILE_BYTES = 10 * 1024 * 1024
BUILTIN_DIR = Path(__file__).parent / "builtin_templates"


class ProcessingError(Exception):
    def __init__(self, code: str, status_code: int, message: str):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class ProcessingService:
    def __init__(self, db_path: str | Path, source_dir: str | Path):
        self.repository = Repository(db_path)
        self.source_dir = Path(source_dir)
        self.source_dir.mkdir(parents=True, exist_ok=True)
        self._source_lock = RLock()
        self.install_builtin_templates()
        # Обновляем исходные правила только при отсутствии других версий:
        # пользователь мог намеренно вернуться к первой версии.
        active = self.repository.active_rule_set()
        if ((active is None and not self.repository.list_rule_sets()) or
                (active and is_legacy_builtin(active) and len(self.repository.list_rule_sets()) == 1)):
            self.repository.create_rule_set(validate_rules(DEFAULT_RULES), origin="builtin")

    def install_builtin_templates(self) -> list[dict]:
        """Проверяет и устанавливает встроенные шаблоны как обычные версии в БД."""
        installed = []
        for path in sorted(BUILTIN_DIR.glob("*.json")):
            spec = json.loads(path.read_text(encoding="utf-8"))
            validate_config(spec["format"], spec["config"], spec["matcher"])
            installed.append(self.repository.install_builtin(
                spec["key"], spec["name"], spec.get("description", ""), spec["format"],
                spec["config"], spec["matcher"]))
        return installed

    def export_template(self, template_id: str, *, version_id: str | None = None) -> dict:
        template = self.repository.get_template(template_id)
        if template is None:
            raise ProcessingError("template_not_found", 404, "Шаблон не найден")
        versions = self.repository.list_versions(template_id)
        if version_id is not None:
            chosen = next((item for item in versions if item["id"] == version_id), None)
            if chosen is None:
                raise ProcessingError("version_not_found", 404, "Выбранная версия не найдена у этого шаблона")
        else:
            chosen = next((item for item in versions if item["active"]), versions[-1] if versions else None)
            if chosen is None:
                raise ProcessingError("version_not_found", 409, "У шаблона нет сохранённых версий")
        return {"bankstat_template": 1, "name": template["name"],
                "description": template.get("description") or "", "format": chosen["format"],
                "source_version": chosen["version"], "config": chosen["config"], "matcher": chosen["matcher"]}

    def import_template(self, payload: dict) -> dict:
        if not isinstance(payload, dict) or payload.get("bankstat_template") != 1:
            raise ProcessingError("invalid_template_file", 422, "Файл не является шаблоном bankstat")
        name = str(payload.get("name", "")).strip()
        if not name or len(name) > 200:
            raise ProcessingError("invalid_template_file", 422, "У шаблона нет названия")
        if not isinstance(payload.get("config"), dict) or not isinstance(payload.get("matcher", {}), dict):
            raise ProcessingError("invalid_config", 422, "Недопустимая конфигурация шаблона")
        try:
            validate_config(payload.get("format"), payload["config"], payload.get("matcher", {}))
        except TemplateConfigError as exc:
            raise ProcessingError("invalid_config", 422, str(exc)) from exc
        template = self.repository.create_template(name)
        version = self.repository.create_version(template["id"], payload["format"], payload["config"],
                                                 payload.get("matcher", {}), origin="import")
        return {"template": template, "version": version}

    def _stored_source_path(self, document: dict) -> Path:
        path = Path(document["source_path"])
        root = self.source_dir.resolve()
        if (not re.fullmatch(r"[0-9a-f]{32}", path.name)
                or path.is_symlink() or path.resolve() != root / path.name):
            raise ProcessingError("source_not_found", 404, "Исходный документ не найден")
        return path

    def get_source(self, document_id: str) -> tuple[bytes, str]:
        with self._source_lock:
            document = self.repository.get_document(document_id)
            if document is None:
                raise ProcessingError("document_not_found", 404, "Документ не найден")
            path = self._stored_source_path(document)
            try:
                if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                    raise OSError
                source = path.read_bytes()
            except OSError as exc:
                raise ProcessingError("source_not_found", 404, "Исходный документ не найден") from exc
            if len(source) != document["size_bytes"] or hashlib.sha256(source).hexdigest() != document["sha256"]:
                raise ProcessingError("source_changed", 409, "Исходный документ изменён после загрузки")
            return source, document["format"]

    def delete_document(self, document_id: str) -> dict:
        with self._source_lock:
            document = self.repository.get_document(document_id)
            if document is None:
                raise ProcessingError("document_not_found", 404, "Документ не найден")
            path = self._stored_source_path(document)
            # Откат SQLite не восстановит удалённый файл. До фиксации транзакции
            # держим его содержимое в памяти на случай ошибки.
            source = path.read_bytes() if path.exists() else None
            try:
                job_count = self.repository.delete_document(
                    document_id, lambda: path.unlink() if path.exists() else None)
            except Exception:
                if source is not None and not path.exists():
                    path.write_bytes(source)
                raise
            return {"deleted_document_id": document_id, "deleted_jobs": job_count}

    def _rank_saved_templates(self, data: bytes, format: str) -> dict:
        candidates = []
        csv_configs = {}
        for version in self.repository.list_versions(active=True):
            if version["format"] != format:
                continue
            if format == "csv":
                # Достаточно шапки и маркеров: не создаём строки и ссылки на ячейки
                # всей выписки заново для каждой встроенной версии.
                preview = extract_csv(data, version["config"], header_only=True)
                effective = {**version["config"], "encoding": preview.encoding,
                             "delimiter": preview.delimiter, "header_row": preview.header_row}
                csv_configs[version["id"]] = (version["origin"], effective)
            else:
                preview = (extract_pdf(data, version["config"], preview_pages=2) if format == "pdf"
                           else extract_document(data, format, version["config"]))
            template = self.repository.get_template(version["template_id"]) or {}
            candidates.extend({**candidate, "template_name": template.get("name"), "version": version["version"]}
                              for candidate in rank_templates(preview, [version])["candidates"])
        candidates.sort(key=lambda item: (-item["score"], item["id"]))
        eligible = [candidate for candidate in candidates if not candidate["missing"]]
        if not eligible or eligible[0]["score"] < 0.75:
            return {"selected": None, "reason": "low_confidence", "candidates": candidates}
        if csv_configs and len(eligible) > 1:
            # Новый встроенный шаблон не должен затенять существующий пользовательский
            # с теми же правилами. Если разбор различается, по-прежнему просим выбор.
            custom = [item for item in eligible if csv_configs[item["id"]][0] != "builtin"]
            if len(custom) == 1 and all(csv_configs[item["id"]][1] == csv_configs[custom[0]["id"]][1]
                                        for item in eligible):
                eligible = custom
        if len(eligible) > 1 and eligible[0]["score"] - eligible[1]["score"] < 0.15:
            return {"selected": None, "reason": "ambiguous", "candidates": candidates}
        return {"selected": eligible[0]["id"], "reason": "confident_match", "candidates": candidates}

    @ocr_session()
    def process_upload(self, data: bytes, filename: str, *, format: str | None = None,
                       config: dict | None = None, account: str | None = None,
                       template_version_id: str | None = None,
                       idempotency_key: str | None = None, auto_select: bool = True) -> dict:
        """Сохраняет одну выписку или возвращает прежнее задание при повторе запроса с тем же ключом."""
        # Проверку ключа и запись задания нельзя разделять: при одновременных
        # повторах запроса оба потока могли бы не найти предыдущее задание.
        with self._source_lock:
            return self._process_upload(data, filename, format=format, config=config, account=account,
                                        template_version_id=template_version_id,
                                        idempotency_key=idempotency_key, auto_select=auto_select)

    def _repeat_response(self, previous: dict) -> dict:
        document = self.repository.get_document(previous["document_id"])
        return {"document_id": previous["document_id"], "job_id": previous["id"],
                "sha256": document["sha256"], "format": document["format"],
                "status": previous["status"], "template_version_id": previous["template_version_id"]}

    def _process_upload(self, data: bytes, filename: str, *, format: str | None,
                        config: dict | None, account: str | None,
                        template_version_id: str | None, idempotency_key: str | None,
                        auto_select: bool) -> dict:
        if len(data) > MAX_FILE_BYTES:
            raise ProcessingError("file_too_large", 413, "Файл превышает 10 МБ")
        if not data:
            raise ProcessingError("empty_file", 422, "Файл пуст")
        detected = detect_format(data, filename)["format"]
        if format is not None and format != detected:
            raise ProcessingError("format_mismatch", 422, "Формат не соответствует содержимому")
        format = detected
        if format not in ("csv", "one_c", "pdf"):
            raise ProcessingError("unsupported_format", 422, "Неподдерживаемый формат")
        digest = hashlib.sha256(data).hexdigest()
        # Сравниваем исходные параметры до автоподбора: между запросом и его
        # повтором пользователь мог активировать другую версию шаблона.
        request = {"sha256": digest, "version": template_version_id, "config": config or {}, "account": account}
        if idempotency_key:
            previous = self.repository.get_job_by_key(idempotency_key)
            if previous and (saved_request := json.loads(previous["decode_json"]).get("request")) is not None:
                if saved_request != request:
                    raise ProcessingError("idempotency_conflict", 409, "Ключ использован с другим запросом")
                return self._repeat_response(previous)
        version = None
        if template_version_id:
            version = self.repository.get_version(template_version_id)
            if version is None:
                raise ProcessingError("version_not_found", 404, "Версия не найдена")
            if version["format"] != format:
                raise ProcessingError("format_mismatch", 422, "Шаблон другого формата")
        elif auto_select and not config:
            try:
                selection = self._rank_saved_templates(data, format)
            except Exception as exc:
                raise ProcessingError("processing_failed", 422, "Не удалось прочитать файл") from exc
            if selection["selected"]:
                version = self.repository.get_version(selection["selected"])
            elif selection["reason"] == "ambiguous":
                raise ProcessingError("ambiguous_template", 409, "Выберите версию шаблона")
        if version:
            config = version["config"]
            template_version_id = version["id"]
        config = config or {}
        try:
            validate_config(format, config)
        except TemplateConfigError as exc:
            raise ProcessingError("invalid_config", 422, str(exc)) from exc
        account = account or config.get("account")
        # У старых заданий без сохранённого запроса есть только хеш итоговых настроек.
        request_hash = hashlib.sha256(json.dumps({"sha256": digest, "version": template_version_id,
            "config": config, "account": account}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if idempotency_key:
            previous = self.repository.get_job_by_key(idempotency_key)
            if previous:
                if previous["request_hash"] != request_hash:
                    raise ProcessingError("idempotency_conflict", 409, "Ключ использован с другим запросом")
                return self._repeat_response(previous)
        try:
            raw = extract_document(data, format, config)
            apply_raw_rules(raw, config)
            statement = normalize(raw, config, account)
        except Exception as exc:
            # Повреждённый файл не должен приводить к HTTP 500.
            raise ProcessingError("processing_failed", 422, "Не удалось обработать файл") from exc
        result = to_dict(statement)
        rule_set = self.repository.active_rule_set()
        if rule_set:
            categorize(result, rule_set["rules"], rule_set["version"])
        source_path = self.source_dir / uuid4().hex
        source_path.write_bytes(data)
        try:
            document_id, job_id = self.repository.save_result(
                filename=Path(filename).name, source_path=str(source_path),
                sha256=digest, size_bytes=len(data), format=format,
                status=statement.status, result=result,
                template_version_id=template_version_id, idempotency_key=idempotency_key,
                request_hash=request_hash, decode={"encoding": raw.encoding, "config": config, "account": account,
                                                   "request": request,
                                                   "category_rules_id": rule_set["id"] if rule_set else None,
                                                   "category_rules_version": rule_set["version"] if rule_set else None})
        except Exception:
            source_path.unlink(missing_ok=True)
            raise
        return {"document_id": document_id, "job_id": job_id, "sha256": digest,
                "format": format, "status": statement.status,
                "template_version_id": template_version_id}

    @ocr_session()
    def classify_upload(self, data: bytes, filename: str, versions=()) -> dict:
        if len(data) > MAX_FILE_BYTES:
            raise ProcessingError("file_too_large", 413, "Файл превышает 10 МБ")
        if not data:
            raise ProcessingError("empty_file", 422, "Файл пуст")
        detection = detect_format(data, filename)
        format = detection["format"]
        if format is None:
            return {**detection, "selection": {"selected": None, "reason": "unknown_format", "candidates": []}}
        try:
            preview = extract_pdf(data, preview_pages=2) if format == "pdf" else extract_document(data, format)
        except Exception as exc:
            raise ProcessingError("processing_failed", 422, "Не удалось прочитать файл") from exc
        if versions:
            selection = rank_templates(preview, versions)
        else:
            selection = self._rank_saved_templates(data, format)
            if selection["selected"]:
                chosen = self.repository.get_version(selection["selected"])
                preview = (extract_pdf(data, chosen["config"], preview_pages=2) if format == "pdf"
                           else extract_document(data, format, chosen["config"]))
        return {**detection, "headers": preview.headers, "issues": to_dict(preview.issues),
                "selection": selection}

    def inspect_upload(self, data: bytes, filename: str, config: dict | None = None) -> dict:
        """Показывает столбцы и несколько строк без сохранения исходного файла."""
        if not data or len(data) > MAX_FILE_BYTES:
            raise ProcessingError("invalid_file", 422, "Недопустимый размер файла")
        format = detect_format(data, filename)["format"]
        if format not in ("csv", "pdf", "one_c"):
            raise ProcessingError("unsupported_format", 422, "Неподдерживаемый формат")
        config = config or {}
        try:
            validate_config(format, config)
            inspection_config = {**config}
            if format == "csv" and "header_row" not in inspection_config and not has_preamble_mapping(config):
                inspection_config["header_row"] = 1
            raw = (extract_pdf(data, inspection_config, preview_pages=2) if format == "pdf"
                   else extract_document(data, format, inspection_config))
        except TemplateConfigError as exc:
            raise ProcessingError("invalid_config", 422, str(exc)) from exc
        except Exception as exc:
            raise ProcessingError("processing_failed", 422, "Не удалось прочитать структуру файла") from exc
        headers = raw.headers or list(dict.fromkeys(key for row in raw.rows[:10] for key in row.values))
        return {"format": format, "headers": headers, "rows": [to_dict(row) for row in raw.rows[:10]],
                "issues": to_dict(raw.issues[:20]), "preview_pages": 2 if format == "pdf" else None,
                "has_more_rows": len(raw.rows) > 10, "encoding": raw.encoding}

    def get_result(self, job_id: str) -> dict | None:
        return self.repository.get_result(job_id)

    def get_job(self, job_id: str) -> dict | None:
        job = self.repository.get_job(job_id)
        if job is None:
            return None
        document = self.repository.get_document(job["document_id"])
        return {key: job[key] for key in ("id", "document_id", "template_version_id", "status",
                                         "review_status", "accepted_at", "created_at", "app_version") } | {
            "filename": document["original_filename"], "sha256": document["sha256"], "schema_version": "1",
            "decode": json.loads(job["decode_json"])}

    def preview_template(self, data: bytes, filename: str, format: str, config: dict) -> dict:
        if not data or len(data) > MAX_FILE_BYTES:
            raise ProcessingError("invalid_file", 422, "Недопустимый размер файла")
        if detect_format(data, filename)["format"] != format:
            raise ProcessingError("format_mismatch", 422, "Формат не соответствует содержимому")
        try:
            validate_config(format, config)
        except TemplateConfigError as exc:
            raise ProcessingError("invalid_config", 422, str(exc)) from exc
        try:
            raw = extract_document(data, format, config)
            apply_raw_rules(raw, config)
            statement = normalize(raw, config, config.get("account"))
        except Exception as exc:
            raise ProcessingError("processing_failed", 422, "Не удалось проверить шаблон") from exc
        return {"schema_version": statement.schema_version, "format": format, "headers": raw.headers,
                "encoding": raw.encoding, "transactions_count": len(statement.transactions),
                "status": statement.status, "result": to_dict(statement), "issues": to_dict(statement.issues),
                "required_fields": {field: all(field in tx.fields and tx.fields[field].normalized is not None
                                         for tx in statement.transactions) and bool(statement.transactions)
                                    for field in dict.fromkeys(["posting_date", "amount"] + config.get("required_fields", []))}}

    def create_version(self, template_id: str, format: str, config: dict, matcher: dict) -> dict:
        if self.repository.get_template(template_id) is None:
            raise ProcessingError("template_not_found", 404, "Шаблон не найден")
        try:
            validate_config(format, config, matcher)
        except TemplateConfigError as exc:
            raise ProcessingError("invalid_config", 422, str(exc)) from exc
        return self.repository.create_version(template_id, format, config, matcher)

    def test_version(self, version_id: str, data: bytes, filename: str) -> dict:
        version = self.repository.get_version(version_id)
        if version is None:
            raise ProcessingError("version_not_found", 404, "Версия не найдена")
        report = self.preview_template(data, filename, version["format"], version["config"])
        passed = bool(report["transactions_count"] and report["status"] == "ok"
                      and all(report["required_fields"].values()))
        self.repository.record_template_test(version_id, hashlib.sha256(data).hexdigest(),
                                             "ok" if passed else "failed")
        return report

    def activate_version(self, version_id: str) -> dict:
        version = self.repository.get_version(version_id)
        if version is None:
            raise ProcessingError("version_not_found", 404, "Версия не найдена")
        if not self.repository.activate_version(version_id):
            raise ProcessingError("insufficient_samples", 409, "Нужны два разных успешных образца")
        return self.repository.get_version(version_id)

    def add_correction(self, job_id: str, index: int, field: str, value, reason: str, author: str) -> dict:
        result = self.repository.get_result(job_id)
        if result is None:
            raise ProcessingError("job_not_found", 404, "Задание не найдено")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0 or index >= len(result["transactions"]):
            raise ProcessingError("invalid_transaction", 422, "Операция не найдена")
        fields = result["transactions"][index]["fields"]
        # Эти два реквизита можно сверить по источнику, даже если шаблон их не сопоставил.
        if field not in fields and field not in {"category", "document_date", "document_number"}:
            labels = {"payer": "Плательщик", "payee": "Получатель", "purpose": "Назначение",
                      "posting_date": "Дата операции", "amount": "Сумма", "direction": "Направление"}
            label = f"поле «{labels[field]}»" if field in labels else "это поле"
            raise ProcessingError(
                "invalid_correction", 422,
                f"В операции №{index + 1} не распознано {label}. "
                "Если оно есть в исходнике, проверьте настройки шаблона и обработайте файл заново.",
            )
        if not isinstance(value, (str, int, float)) or not reason.strip() or not author.strip():
            raise ProcessingError("invalid_correction", 422, "Недопустимое исправление")
        if field == "category" and (not str(value).strip() or len(str(value)) > 100):
            raise ProcessingError("invalid_correction", 422, "Недопустимая категория")
        if field in ("amount", "income", "expense", "opening_balance", "closing_balance"):
            try:
                amount = Decimal(str(value))
                if not amount.is_finite() or (field in ("amount", "income", "expense") and amount < 0):
                    raise InvalidOperation
                value = str(amount)
            except InvalidOperation as exc:
                raise ProcessingError("invalid_correction", 422, "Недопустимая денежная сумма") from exc
        elif field in ("posting_date", "document_date"):
            try:
                value = date.fromisoformat(str(value)).isoformat()
            except ValueError as exc:
                raise ProcessingError("invalid_correction", 422, "Недопустимая дата") from exc
        elif field == "direction" and value not in ("inflow", "outflow"):
            raise ProcessingError("invalid_correction", 422, "Недопустимое направление")
        effective = self.effective_result(job_id)
        previous = (effective["transactions"][index]["fields"].get(field) or {}).get("normalized")
        if field in ("amount", "income", "expense", "direction", "opening_balance", "closing_balance"):
            effective["transactions"][index]["fields"][field]["normalized"] = str(value)
            if self._financial_conflict(effective):
                raise ProcessingError("inconsistent_correction", 422, "Исправление противоречит сумме, направлению или итогу")
        return self.repository.add_correction(job_id, index, field, previous, str(value), reason.strip(), author.strip())

    @staticmethod
    def _financial_conflict(result: dict) -> bool:
        """Сверяет правки по строкам, а при известных суммах и направлениях ещё и по итогу."""
        gross = Decimal(0)
        net = Decimal(0)
        all_amounts_known = True
        for transaction in result["transactions"]:
            fields = transaction["fields"]
            amount_value = fields.get("amount", {}).get("normalized")
            direction = fields.get("direction", {}).get("normalized")
            try:
                amount = Decimal(str(amount_value))
            except (InvalidOperation, TypeError):
                all_amounts_known = False
                continue
            if not amount.is_finite() or amount < 0:
                return True
            income_value = fields.get("income", {}).get("normalized")
            expense_value = fields.get("expense", {}).get("normalized")
            for side, side_value in (("inflow", income_value), ("outflow", expense_value)):
                if side_value is None:
                    continue
                try:
                    side_amount = Decimal(str(side_value))
                except (InvalidOperation, TypeError):
                    return True
                if not side_amount.is_finite() or side_amount < 0:
                    return True
                if side_amount > 0 and (direction != side or amount != side_amount):
                    return True
            if amount > 0 and (income_value is not None or expense_value is not None):
                selected = income_value if direction == "inflow" else expense_value
                if selected is None or Decimal(str(selected)) != amount:
                    return True
            if direction not in ("inflow", "outflow"):
                all_amounts_known = False
                continue
            gross += amount
            net += amount if direction == "inflow" else -amount
        if not all_amounts_known:
            return False
        total_value = result.get("totals", {}).get("amount", {}).get("normalized")
        if total_value is not None:
            try:
                declared_total = Decimal(str(total_value))
            except InvalidOperation:
                return True
            if declared_total not in (gross, net):
                return True
        if any(issue["code"] in ("balance_ok", "balance_mismatch") for issue in result.get("issues", [])):
            metadata = result["metadata"]
            opening = Decimal(str(metadata["opening_balance"]["normalized"]))
            closing = Decimal(str(metadata["closing_balance"]["normalized"]))
            if opening + net != closing:
                return True
        return False

    def effective_result(self, job_id: str) -> dict | None:
        """Применяет правки в порядке записи, не меняя сохранённый результат.

        Для каждого поля действует последняя правка. Исходный текст и ссылка
        на него остаются доступными для сверки.
        """
        result = self.repository.get_result(job_id)
        if result is None:
            return None
        for correction in self.repository.list_corrections(job_id):
            transaction = result["transactions"][correction["transaction_index"]]
            field = transaction["fields"].get(correction["field"])
            if field is None:
                field = transaction["fields"][correction["field"]] = {
                    "raw": None, "normalized": None, "source": transaction["source"], "transformations": []}
            field["normalized"] = correction["new_value"]
            if "manual_correction" not in field["transformations"]:
                field["transformations"] = [*field["transformations"], "manual_correction"]
        return result

    def category_summary(self, job_id: str) -> dict:
        result = self.effective_result(job_id)
        if result is None:
            raise ProcessingError("job_not_found", 404, "Задание не найдено")
        job = self.get_job(job_id)
        return {**summarize(result), "rules_version": job["decode"].get("category_rules_version")}

    def save_rule_set(self, rules) -> dict:
        try:
            cleaned = validate_rules(rules)
        except RuleError as exc:
            raise ProcessingError("invalid_rules", 422, str(exc)) from exc
        return self.repository.create_rule_set(cleaned)

    def preview_rules(self, job_id: str, rules) -> dict:
        """Проверяет черновик правил на исходном результате без ручных правок и записи в БД."""
        result = self.repository.get_result(job_id)
        if result is None:
            raise ProcessingError("job_not_found", 404, "Задание не найдено")
        try:
            cleaned = validate_rules(rules)
        except RuleError as exc:
            raise ProcessingError("invalid_rules", 422, str(exc)) from exc
        for transaction in result["transactions"]:
            transaction["fields"].pop("category", None)
        return categorize(result, cleaned)

    def accept_job(self, job_id: str) -> dict:
        job = self.repository.get_job(job_id)
        if job is None:
            raise ProcessingError("job_not_found", 404, "Задание не найдено")
        if job["status"] in ("error", "ocr_required"):
            raise ProcessingError("cannot_accept", 409, "Результат нельзя принять")
        if self.repository.list_corrections(job_id) and self._financial_conflict(self.effective_result(job_id)):
            raise ProcessingError("cannot_accept", 409, "Исправления противоречат финансовым данным")
        self.repository.accept_job(job_id)
        return self.get_job(job_id)

    def rerun_job(self, job_id: str) -> dict:
        """Повторяет импорт с исходными настройками разбора и текущими правилами категоризации."""
        job = self.repository.get_job(job_id)
        if job is None:
            raise ProcessingError("job_not_found", 404, "Задание не найдено")
        document = self.repository.get_document(job["document_id"])
        decode = json.loads(job["decode_json"])
        source, _ = self.get_source(job["document_id"])
        return self.process_upload(source, document["original_filename"],
                                   template_version_id=job["template_version_id"],
                                   config=decode.get("config") if not job["template_version_id"] else None,
                                   account=decode.get("account"), auto_select=False)

