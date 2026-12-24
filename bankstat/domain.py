"""Data shared by extraction, normalization and storage."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any


SCHEMA_VERSION = "1"


@dataclass
class SourceRef:
    kind: str
    record: int | None = None
    line: int | None = None
    page: int | None = None
    column: str | None = None
    coordinates: tuple[float, float, float, float] | None = None


@dataclass
class FieldValue:
    raw: str | None
    normalized: str | Decimal | date | None
    source: SourceRef
    transformations: list[str] = field(default_factory=list)


@dataclass
class Issue:
    code: str
    severity: str
    scope: str
    message: str
    source: SourceRef | None = None


@dataclass
class RawRow:
    values: dict[str, str]
    source: SourceRef
    field_sources: dict[str, SourceRef] = field(default_factory=dict)


@dataclass
class RawStatement:
    format: str
    headers: list[str] = field(default_factory=list)
    rows: list[RawRow] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    encoding: str | None = None
    complete: bool = True
    accounts: list[str] = field(default_factory=list)
    metadata_sources: dict[str, SourceRef] = field(default_factory=dict)
    total_rows: list[RawRow] = field(default_factory=list)
    account_sections: list[RawRow] = field(default_factory=list)
    marker_text: str = ""


@dataclass
class Transaction:
    fields: dict[str, FieldValue]
    source: SourceRef


@dataclass
class Statement:
    format: str
    account: str | None
    transactions: list[Transaction]
    metadata: dict[str, FieldValue] = field(default_factory=dict)
    totals: dict[str, FieldValue] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    status: str = "ok"
    schema_version: str = SCHEMA_VERSION


def to_dict(value: Any) -> Any:
    """JSON-safe representation with money and identifiers preserved as strings."""
    from dataclasses import fields, is_dataclass

    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if is_dataclass(value):
        return {item.name: to_dict(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, dict):
        return {key: to_dict(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_dict(item) for item in value]
    return value
