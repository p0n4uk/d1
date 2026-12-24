"""Public PDF, classification and balance seams on synthetic documents."""

from decimal import Decimal

from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.detect import detect_format, rank_templates
from bankstat.domain import RawStatement
from bankstat.extract import extract_document
from bankstat.normalize import normalize


def make_pdf(pages, metadata_lines=(), ruled=True):
    """Small text PDF with optional table lines; no fixture generator dependency."""
    objects = [None, b"<< /Type /Catalog /Pages 2 0 R >>", None,
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    page_ids = []
    for page_index, rows in enumerate(pages):
        content = []
        table_top = 700 if page_index == 0 and metadata_lines else 760
        if page_index == 0:
            for line_index, value in enumerate(metadata_lines):
                content.append(f"BT /F1 9 Tf 50 {795 - line_index * 9} Td ({value}) Tj ET".encode())
        for index, cells in enumerate(rows):
            y = table_top - index * 25
            if ruled:
                content.append(f"50 {y - 8} m 550 {y - 8} l S".encode())
            for column, value in enumerate(cells):
                x = [50, 160, 270, 370][column]
                escaped = value.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
                content.append(f"BT /F1 10 Tf {x + 3} {y} Td ({escaped}) Tj ET".encode())
        bottom = table_top - len(rows) * 25 + 17
        if ruled:
            for x in (50, 160, 270, 370, 550):
                content.append(f"{x} {bottom} m {x} {table_top + 17} l S".encode())
            content.append(f"50 {table_top + 17} m 550 {table_top + 17} l S".encode())
        stream = b"\n".join(content)
        stream_id = len(objects)
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page_id = len(objects)
        page_ids.append(page_id)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 3 0 R >> >> /Contents {stream_id} 0 R >>".encode())
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(f'{n} 0 R' for n in page_ids)}] /Count {len(page_ids)} >>".encode()
    result = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects[1:], 1):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(result)
    result.extend(f"xref\n0 {len(objects)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(f"trailer\n<< /Size {len(objects)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF".encode())
    return bytes(result)


def test_pdf_text_table_provenance_repeat_total_and_continuation():
    pdf = make_pdf([
        [['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-01', '12.50', 'First', '001'],
         ['', '', 'continued', ''], ['Total', '12.50', '', '']],
        [['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-02', '-2.00', 'Second', '001']]
    ])
    raw = extract_document(pdf, 'pdf', {'join_continuations': True})
    statement = normalize(raw)
    assert len(statement.transactions) == 2
    assert statement.transactions[0].fields['purpose'].normalized == 'First\ncontinued'
    assert statement.transactions[0].fields['amount'].normalized == Decimal('12.50')
    assert statement.transactions[1].fields['direction'].normalized == 'outflow'
    assert statement.transactions[1].fields['amount'].source.page == 2
    assert statement.transactions[1].fields['amount'].source.coordinates is not None
    assert len(raw.total_rows) == 1


def test_pdf_unruled_table_auto_falls_back_to_text_positions():
    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'],
                     ['2026-02-01', '12.50', 'First', '001'],
                     ['2026-02-02', '-2.00', 'Second', '001']]], ruled=False)
    raw = extract_document(pdf, 'pdf')
    statement = normalize(raw)
    assert raw.headers == ['Date', 'Amount', 'Purpose', 'Account']
    assert len(statement.transactions) == 2
    assert statement.transactions[1].fields['direction'].normalized == 'outflow'
    assert statement.transactions[1].fields['amount'].source.coordinates is not None
    lines_only = extract_document(pdf, 'pdf', {'table_strategy': 'lines'})
    assert not lines_only.rows


def test_visual_pdf_page_and_manual_boundaries_match_extracted_columns(tmp_path):
    import json

    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'],
                     ['2026-02-01', '12.50', 'First', '001'],
                     ['2026-02-02', '-2.00', 'Second', '001']]], ruled=False)
    config = {'table_strategy': 'manual', 'table_bbox': [45, 20, 555, 130],
              'column_splits': [160, 270, 370]}
    with TestClient(create_app(tmp_path / 'db.sqlite3', tmp_path / 'sources')) as client:
        image = client.post('/api/pdf/page', data={'page': '1'},
                            files={'file': ('statement.pdf', pdf, 'application/pdf')})
        assert image.status_code == 200, image.text
        assert image.content.startswith(b'\x89PNG\r\n\x1a\n')
        assert image.headers['x-pdf-width'] == '600.0'
        assert image.headers['x-pdf-height'] == '800.0'
        assert image.headers['x-pdf-pages'] == '1'
        assert client.post('/api/pdf/page', data={'page': '2'},
                           files={'file': ('statement.pdf', pdf, 'application/pdf')}).status_code == 422
        structure = client.post('/api/structure-preview', data={'config': json.dumps(config)},
                                files={'file': ('statement.pdf', pdf, 'application/pdf')})
        assert structure.status_code == 200, structure.text
        assert structure.json()['headers'] == ['Date', 'Amount', 'Purpose', 'Account']
        assert structure.json()['rows'][0]['values']['Amount'] == '12.50'
        preview = client.post('/api/templates/preview', data={'format': 'pdf', 'config': json.dumps(config)},
                              files={'file': ('statement.pdf', pdf, 'application/pdf')})
        assert preview.status_code == 200, preview.text
        assert preview.json()['status'] == 'ok'
        fields = preview.json()['result']['transactions'][1]['fields']
        assert fields['amount']['normalized'] == '2.00'
        assert fields['direction']['normalized'] == 'outflow'
        assert fields['amount']['source']['coordinates'][0] >= 160
        assert not list((tmp_path / 'sources').iterdir())
        invalid = client.post('/api/templates/preview', data={'format': 'pdf', 'config': json.dumps({
            **config, 'column_splits': [270, 160]})},
            files={'file': ('statement.pdf', pdf, 'application/pdf')})
        assert invalid.status_code == 422


def test_manual_pdf_without_header_uses_positional_field_mapping(tmp_path):
    import json

    pdf = make_pdf([[['2026-02-01', 'Recipient A', '12.50', 'Memo A'],
                     ['2026-02-02', 'Recipient B', '-2.00', 'Memo B']]], ruled=False)
    config = {'table_strategy': 'manual', 'table_bbox': [45, 20, 555, 110],
              'column_splits': [160, 270, 370],
              'column_map': {'posting_date': 'Столбец 1', 'payee': 'Столбец 2',
                             'amount': 'Столбец 3', 'purpose': 'Столбец 4'}}
    with TestClient(create_app(tmp_path / 'db.sqlite3', tmp_path / 'sources')) as client:
        preview = client.post('/api/templates/preview', data={'format': 'pdf', 'config': json.dumps(config)},
                              files={'file': ('no-header.pdf', pdf, 'application/pdf')})
        assert preview.status_code == 200, preview.text
        assert preview.json()['status'] == 'ok'
        assert preview.json()['headers'] == ['Столбец 1', 'Столбец 2', 'Столбец 3', 'Столбец 4']
        second = preview.json()['result']['transactions'][1]['fields']
        assert second['payee']['normalized'] == 'Recipient B'
        assert second['amount']['normalized'] == '2.00'
        assert second['direction']['normalized'] == 'outflow'


def test_pdf_scan_and_page_limit_are_diagnostics():
    scan = make_pdf([[]])
    assert any(i.code == 'ocr_required' for i in extract_document(scan, 'pdf').issues)
    many = make_pdf([[] for _ in range(151)])
    raw = extract_document(many, 'pdf')
    assert any(i.code == 'page_limit_exceeded' for i in raw.issues)
    assert not raw.complete


def test_content_detection_and_ambiguous_template_ranking():
    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-01', '1', 'A', '001']]])
    detection = detect_format(pdf, 'wrong.csv')
    assert detection['format'] == 'pdf'
    assert 'pdf_signature' in detection['matched']
    preview = extract_document(pdf, 'pdf')
    versions = [
        {'id': 'v1', 'format': 'pdf', 'matcher': {'headers': ['Date', 'Amount']}},
        {'id': 'v2', 'format': 'pdf', 'matcher': {'headers': ['Date', 'Amount']}}
    ]
    result = rank_templates(preview, versions)
    assert result['selected'] is None
    assert result['reason'] == 'ambiguous'
    assert [c['id'] for c in result['candidates']] == ['v1', 'v2']
    assert result['candidates'][0]['matched']


def test_balance_check_valid_and_not_applicable():
    csv = b'date,amount,account,currency\n2026-02-01,3.00,001,RUB\n2026-02-02,-1.00,001,RUB\n'
    raw = extract_document(csv, 'csv')
    raw.metadata.update({'opening_balance': '10.00', 'closing_balance': '12.00',
                         'period_start': '2026-02-01', 'period_end': '2026-02-02'})
    statement = normalize(raw)
    assert any(i.code == 'balance_ok' for i in statement.issues)
    raw.complete = False
    assert any(i.code == 'balance_not_applicable' for i in normalize(raw).issues)


def test_api_pdf_content_detects_wrong_extension(tmp_path):
    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-01', '1', 'A', '001']]])
    with TestClient(create_app(tmp_path / 'db.sqlite3', tmp_path / 'sources')) as client:
        response = client.post('/api/documents', files={'file': ('wrong.csv', pdf, 'text/csv')})
        assert response.status_code == 201, response.text
        assert response.json()['format'] == 'pdf'


def test_api_detect_reports_ambiguous_candidates(tmp_path):
    import json

    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-01', '1', 'A', '001']]])
    versions = [{'id': 'v1', 'format': 'pdf', 'matcher': {'headers': ['Date', 'Amount']}},
                {'id': 'v2', 'format': 'pdf', 'matcher': {'headers': ['Date', 'Amount']}}]
    with TestClient(create_app(tmp_path / 'db.sqlite3', tmp_path / 'sources')) as client:
        response = client.post('/api/detect', data={'versions': json.dumps(versions)},
                               files={'file': ('wrong.csv', pdf, 'text/csv')})
        assert response.status_code == 200, response.text
        assert response.json()['format'] == 'pdf'
        assert response.json()['selection']['reason'] == 'ambiguous'
        assert response.json()['selection']['selected'] is None


def test_api_scan_status_requires_ocr(tmp_path):
    with TestClient(create_app(tmp_path / 'db.sqlite3', tmp_path / 'sources')) as client:
        response = client.post('/api/documents', files={'file': ('scan.pdf', make_pdf([[]]), 'application/pdf')})
        assert response.status_code == 201, response.text
        assert response.json()['status'] == 'ocr_required'


def test_pdf_metadata_labels_enable_balance_control():
    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'],
                     ['2026-02-01', '3.00', 'Credit', '001'],
                     ['2026-02-02', '-1.00', 'Debit', '001']]],
                   metadata_lines=['Opening: 10.00', 'Closing: 12.00',
                                   'Start: 2026-02-01', 'End: 2026-02-02',
                                   'Currency: RUB'])
    raw = extract_document(pdf, 'pdf', {'metadata_labels': {
        'opening_balance': 'Opening:', 'closing_balance': 'Closing:',
        'period_start': 'Start:', 'period_end': 'End:', 'currency': 'Currency:'}})
    statement = normalize(raw)
    assert statement.metadata['opening_balance'].normalized == Decimal('10.00')
    assert statement.metadata['opening_balance'].source.page == 1
    assert statement.metadata['opening_balance'].source.coordinates is not None
    assert any(issue.code == 'balance_ok' for issue in statement.issues)


def test_unruled_pdf_preamble_with_metadata_labels_is_accepted(tmp_path):
    import json

    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'],
                     ['2026-02-01', '3.00', 'Credit', '001'],
                     ['2026-02-02', '-1.00', 'Debit', '001']]],
                   metadata_lines=['Opening: 10.00', 'Closing: 12.00',
                                   'Income: 3.00', 'Expense: 1.00',
                                   'Start: 2026-02-01', 'End: 2026-02-02',
                                   'Currency: RUB'], ruled=False)
    config = {'table_strategy': 'text', 'metadata_labels': {
        'opening_balance': 'Opening:', 'closing_balance': 'Closing:',
        'total_income': 'Income:', 'total_expense': 'Expense:',
        'period_start': 'Start:', 'period_end': 'End:', 'currency': 'Currency:'}}
    with TestClient(create_app(tmp_path / 'db.sqlite3', tmp_path / 'sources')) as client:
        preview = client.post('/api/templates/preview', data={'format': 'pdf', 'config': json.dumps(config)},
                              files={'file': ('unruled.pdf', pdf, 'application/pdf')})
        assert preview.status_code == 200, preview.text
        assert preview.json()['status'] == 'ok'
        assert preview.json()['transactions_count'] == 2
        assert any(issue['code'] == 'balance_ok' for issue in preview.json()['issues'])
        assert any(issue['code'] == 'turnover_ok' for issue in preview.json()['issues'])


def test_template_cannot_activate_on_two_reconciliation_failures(tmp_path):
    config = {'table_strategy': 'text', 'metadata_labels': {
        'opening_balance': 'Opening:', 'closing_balance': 'Closing:',
        'total_income': 'Income:', 'total_expense': 'Expense:',
        'period_start': 'Start:', 'period_end': 'End:', 'currency': 'Currency:'}}
    with TestClient(create_app(tmp_path / 'db.sqlite3', tmp_path / 'sources')) as client:
        template = client.post('/api/templates', json={'name': 'Проверка оборотов'}).json()
        version = client.post(f"/api/templates/{template['id']}/versions", json={
            'format': 'pdf', 'config': config,
            'matcher': {'headers': ['Date', 'Amount', 'Purpose', 'Account']}}).json()
        for day in (1, 2):
            pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'],
                             [f'2026-02-0{day}', '3.00', 'Credit', '001']]],
                           metadata_lines=['Opening: 10.00', 'Closing: 13.00',
                                           'Income: 4.00', 'Expense: 0.00',
                                           'Start: 2026-02-01', 'End: 2026-02-28',
                                           'Currency: RUB'], ruled=False)
            report = client.post(f"/api/template-versions/{version['id']}/test",
                                 files={'file': (f'bad-{day}.pdf', pdf, 'application/pdf')})
            assert report.status_code == 200, report.text
            assert report.json()['status'] == 'partial'
            assert any(issue['code'] == 'turnover_mismatch' for issue in report.json()['issues'])
        assert client.post(f"/api/template-versions/{version['id']}/activate").status_code == 409


def test_api_pdf_accepts_declarative_config(tmp_path):
    import json

    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-01', '1', 'A', '001']]],
                   metadata_lines=['Currency: RUB'])
    config = {'metadata_labels': {'currency': 'Currency:'}}
    with TestClient(create_app(tmp_path / 'db.sqlite3', tmp_path / 'sources')) as client:
        response = client.post('/api/documents', data={'config': json.dumps(config)},
                               files={'file': ('sample.pdf', pdf, 'application/pdf')})
        assert response.status_code == 201, response.text
        result = client.get(f"/api/jobs/{response.json()['job_id']}/result").json()
        assert result['metadata']['currency']['raw'] == 'RUB'


def test_pdf_processing_timeout_is_diagnostic():
    pdf = make_pdf([[['Date', 'Amount', 'Purpose', 'Account'],
                     ['2026-02-01', '1', 'A', '001']]])
    raw = extract_document(pdf, 'pdf', {'timeout_seconds': 0})
    assert not raw.complete
    assert any(issue.code == 'pdf_timeout' and issue.severity == 'error'
               for issue in raw.issues)
    assert normalize(raw).status == 'error'


def test_missing_required_header_prevents_auto_selection_at_high_score():
    preview = RawStatement(format='pdf', headers=['Date', 'Amount', 'Purpose'])
    version = {'id': 'strict', 'format': 'pdf',
               'matcher': {'headers': ['Date', 'Amount', 'Purpose', 'Account']}}
    ranking = rank_templates(preview, [version])
    assert ranking['candidates'][0]['score'] == 0.8
    assert 'header:account' in ranking['candidates'][0]['missing']
    assert ranking['selected'] is None


def test_pdf_changed_header_order_preserves_amount_mapping():
    pdf = make_pdf([
        [['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-01', '1.00', 'First', '001']],
        [['Amount', 'Date', 'Purpose', 'Account'], ['100.00', '2026-02-02', 'Second', '001']]
    ])
    raw = extract_document(pdf, 'pdf')
    statement = normalize(raw)
    assert len(statement.transactions) == 2
    assert statement.transactions[1].fields['amount'].normalized == Decimal('100.00')
    assert statement.transactions[1].fields['amount'].source.page == 2


def test_pdf_blank_later_page_marks_incomplete_with_page_diagnostic():
    pdf = make_pdf([
        [['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-01', '1.00', 'First', '001']],
        []
    ])
    raw = extract_document(pdf, 'pdf')
    assert len(raw.rows) == 1
    assert not raw.complete
    assert any(issue.code == 'pdf_page_without_text' and issue.source.page == 2
               for issue in raw.issues)


def test_pdf_cross_page_join_preserves_second_page_source():
    pdf = make_pdf([
        [['Date', 'Amount', 'Purpose', 'Account'], ['2026-02-01', '1.00', 'First', '001']],
        [['Date', 'Amount', 'Purpose', 'Account'], ['', '', 'continued', '']]
    ])
    raw = extract_document(pdf, 'pdf', {'join_continuations': True, 'join_across_pages': True})
    statement = normalize(raw)
    assert statement.transactions[0].fields['purpose'].raw == 'First\ncontinued'
    joined = [issue for issue in statement.issues if issue.code == 'pdf_continuation_joined']
    assert len(joined) == 1
    assert joined[0].source.page == 2
    assert joined[0].source.coordinates is not None


def test_stored_pdf_page_renders_requested_page_only_and_checks_integrity(tmp_path):
    from io import BytesIO

    from PIL import Image

    # Page 2 alone contains text in the last column. Check pixels, not just page labels.
    header = ['Date', 'Amount', 'Purpose', 'Account']
    pdf = make_pdf([
        [header, ['2026-02-01', '12.50', 'First', '']],
        [header, ['2026-02-02', '-2.00', 'Second', '000123456789']],
    ])
    sources = tmp_path / 'sources'
    with TestClient(create_app(tmp_path / 'db.sqlite3', sources)) as client:
        saved = client.post('/api/documents', files={'file': ('statement.pdf', pdf)})
        assert saved.status_code == 201
        pages = f"/api/documents/{saved.json()['document_id']}/pages"
        for number in (1, 2):
            image = client.get(f'{pages}/{number}')
            assert image.status_code == 200
            assert image.headers['content-type'] == 'image/png'
            assert image.headers['cache-control'] == 'no-store'
            assert image.headers['x-pdf-pages'] == '2'
            assert float(image.headers['x-pdf-width']) == 600
            assert float(image.headers['x-pdf-height']) == 800
            with Image.open(BytesIO(image.content)) as page:
                scale = page.width / 600
                box = tuple(round(v * scale) for v in (372, 53, 500, 70))
                has_ink = page.crop(box).convert('L').getextrema()[0] < 128
                assert has_ink == (number == 2)
        assert client.get(f'{pages}/0').status_code == 422
        assert client.get(f'{pages}/3').status_code == 422
        assert client.get('/api/documents/missing/pages/1').status_code == 404
        next(sources.iterdir()).write_bytes(b'tampered')
        assert client.get(f'{pages}/1').status_code == 409
        csv = client.post('/api/documents', files={'file': ('data.csv', b'Date;Amount\n2026-02-02;5.00\n')})
        assert csv.status_code == 201
        assert client.get(f"/api/documents/{csv.json()['document_id']}/pages/1").status_code == 422
