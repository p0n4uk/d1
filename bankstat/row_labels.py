"""Shared summary-row labels for tabular extraction and normalization."""

from collections.abc import Mapping


POSTING_DATE_ALIASES = ("date", "posting date", "дата", "дата операции", "дата проводки")
DOCUMENT_DATE_ALIASES = ("document date", "дата документа", "дата док-та", "дата док.")
DOCUMENT_NUMBER_ALIASES = ("document number", "номер документа", "№ документа", "номер док-та",
                           "№ док-та", "номер док.", "№ док.")


def column_label(value: str) -> str:
    """Для сравнения заголовков убираем переносы внутри ячейки, но не меняем исходное имя поля."""
    return " ".join(value.casefold().split())


def is_total_label(value: str) -> bool:
    """Only a complete label is a total; company names and descriptions are data."""
    return value.strip().removesuffix(":").strip().casefold() in {"итого", "total"}


def _posting_date_columns(values: Mapping[str, str], config: dict | None) -> list[str]:
    mapping = (config or {}).get("column_map", {})
    if "posting_date" in mapping:
        column = mapping["posting_date"]
        return [column] if column in values else []
    used = set(mapping.values())
    return [column for column in values
            if column_label(column) in POSTING_DATE_ALIASES and column not in used]


def has_posting_date_data(values: Mapping[str, str], config: dict | None = None) -> bool:
    """Malformed dates are still operation data and must reach field validation."""
    return any(values[column].strip() and not is_total_label(values[column])
               for column in _posting_date_columns(values, config))


def is_total_row(values: Mapping[str, str], config: dict | None = None, *, label_count: int = 1) -> bool:
    date_columns = _posting_date_columns(values, config)
    labels = [*list(values.values())[:label_count], *(values[column] for column in date_columns)]
    if not any(is_total_label(value) for value in labels):
        return False
    return not has_posting_date_data(values, config)
