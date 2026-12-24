from decimal import Decimal

from fastapi.testclient import TestClient

from bankstat.api import create_app
from bankstat.extract import extract_document
from bankstat.normalize import normalize
from bankstat.validate import validate


def test_csv_dialects_encoding_multiline_and_provenance():
    data = ('Дата;Сумма;Назначение\n'
            '01.02.2026;1 234,50;"Первая строка\nвторая строка"\n').encode('cp1251')
    raw = extract_document(data, 'csv')
    statement = normalize(raw)
    assert raw.encoding == 'cp1251'
    assert len(statement.transactions) == 1
    tx = statement.transactions[0]
    assert tx.fields['amount'].normalized == Decimal('1234.50')
    assert tx.fields['amount'].raw == '1 234,50'
    assert tx.fields['amount'].source.record == 2
    assert tx.fields['purpose'].normalized == 'Первая строка\nвторая строка'


def test_csv_bad_row_keeps_good_neighbours():
    data = b'date,amount\n2026-01-01,10.25\n2026-01-02,bad\n2026-01-03,2.00\n'
    raw = extract_document(data, 'csv')
    statement = normalize(raw)
    issues = validate(statement, raw)
    assert [t.fields['amount'].normalized for t in statement.transactions] == [
        Decimal('10.25'), None, Decimal('2.00')]
    assert any(i.code == 'invalid_amount' and i.source.record == 3 for i in issues)
    assert statement.status == 'partial'


def test_unsigned_csv_uses_explicit_transaction_type_and_source():
    data = ('Date;Type;Amount;Payee\n'
            '2026-01-01;Списание;12,50;Получатель А\n'
            '2026-01-02;Поступление;50,00;Получатель Б\n').encode('utf-8')
    statement = normalize(extract_document(data, 'csv'), {'unsigned_direction': 'unknown'})
    assert statement.status == 'ok'
    assert [tx.fields['direction'].normalized for tx in statement.transactions] == ['outflow', 'inflow']
    assert statement.transactions[0].fields['direction'].raw == 'Списание'
    assert statement.transactions[0].fields['direction'].source.column == 'Type'
    assert statement.transactions[0].fields['amount'].normalized == Decimal('12.50')


def test_csv_custom_direction_values_and_conflicting_sign():
    data = b'Date;Code;Amount\n2026-01-01;D;12.50\n2026-01-02;C;-3.00\n'
    config = {'delimiter': ';', 'column_map': {'direction': 'Code'},
              'direction_values': {'outflow': ['D'], 'inflow': ['C']},
              'unsigned_direction': 'unknown'}
    statement = normalize(extract_document(data, 'csv', config), config)
    assert statement.transactions[0].fields['direction'].normalized == 'outflow'
    assert statement.transactions[1].fields['direction'].normalized is None
    assert any(issue.code == 'direction_conflict' for issue in statement.issues)
    assert statement.status == 'partial'


def test_unknown_direction_does_not_fall_back_to_positive_amount():
    data = b'date,type,amount\n2026-01-01,unmapped,10.00\n'
    statement = normalize(extract_document(data, 'csv'))
    assert statement.transactions[0].fields['direction'].normalized is None
    assert any(issue.code == 'invalid_direction' for issue in statement.issues)
    assert statement.status == 'partial'


def test_unsigned_amount_rule_and_zero_filled_side_columns():
    data = b'date,amount,income,expense\n2026-01-01,10.00,0,10.00\n'
    statement = normalize(extract_document(data, 'csv'), {'unsigned_direction': 'unknown'})
    assert statement.status == 'ok'
    assert statement.transactions[0].fields['direction'].normalized == 'outflow'
    no_side = normalize(extract_document(b'date,amount\n2026-01-01,10.00\n', 'csv'),
                        {'unsigned_direction': 'unknown'})
    assert any(issue.code == 'direction_unresolved' for issue in no_side.issues)
    assert no_side.status == 'partial'


def test_csv_finds_header_after_preamble_and_skips_total():
    data = ('Выписка за февраль\nДата;Сумма;Назначение\n'
            '01.02.2026;2,00;Платеж\nИтого;2,00;\n').encode('utf-8')
    raw = extract_document(data, 'csv')
    statement = normalize(raw)
    assert raw.headers == ['Дата', 'Сумма', 'Назначение']
    assert len(statement.transactions) == 1
    assert statement.transactions[0].fields['amount'].normalized == Decimal('2.00')
    assert len(raw.total_rows) == 1
    assert statement.totals['amount'].normalized == Decimal('2.00')


def test_csv_explicit_encoding_error_is_reported():
    raw = extract_document(b'date,amount\n\xff,1\n', 'csv', {'encoding': 'utf-8'})
    assert any(issue.code == 'invalid_encoding' for issue in raw.issues)
    assert normalize(raw).status == 'error'


def test_csv_multiple_accounts_require_selection():
    raw = extract_document(b'date,amount,account\n2026-01-01,1,001\n2026-01-02,2,002\n', 'csv')
    statement = normalize(raw)
    assert statement.account is None
    assert any(issue.code == 'multiple_accounts' for issue in statement.issues)
    assert normalize(raw, account='002').account == '002'


def test_csv_selected_account_excludes_other_account_and_balance_is_not_applicable():
    data = (b'date,amount,account,currency\n'
            b'2026-02-01,3.00,001,RUB\n2026-02-01,7.00,002,RUB\n')
    raw = extract_document(data, 'csv')
    raw.metadata.update({'opening_balance': '10.00', 'closing_balance': '13.00',
                         'period_start': '2026-02-01', 'period_end': '2026-02-01'})
    statement = normalize(raw, account='001')
    assert [tx.fields['account'].normalized for tx in statement.transactions] == ['001']
    assert statement.status == 'partial'
    assert any(issue.code == 'mixed_accounts' for issue in statement.issues)
    assert any(issue.code == 'balance_not_applicable' for issue in statement.issues)
    assert not any(issue.code == 'balance_ok' for issue in statement.issues)


def test_csv_extra_cell_does_not_create_trusted_transaction():
    data = (b'date,amount\n2026-01-01,1.00\n'
            b'2026-01-02,1,234.50\n2026-01-03,2.00\n')
    raw = extract_document(data, 'csv')
    statement = normalize(raw)
    assert [tx.fields['amount'].normalized for tx in statement.transactions] == [Decimal('1.00'), Decimal('2.00')]
    assert any(issue.code == 'column_count_mismatch' and issue.source.record == 3 for issue in statement.issues)
    assert statement.status == 'partial'


def test_one_c_sections_and_account_direction():
    data = ('1CClientBankExchange\nВерсияФормата=1.03\nРасчСчет=00123\n'
            'СекцияДокумент=Платежное поручение\nНомер=007\nДата=01.02.2026\nДатаСписано=01.02.2026\n'
            'Сумма=12,50\nПлательщикСчет=00123\nПолучательСчет=00999\n'
            'НазначениеПлатежа=Товар=договор\nКонецДокумента\nКонецФайла\n').encode('cp1251')
    raw = extract_document(data, 'one_c')
    statement = normalize(raw, account='00123')
    assert len(statement.transactions) == 1
    tx = statement.transactions[0]
    assert tx.fields['document_number'].normalized == '007'
    assert tx.fields['amount'].normalized == Decimal('12.50')
    assert tx.fields['direction'].normalized == 'outflow'
    assert tx.fields['purpose'].raw == 'Товар=договор'
    assert statement.account == '00123'


def test_one_c_selected_account_excludes_other_account():
    data = ('1CClientBankExchange\nРасчСчет=001\nРасчСчет=002\n'
            'СекцияДокумент=Поручение\nДата=01.02.2026\nСумма=1\n'
            'ПлательщикСчет=001\nПолучательСчет=009\nКонецДокумента\n'
            'СекцияДокумент=Поручение\nДата=01.02.2026\nСумма=2\n'
            'ПлательщикСчет=002\nПолучательСчет=009\nКонецДокумента\nКонецФайла\n').encode('utf-8')
    statement = normalize(extract_document(data, 'one_c'), account='001')
    assert len(statement.transactions) == 1
    assert statement.transactions[0].fields['payer_account'].normalized == '001'
    assert statement.status == 'partial'
    assert any(issue.code == 'mixed_accounts' for issue in statement.issues)


def test_one_c_unclosed_section_is_diagnostic():
    raw = extract_document('1CClientBankExchange\nСекцияДокумент=Платежное поручение\nСумма=1\n'.encode('utf-8'), 'one_c')
    statement = normalize(raw)
    issues = validate(statement, raw)
    assert any(i.code == 'unclosed_section' for i in issues)
    assert statement.status == 'partial'


def test_one_c_unknown_section_boundary_is_reported():
    raw = extract_document('1CClientBankExchange\nСекцияПакет=1\nКонецФайла\n'.encode('utf-8'), 'one_c')
    assert any(issue.code == 'unknown_section' for issue in raw.issues)


def test_one_c_metadata_source_and_nested_section_preserve_partial_row():
    data = ('1CClientBankExchange\nРасчСчет=0001\nСекцияДокумент=Поручение\n'
            'Сумма=1\nСекцияДокумент=Поручение\nСумма=2\n'
            'КонецДокумента\nКонецФайла\n').encode('utf-8')
    raw = extract_document(data, 'one_c')
    statement = normalize(raw)
    assert len(statement.transactions) == 2
    assert statement.metadata['РасчСчет'].source.line == 2
    assert statement.transactions[0].fields['amount'].normalized == Decimal('1')
    assert any(issue.code == 'unclosed_section' for issue in statement.issues)


def test_one_c_period_and_balances_are_normalized():
    data = ('1CClientBankExchange\nРасчСчет=0001\nДатаНачала=01.02.2026\n'
            'ДатаКонца=28.02.2026\nНачальныйОстаток=10,00\n'
            'КонечныйОстаток=12,50\nКонецФайла\n').encode('utf-8')
    statement = normalize(extract_document(data, 'one_c'))
    assert statement.metadata['period_start'].normalized.isoformat() == '2026-02-01'
    assert statement.metadata['period_end'].normalized.isoformat() == '2026-02-28'
    assert statement.metadata['opening_balance'].normalized == Decimal('10.00')
    assert statement.metadata['closing_balance'].normalized == Decimal('12.50')


def test_api_upload_persists_result_and_hash(tmp_path):
    app = create_app(tmp_path / 'data.sqlite3', tmp_path / 'sources')
    with TestClient(app) as client:
        response = client.post('/api/documents', files={'file': ('sample.csv', b'date,amount\n2026-01-01,1.25\n', 'text/csv')})
        assert response.status_code == 201, response.text
        payload = response.json()
        assert len(payload['sha256']) == 64
        result = client.get(f"/api/jobs/{payload['job_id']}/result")
        assert result.status_code == 200
        assert result.json()['transactions'][0]['fields']['amount']['normalized'] == '1.25'
    with TestClient(create_app(tmp_path / 'data.sqlite3', tmp_path / 'sources')) as client:
        assert client.get(f"/api/jobs/{payload['job_id']}/result").status_code == 200


def test_api_rejects_file_over_limit(tmp_path):
    with TestClient(create_app(tmp_path / 'data.sqlite3', tmp_path / 'sources')) as client:
        response = client.post('/api/documents', files={'file': ('big.csv', b'x' * (10 * 1024 * 1024 + 1), 'text/csv')})
        assert response.status_code == 413
        assert response.json()['detail']['code'] == 'file_too_large'
