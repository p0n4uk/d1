"""Public extraction dispatch used by the service and tests."""

from .domain import RawStatement


def extract_document(data: bytes, format: str, config: dict | None = None) -> RawStatement:
    if format == "csv":
        from .extract_csv import extract_csv
        return extract_csv(data, config)
    if format == "one_c":
        from .extract_1c import extract_1c
        return extract_1c(data, config)
    if format == "pdf":
        from .extract_pdf import extract_pdf
        return extract_pdf(data, config)
    raise ValueError("unsupported_format")
