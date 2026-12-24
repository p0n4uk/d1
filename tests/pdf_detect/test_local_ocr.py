"""OCR contract: no network or private files, synthetic image-only PDFs only."""

from decimal import Decimal
from io import BytesIO
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
import pytest

from bankstat import ocr
from bankstat.api import create_app
from bankstat.extract import extract_document
from bankstat.extract_pdf import extract_pdf
from bankstat.normalize import normalize


def raster_pdf(*, printed=False, pages=1):
    image = Image.new("RGB", (1800, 900) if printed else (600, 300), "white")
    if printed:
        font_path = Path("C:/Windows/Fonts/arial.ttf")
        if not font_path.is_file():
            pytest.skip("Optional real OCR smoke test requires Arial")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(str(font_path), 40)
        for row, fields in enumerate([["Дата", "Сумма", "Назначение"],
                                      ["01.12.2026", "1234,50", "Услуги"],
                                      ["02.12.2026", "-75,25", "Покупка"]]):
            for x, text in zip((100, 670, 1200), fields):
                draw.text((x, 140 + row * 120), text, fill="black", font=font)
    out = BytesIO()
    image.save(out, format="PDF", resolution=216 if printed else 72,
               save_all=True, append_images=[image.copy() for _ in range(pages - 1)])
    return out.getvalue()


def sample_page():
    words = []
    for y, row in [(40, ["Дата", "Сумма", "Назначение"]),
                   (80, ["01.12.2026", "1234,50", "Услуги"]),
                   (120, ["02.12.2026", "-75,25", "Покупка"])]:
        for i, (x, text) in enumerate(zip((35, 205, 405), row)):
            words.append({"text": text, "x0": x, "x1": x + 65, "top": y + i * 1.5,
                          "bottom": y + i * 1.5 + 13, "confidence": 56 if i == 2 else 95})
    return ocr.OcrPage(600, 300, words)


def test_ocr_tsv_maps_pixels_to_pdf_points_and_skips_invalid_boxes():
    data = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            "5\t1\t1\t1\t1\t1\t100\t40\t60\t20\t85.1\tСумма\n"
            "5\t1\t1\t1\t1\t2\t999\t99\t60\t20\t99\toutside\n"
            "5\t1\t1\t1\t1\t3\t0\t0\t?\t20\t99\tbad\n").encode()
    assert ocr._tsv_words(data, (1000, 500), (500, 250)) == [
        {"text": "Сумма", "x0": 50, "x1": 80, "top": 20, "bottom": 30, "confidence": 85.1}]


def test_ocr_manual_regions_preview_bound_and_request_cache(monkeypatch):
    calls = []

    def recognize(page, deadline):
        calls.append(page.page_number)
        return sample_page()

    monkeypatch.setattr(ocr, "recognize", recognize)
    data = raster_pdf(pages=3)
    with ocr.ocr_session():
        raw = extract_pdf(data, preview_pages=2)
        assert len(raw.rows) == 4 and calls == [1, 2]
        assert [issue.source.page for issue in raw.issues if issue.code == "ocr_review"] == [1, 2]
        assert "низкой уверенностью" in raw.issues[0].message
        config = {"table_strategy": "manual", "table_bbox": [10, 25, 575, 155],
                  "column_splits": [165, 365], "metadata_regions": {"period_start": [15, 70, 155, 99]}}
        manual = extract_pdf(data, config)
        assert calls == [1, 2, 3]
        assert manual.metadata["period_start"] == "01.12.2026"
        assert len(manual.rows) == 6 and manual.rows[-1].source.page == 3
        assert manual.rows[1].values["Сумма"] == "-75,25"
        assert manual.rows[1].field_sources["Сумма"].coordinates == (205, 121.5, 270, 134.5)
    extract_pdf(data, preview_pages=1)
    assert calls == [1, 2, 3, 1]


def test_ocr_absent_empty_and_timed_out(monkeypatch):
    data = raster_pdf()
    monkeypatch.setattr(ocr, "executable", lambda: None)
    unavailable = extract_document(data, "pdf")
    assert not unavailable.complete and normalize(unavailable).status == "ocr_required"
    assert any("Tesseract" in issue.message for issue in unavailable.issues)
    monkeypatch.setattr(ocr, "executable", lambda: "test-engine")

    def empty(command, **kwargs):
        assert command[1:3] == ["stdin", "stdout"]
        assert kwargs["input"].startswith(b"\x89PNG") and 0 < kwargs["timeout"] <= 30
        return subprocess.CompletedProcess(command, 0, stdout=b"level\tpage_num\n")

    monkeypatch.setattr(ocr.subprocess, "run", empty)
    assert normalize(extract_pdf(data)).status == "ocr_required"

    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired("test-engine", 1)

    monkeypatch.setattr(ocr.subprocess, "run", timed_out)
    raw = extract_pdf(data)
    assert not raw.complete and any(i.code == "pdf_timeout" for i in raw.issues)


def test_ocr_unreadable_page_never_silently_disappears(monkeypatch):
    def recognize(page, deadline):
        if page.page_number == 2:
            raise ocr.OcrError("Скан не читается")
        return sample_page()

    monkeypatch.setattr(ocr, "recognize", recognize)
    raw = extract_pdf(raster_pdf(pages=2))
    assert len(raw.rows) == 2 and not raw.complete
    assert normalize(raw).status == "partial"
    assert any(i.code == "ocr_unavailable" and i.source.page == 2 for i in raw.issues)


def test_ocr_without_header_needs_manual_layout(monkeypatch):
    pg = sample_page()
    monkeypatch.setattr(ocr, "recognize", lambda *_: pg.crop((0, 70, 600, 300)))
    raw = extract_pdf(raster_pdf())
    assert not raw.complete and not raw.rows
    assert any(i.code == "ocr_layout_required" for i in raw.issues)


def test_real_local_ocr_via_documents_api(tmp_path):
    if not ocr.executable():
        pytest.skip("Tesseract is optional")
    languages = subprocess.run([ocr.executable(), "--list-langs"], capture_output=True, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.splitlines()
    if not {b"rus", b"eng"}.issubset(languages):
        pytest.skip("Live OCR smoke needs both rus and eng models")
    data = raster_pdf(printed=True)
    with TestClient(create_app(tmp_path / "test.sqlite3", tmp_path / "sources")) as client:
        response = client.post("/api/documents", files={"file": ("sample.pdf", data, "application/pdf")})
        assert response.status_code == 201, response.text
        result = client.get("/api/jobs/" + response.json()["job_id"] + "/result").json()
    assert any(i["code"] == "ocr_review" for i in result["issues"])
    rows = result["transactions"]
    assert len(rows) == 2 and result["status"] == "ok", result["issues"]
    assert [r["fields"]["posting_date"]["normalized"] for r in rows] == ["2026-12-01", "2026-12-02"]
    assert [Decimal(r["fields"]["amount"]["normalized"]) for r in rows] == [Decimal("1234.50"), Decimal("75.25")]
    assert rows[1]["fields"]["direction"]["normalized"] == "outflow"
    source = rows[1]["fields"]["amount"]["source"]
    assert source["page"] == 1 and 200 < source["coordinates"][0] < 250
