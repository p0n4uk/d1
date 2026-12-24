"""Учебные PDF проверяются отдельно от рабочей базы."""
from decimal import Decimal
from io import BytesIO

import pdfplumber

from bankstat.demo import OWNER, PDF_EXERCISES, write_examples
from bankstat.extract_pdf import extract_pdf
from bankstat.normalize import normalize


def test_manual_pdf_has_separate_first_page_and_control_values(tmp_path):
    write_examples(tmp_path)
    data = (tmp_path / PDF_EXERCISES[0]["file"]).read_bytes()
    config = {
        "table_strategy": "manual", "table_bbox": [42, 94, 560, 161],
        "first_page_bbox": [42, 264, 560, 360], "column_splits": [155, 305],
        "column_map": {"posting_date": "Date", "amount": "Amount", "purpose": "Purpose"},
        "unsigned_direction": "inflow",
        "metadata_regions": {
            "account": {"bbox": [35, 83, 295, 105], "page": 1},
            "currency": {"bbox": [384, 83, 417, 105], "page": 1},
            "period_start": {"bbox": [35, 109, 295, 131], "page": 1},
            "period_end": {"bbox": [325, 109, 560, 131], "page": 1},
            "opening_balance": {"bbox": [35, 135, 295, 157], "page": 1},
            "closing_balance": {"bbox": [325, 135, 560, 157], "page": 1},
            "total_income": {"bbox": [35, 161, 295, 183], "page": 1},
            "total_expense": {"bbox": [325, 161, 560, 183], "page": 1},
        },
    }
    result = normalize(extract_pdf(data, config), config)
    assert result.status == "ok" and result.account == OWNER
    assert [tx.source.page for tx in result.transactions] == [1, 1, 2]
    assert [tx.fields["amount"].normalized for tx in result.transactions] == list(map(Decimal, ("15000", "3000", "150")))
    assert [tx.fields["direction"].normalized for tx in result.transactions] == ["inflow", "outflow", "outflow"]
    assert result.metadata["currency"].normalized == "RUB"
    assert result.metadata["closing_balance"].normalized == Decimal("21850")
    assert {"balance_ok", "turnover_ok"} <= {issue.code for issue in result.issues}
    config.pop("first_page_bbox")
    incomplete = normalize(extract_pdf(data, config), config)
    assert [tx.fields["amount"].normalized for tx in incomplete.transactions
            if tx.fields.get("amount")] != list(map(Decimal, ("15000", "3000", "150")))


def test_ocr_demo_is_a_real_image_only_pdf(tmp_path):
    write_examples(tmp_path)
    data = (tmp_path / PDF_EXERCISES[1]["file"]).read_bytes()
    with pdfplumber.open(BytesIO(data)) as pdf:
        assert len(pdf.pages) == 1
        assert pdf.pages[0].images and not pdf.pages[0].chars
