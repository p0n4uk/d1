"""PDF regression tests on generated words only."""
from decimal import Decimal
from types import SimpleNamespace


from bankstat.normalize import normalize
from bankstat.pdf_layouts import PdfStatement, extract_recognised


def _page(lines):
    words = [{"text": value, "top": y, "bottom": y + 8, "x0": x, "x1": x + 5}
             for y, row in enumerate(lines, start=1) for x, value in row]
    for w in words:
        w["top"] *= 12
        w["bottom"] = w["top"] + 8
    return SimpleNamespace(width=600, extract_words=lambda **kwargs: words)


def test_printed_suffix_is_not_a_positive_unsigned_amount():
    raw = PdfStatement("pdf", marker_text="Buchung Valuta Buchungstext Betrag EUR")
    page = _page([[(30, "Buchung"), (100, "Valuta"), (160, "Buchungstext"), (500, "Betrag"), (540, "EUR")],
                  [(30, "01.03.2026"), (100, "02.03.2026"), (160, "A"), (500, "1.200,50-")],
                  [(30, "03.03.2026"), (100, "04.03.2026"), (160, "B"), (500, "0,10+")],
                  [(30, "04.03.2026"), (100, "04.03.2026"), (160, "C"), (500, "10,00")]])
    assert extract_recognised(raw, [page], lambda: None)
    statement = normalize(raw)
    debit, credit, clipped = [tx.fields for tx in statement.transactions]
    assert debit["amount"].raw == "1.200,50-" and debit["amount"].normalized == Decimal("1200.50")
    assert str(debit["posting_date"].normalized) == "2026-03-01"
    assert debit["direction"].normalized == "outflow"
    assert credit["direction"].normalized == "inflow"
    assert clipped["amount"].normalized is None and "direction" not in clipped
    assert statement.status == "partial"


def test_continuations_do_not_create_payments_or_hide_orphan_amounts():
    raw = PdfStatement("pdf", marker_text="Date Libellé Débit Crédit")
    page = _page([[(30, "Date"), (105, "Libellé"), (440, "Débit"), (520, "Crédit")],
                  [(30, "02/03/2026"), (105, "A"), (425, "2"), (435, "030,40")],
                  [(105, "B")], [(520, "5,55")]])
    assert extract_recognised(raw, [page], lambda: None)
    assert len(raw.rows) == 1
    assert normalize(raw).transactions[0].fields["purpose"].normalized == "A\nB"
    assert normalize(raw).transactions[0].fields["amount"].normalized == Decimal("2030.40")
    assert not raw.complete and any(i.code == "pdf_layout_uncertain" for i in raw.issues)


def test_rouble_dash_is_profile_specific_and_grouping_must_be_valid():
    raw = PdfStatement("pdf", money_style="bilingual")
    assert raw.number_text("10,020-15") == "10020.15"
    assert raw.number_text("10,02-15") == ""
    assert raw.number_text("1 23.45") == ""
    assert PdfStatement("pdf").number_text("10,020-15") == "10,020-15"
