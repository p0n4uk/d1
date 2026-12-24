"""SQLite storage for uploaded documents, jobs and JSON results."""

import json
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Callable
from uuid import uuid4


class Repository:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self):
        with self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, original_filename TEXT NOT NULL,
                    source_path TEXT NOT NULL, sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL, format TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
                    template_version_id TEXT, status TEXT NOT NULL,
                    result_json TEXT NOT NULL, issues_json TEXT NOT NULL,
                    accepted_at TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS templates (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS template_versions (
                    id TEXT PRIMARY KEY, template_id TEXT NOT NULL REFERENCES templates(id),
                    version INTEGER NOT NULL, format TEXT NOT NULL,
                    config_json TEXT NOT NULL, matcher_json TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(template_id, version)
                );
                CREATE TABLE IF NOT EXISTS template_tests (
                    version_id TEXT NOT NULL REFERENCES template_versions(id),
                    sha256 TEXT NOT NULL, status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(version_id, sha256)
                );
                CREATE TABLE IF NOT EXISTS corrections (
                    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
                    transaction_index INTEGER NOT NULL, field TEXT NOT NULL,
                    old_value_json TEXT NOT NULL, new_value_json TEXT NOT NULL,
                    reason TEXT NOT NULL, author TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS category_rule_sets (
                    id TEXT PRIMARY KEY, version INTEGER NOT NULL UNIQUE,
                    rules_json TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0,
                    origin TEXT NOT NULL DEFAULT 'user',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS deletion_events (
                    id TEXT PRIMARY KEY, document_id TEXT NOT NULL,
                    job_count INTEGER NOT NULL,
                    deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
            for column, definition in {
                "review_status": "TEXT NOT NULL DEFAULT 'pending'",
                "idempotency_key": "TEXT",
                "request_hash": "TEXT",
                "app_version": "TEXT NOT NULL DEFAULT '0.1.0'",
                "decode_json": "TEXT NOT NULL DEFAULT '{}'",
            }.items():
                if column not in columns:
                    connection.execute(f"ALTER TABLE jobs ADD COLUMN {column} {definition}")
            connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS jobs_idempotency_key ON jobs(idempotency_key) WHERE idempotency_key IS NOT NULL")
            for table, column, definition in (
                ("templates", "builtin_key", "TEXT"),
                ("templates", "description", "TEXT NOT NULL DEFAULT ''"),
                ("template_versions", "origin", "TEXT NOT NULL DEFAULT 'user'"),
            ):
                existing = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                if column not in existing:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def save_result(self, *, filename: str, source_path: str, sha256: str,
                    size_bytes: int, format: str, status: str, result: dict,
                    template_version_id: str | None = None,
                    idempotency_key: str | None = None, request_hash: str | None = None,
                    decode: dict | None = None) -> tuple[str, str]:
        document_id = uuid4().hex
        job_id = uuid4().hex
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO documents (id, original_filename, source_path, sha256, size_bytes, format) VALUES (?, ?, ?, ?, ?, ?)",
                (document_id, filename, source_path, sha256, size_bytes, format))
            connection.execute(
                "INSERT INTO jobs (id, document_id, template_version_id, status, result_json, issues_json, idempotency_key, request_hash, decode_json, app_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, document_id, template_version_id, status, json.dumps(result, ensure_ascii=False),
                 json.dumps(result.get("issues", []), ensure_ascii=False), idempotency_key,
                 request_hash, json.dumps(decode or {}, ensure_ascii=False), "0.2.1"))
        return document_id, job_id

    def list_jobs(self, limit: int = 20, offset: int = 0) -> dict:
        """Page through saved jobs using metadata only, newest first."""
        with self._connect() as connection:
            connection.execute("BEGIN")
            total = connection.execute(
                "SELECT COUNT(*) FROM jobs j JOIN documents d ON d.id = j.document_id"
            ).fetchone()[0]
            rows = []
            if offset < total:
                rows = connection.execute(
                    "SELECT j.id, j.document_id, d.original_filename AS filename, d.format, "
                    "j.status, j.review_status, j.created_at, j.template_version_id "
                    "FROM jobs j JOIN documents d ON d.id = j.document_id "
                    "ORDER BY j.created_at DESC, j.id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
        return {"total": total, "limit": limit, "offset": offset,
                "items": [dict(row) for row in rows]}

    def analytics_job(self, job_id: str) -> dict | None:
        """Fetch source identity without loading the complete result a second time."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT j.id, j.document_id, j.status, j.review_status, d.sha256, d.original_filename AS filename "
                "FROM jobs j JOIN documents d ON d.id = j.document_id WHERE j.id = ?", (job_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_job(self, job_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def get_result(self, job_id: str) -> dict | None:
        job = self.get_job(job_id)
        return json.loads(job["result_json"]) if job else None

    def get_document(self, document_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        return dict(row) if row else None

    def delete_document(self, document_id: str, remove_source: Callable[[], None]) -> int | None:
        """Delete the source before committing dependent rows and metadata-only audit."""
        with self._connect() as connection:
            if connection.execute("SELECT 1 FROM documents WHERE id = ?", (document_id,)).fetchone() is None:
                return None
            job_count = connection.execute(
                "SELECT COUNT(*) FROM jobs WHERE document_id = ?", (document_id,)).fetchone()[0]
            connection.execute("DELETE FROM corrections WHERE job_id IN (SELECT id FROM jobs WHERE document_id = ?)",
                               (document_id,))
            connection.execute("DELETE FROM jobs WHERE document_id = ?", (document_id,))
            connection.execute("DELETE FROM documents WHERE id = ?", (document_id,))
            connection.execute("INSERT INTO deletion_events (id, document_id, job_count) VALUES (?, ?, ?)",
                               (uuid4().hex, document_id, job_count))
            remove_source()
        return job_count

    def get_job_by_key(self, key: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE idempotency_key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def create_template(self, name: str) -> dict:
        template_id = uuid4().hex
        with self._connect() as connection:
            connection.execute("INSERT INTO templates(id, name) VALUES (?, ?)", (template_id, name))
        return self.get_template(template_id)

    def install_builtin(self, key: str, name: str, description: str, format: str,
                        config: dict, matcher: dict) -> dict:
        """Create or refresh a bundled template; its newest bundled rules become the active version."""
        with self._connect() as connection:
            row = connection.execute("SELECT id FROM templates WHERE builtin_key = ?", (key,)).fetchone()
            if row is None:
                template_id = uuid4().hex
                connection.execute("INSERT INTO templates(id, name, builtin_key, description) VALUES (?, ?, ?, ?)",
                                   (template_id, name, key, description))
            else:
                template_id = row[0]
            latest = connection.execute(
                "SELECT id, config_json, matcher_json, format FROM template_versions "
                "WHERE template_id = ? AND origin = 'builtin' ORDER BY version DESC LIMIT 1",
                (template_id,)).fetchone()
            if latest and json.loads(latest[1]) == config and json.loads(latest[2]) == matcher and latest[3] == format:
                return self.get_version(latest[0])
            version_id = uuid4().hex
            version = connection.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM template_versions WHERE template_id = ?",
                (template_id,)).fetchone()[0]
            connection.execute(
                "INSERT INTO template_versions(id, template_id, version, format, config_json, matcher_json, origin) "
                "VALUES (?, ?, ?, ?, ?, ?, 'builtin')",
                (version_id, template_id, version, format, json.dumps(config, ensure_ascii=False),
                 json.dumps(matcher, ensure_ascii=False)))
            connection.execute("UPDATE template_versions SET active = 0 WHERE template_id = ?", (template_id,))
            connection.execute("UPDATE template_versions SET active = 1 WHERE id = ?", (version_id,))
        return self.get_version(version_id)

    def get_template(self, template_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone()
        return dict(row) if row else None

    def list_templates(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM templates ORDER BY created_at, id").fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _version(row) -> dict:
        result = dict(row)
        result["config"] = json.loads(result.pop("config_json"))
        result["matcher"] = json.loads(result.pop("matcher_json"))
        result["active"] = bool(result["active"])
        return result

    def create_version(self, template_id: str, format: str, config: dict, matcher: dict,
                       origin: str = "user") -> dict:
        version_id = uuid4().hex
        with self._connect() as connection:
            version = connection.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM template_versions WHERE template_id = ?",
                (template_id,)).fetchone()[0]
            connection.execute(
                "INSERT INTO template_versions(id, template_id, version, format, config_json, matcher_json, origin) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (version_id, template_id, version, format, json.dumps(config, ensure_ascii=False),
                 json.dumps(matcher, ensure_ascii=False), origin))
        return self.get_version(version_id)

    def get_version(self, version_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM template_versions WHERE id = ?", (version_id,)).fetchone()
        return self._version(row) if row else None

    def list_versions(self, template_id: str | None = None, active: bool = False) -> list[dict]:
        query = "SELECT * FROM template_versions WHERE 1=1"
        params = []
        if template_id is not None:
            query += " AND template_id = ?"
            params.append(template_id)
        if active:
            query += " AND active = 1"
        query += " ORDER BY template_id, version"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._version(row) for row in rows]

    def record_template_test(self, version_id: str, sha256: str, status: str) -> None:
        with self._connect() as connection:
            connection.execute("INSERT INTO template_tests(version_id, sha256, status) VALUES (?, ?, ?) ON CONFLICT(version_id, sha256) DO UPDATE SET status = excluded.status",
                               (version_id, sha256, status))

    def activate_version(self, version_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute("SELECT template_id FROM template_versions WHERE id = ?", (version_id,)).fetchone()
            if row is None:
                return False
            count = connection.execute("SELECT COUNT(*) FROM template_tests WHERE version_id = ? AND status = 'ok'",
                                       (version_id,)).fetchone()[0]
            if count < 2:
                return False
            connection.execute("UPDATE template_versions SET active = 0 WHERE template_id = ?", (row[0],))
            connection.execute("UPDATE template_versions SET active = 1 WHERE id = ?", (version_id,))
        return True

    @staticmethod
    def _rule_set(row) -> dict:
        result = dict(row)
        result["rules"] = json.loads(result.pop("rules_json"))
        result["active"] = bool(result["active"])
        return result

    def create_rule_set(self, rules: list[dict], origin: str = "user") -> dict:
        """Save an immutable rule table and make it the one applied to new jobs."""
        rule_set_id = uuid4().hex
        with self._connect() as connection:
            version = connection.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM category_rule_sets").fetchone()[0]
            connection.execute("UPDATE category_rule_sets SET active = 0")
            connection.execute("INSERT INTO category_rule_sets(id, version, rules_json, active, origin) VALUES (?, ?, ?, 1, ?)",
                               (rule_set_id, version, json.dumps(rules, ensure_ascii=False), origin))
        return self.get_rule_set(rule_set_id)

    def get_rule_set(self, rule_set_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM category_rule_sets WHERE id = ?", (rule_set_id,)).fetchone()
        return self._rule_set(row) if row else None

    def active_rule_set(self) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM category_rule_sets WHERE active = 1").fetchone()
        return self._rule_set(row) if row else None

    def list_rule_sets(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM category_rule_sets ORDER BY version").fetchall()
        return [self._rule_set(row) for row in rows]

    def activate_rule_set(self, rule_set_id: str) -> bool:
        with self._connect() as connection:
            if connection.execute("SELECT 1 FROM category_rule_sets WHERE id = ?", (rule_set_id,)).fetchone() is None:
                return False
            connection.execute("UPDATE category_rule_sets SET active = 0")
            connection.execute("UPDATE category_rule_sets SET active = 1 WHERE id = ?", (rule_set_id,))
        return True

    def add_correction(self, job_id: str, transaction_index: int, field: str,
                       old_value, new_value, reason: str, author: str) -> dict:
        correction_id = uuid4().hex
        with self._connect() as connection:
            connection.execute("INSERT INTO corrections(id, job_id, transaction_index, field, old_value_json, new_value_json, reason, author) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (correction_id, job_id, transaction_index, field, json.dumps(old_value, ensure_ascii=False),
                                json.dumps(new_value, ensure_ascii=False), reason, author))
            connection.execute("UPDATE jobs SET review_status = 'pending', accepted_at = NULL WHERE id = ?", (job_id,))
        return self.get_correction(correction_id)

    def get_correction(self, correction_id: str) -> dict:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM corrections WHERE id = ?", (correction_id,)).fetchone()
        result = dict(row)
        result["old_value"] = json.loads(result.pop("old_value_json"))
        result["new_value"] = json.loads(result.pop("new_value_json"))
        return result

    def list_corrections(self, job_id: str) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("SELECT id FROM corrections WHERE job_id = ? ORDER BY created_at, rowid", (job_id,)).fetchall()
        return [self.get_correction(row[0]) for row in rows]

    def accept_job(self, job_id: str) -> dict | None:
        with self._connect() as connection:
            connection.execute("UPDATE jobs SET review_status = 'accepted', accepted_at = CURRENT_TIMESTAMP WHERE id = ?", (job_id,))
        return self.get_job(job_id)
