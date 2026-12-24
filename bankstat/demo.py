"""Воспроизводимые учебные примеры без чтения пользовательских выписок."""
from pathlib import Path

OWNER = "40702810900000000001"
CUSTOMER = "40702810200000000002"
LANDLORD = "40702810500000000003"
BANK = "40702810800000000004"

# Для учебных документов используем вымышленные ИНН.
SYNTHETIC_INNS = {OWNER: "0000000018", CUSTOMER: "0000000025",
                  LANDLORD: "0000000032", BANK: "0000000040"}

CSV_CONFIG = {
    "delimiter": ";", "date_format": "%d.%m.%Y", "unsigned_direction": "inflow",
    "column_map": {"posting_date": "Дата записи", "amount": "Оборот",
                   "purpose": "Содержание", "account": "Счет",
                   "currency": "Валюта", "document_number": "Документ"},
}
CASES = [
    {"file": "synthetic_success.txt", "label": "1С: успешная сверка и экспорт", "config": {"account": OWNER}},
    {"file": "synthetic_new.csv", "label": "CSV: настройка нового шаблона", "config": CSV_CONFIG},
    {"file": "synthetic_table.pdf", "label": "PDF: таблица и просмотр страницы", "config": {"table_strategy": "lines", "unsigned_direction": "inflow"}},
    {"file": "synthetic_error.csv", "label": "Ошибка: неверная дата и сумма", "config": CSV_CONFIG},
]
PDF_EXERCISES = (
    {"file": "synthetic_manual.pdf", "label": "PDF без сетки · таблица, границы и реквизиты",
     "hint": "2 страницы, 3 операции. На первой странице таблица ниже: её область нужно отметить отдельно."},
    {"file": "synthetic_scan.pdf", "label": "PDF-скан · локальное OCR",
     "hint": "2 операции: +1 234,50 и −75,25. Нужен Tesseract с языками rus и eng."},
)
EXAMPLE_FILES = tuple(case["file"] for case in (*CASES, *PDF_EXERCISES)) + (
    "synthetic_new_train2.csv", "synthetic_new_holdout.csv")


def fictional_1c() -> bytes:
    lines = ["1CClientBankExchange", "ВерсияФормата=1.03", "Кодировка=Windows",
             "Отправитель=BankStat — синтетические данные", "Получатель=Учебная демонстрация",
             "ДатаСоздания=04.04.2026", "ВремяСоздания=12:00:00",
             "ДатаНачала=01.04.2026", "ДатаКонца=03.04.2026", f"РасчСчет={OWNER}", "Валюта=RUB",
             "СекцияРасчСчет", "ДатаНачала=01.04.2026", "ДатаКонца=03.04.2026",
             f"РасчСчет={OWNER}", "Валюта=RUB", "НачальныйОстаток=10000.00",
             "ВсегоПоступило=15000.00", "ВсегоСписано=3150.00", "КонечныйОстаток=21850.00", "КонецРасчСчет"]
    rows = [
        ("101", "01.04.2026", "15000.00", CUSTOMER, OWNER, "ДатаПоступило", "Оплата по договору DEMO-1"),
        ("102", "02.04.2026", "3000.00", OWNER, LANDLORD, "ДатаСписано", "Аренда учебного помещения"),
        ("103", "03.04.2026", "150.00", OWNER, BANK, "ДатаСписано", "Комиссия банка за обслуживание"),
    ]
    for number, date, amount, payer, payee, date_key, purpose in rows:
        lines += ["СекцияДокумент=Платежное поручение", f"Номер={number}", f"Дата={date}",
                  f"Сумма={amount}", f"{date_key}={date}", "Валюта=RUB",
                  f"ПлательщикСчет={payer}", f"ПлательщикРасчСчет={payer}",
                  "Плательщик=Учебный плательщик (синтетические данные)",
                  f"ПлательщикИНН={SYNTHETIC_INNS[payer]}",
                  f"ПолучательСчет={payee}", f"ПолучательРасчСчет={payee}",
                  "Получатель=Учебный получатель (синтетические данные)",
                  f"ПолучательИНН={SYNTHETIC_INNS[payee]}",
                  f"НазначениеПлатежа={purpose}; синтетические данные", "КонецДокумента"]
    return ("\r\n".join(lines + ["КонецФайла", ""])).encode("cp1251")


def fictional_pdf() -> bytes:
    """Создаёт PDF с текстовым слоем и сеткой таблицы без отдельной библиотеки для записи PDF."""
    commands = ["0.5 w"]
    for x in (40, 140, 220, 450, 580):
        commands.append(f"{x} 590 m {x} 710 l S")
    for y in (710, 680, 650, 620, 590):
        commands.append(f"40 {y} m 580 {y} l S")
    def text(x, y, value, size=8):
        escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"BT /F1 {size} Tf {x} {y} Td ({escaped}) Tj ET")
    text(40, 780, "SYNTHETIC DATA - BankStat demonstration", 13)
    rows = [
        ("Date", "Amount", "Purpose", "Account"),
        ("2026-04-01", "15000.00", "Synthetic customer payment", OWNER),
        ("2026-04-02", "-3000.00", "Synthetic rent", OWNER),
        ("2026-04-03", "-150.00", "Synthetic bank fee", OWNER),
    ]
    for index, row in enumerate(rows):
        for x, value in zip((45, 145, 225, 455), row):
            text(x, 690 - index * 30, value)
    stream = ("\n".join(commands) + "\n").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream",
    ]
    return _pdf_bytes(objects)


def _pdf_bytes(objects: list[bytes]) -> bytes:
    """Собирает PDF. В таблицу xref записывает смещения в байтах от начала файла."""
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(output)


def manual_pdf() -> bytes:
    """Двухстраничная учебная выписка без сетки: шапка сдвигает только первую таблицу."""
    pages = [
        [(40, 780, "BankStat training - FICTITIOUS STATEMENT"),
         (40, 744, f"Account: {OWNER}"), (330, 744, "Currency: RUB"),
         (40, 718, "Period start: 2026-04-01"), (330, 718, "Period end: 2026-04-03"),
         (40, 692, "Opening balance: 10000.00"), (330, 692, "Closing balance: 21850.00"),
         (40, 666, "Total income: 15000.00"), (330, 666, "Total expense: 3150.00")],
        [(40, 780, "BankStat training - CONTINUATION")],
    ]
    rows = (
        (("2026-04-01", "15000.00", "Training payment"), ("2026-04-02", "-3000.00", "Training rent")),
        (("2026-04-03", "-150.00", "Training bank fee"),),
    )
    for page, height, operations in zip(pages, (565, 735), rows):
        for row, values in enumerate((("Date", "Amount", "Purpose"), *operations)):
            page.extend((x, height - 33 * row, value) for x, value in zip((50, 205, 365), values))

    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for index, page in enumerate(pages):
        ref = 5 + index * 2
        objects.append((f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                        f"/Resources << /Font << /F1 3 0 R >> >> /Contents {ref} 0 R >>").encode("ascii"))
        stream = "".join(f"BT /F1 12 Tf {x} {y} Td ({value}) Tj ET\n" for x, y, value in page).encode("ascii")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream")
    return _pdf_bytes(objects)


def write_examples(directory: Path) -> list[dict]:
    directory.mkdir(parents=True, exist_ok=True)
    header = "Дата записи;Оборот;Содержание;Счет;Валюта;Документ\n"
    rows = [f"01.04.2026;15000.00;Оплата по договору;{OWNER};RUB;101",
            f"02.04.2026;-3000.00;Аренда;{OWNER};RUB;102",
            f"03.04.2026;-150.00;Комиссия банка;{OWNER};RUB;103"]
    (directory / "synthetic_new.csv").write_text(header + "\n".join(rows) + "\n", encoding="utf-8-sig")
    (directory / "synthetic_new_train2.csv").write_text(
        header + f"04.04.2026;2500.00;Оплата по договору DEMO-2;{OWNER};RUB;201\n"
        + f"05.04.2026;-90.00;Комиссия банка;{OWNER};RUB;202\n", encoding="utf-8-sig")
    (directory / "synthetic_new_holdout.csv").write_text(
        header + f"06.04.2026;-85.20;Аренда (контрольный пример);{OWNER};RUB;301\n", encoding="utf-8-sig")
    (directory / "synthetic_error.csv").write_text(
        header + f"99.99.2026;НЕ_СУММА;Синтетическая ошибка;{OWNER};RUB;104\n", encoding="utf-8-sig")
    (directory / "synthetic_success.txt").write_bytes(fictional_1c())
    (directory / "synthetic_table.pdf").write_bytes(fictional_pdf())
    (directory / "synthetic_manual.pdf").write_bytes(manual_pdf())
    (directory / "synthetic_scan.pdf").write_bytes(
        (Path(__file__).with_name("demo_assets") / "synthetic_scan.pdf").read_bytes()
    )
    (directory / "СИНТЕТИЧЕСКИЕ_ДАННЫЕ.txt").write_text(
        "Все операции и счета вымышлены. Не использовать для реальных платежей.\n"
        "1С: 3 операции; 10000 + 15000 - 3150 = 21850 RUB.\n"
        "Обучение CSV: synthetic_new.csv и synthetic_new_train2.csv; контроль: synthetic_new_holdout.csv.\n"
        "Ручной PDF: synthetic_manual.pdf, 3 операции на 2 страницах. Остатки и обороты совпадают с учебной 1С.\n"
        "Скан: synthetic_scan.pdf, 2 операции, +1234,50 и -75,25. Текстового слоя нет.\n"
        "CSV и PDF предназначены для настройки шаблонов. Ошибочный CSV должен быть отклонён при экспорте 1С.\n",
        encoding="utf-8-sig")
    return CASES


def prepare_demo(directory: Path) -> list[dict]:
    """Загружает готовые сценарии в демобазу. Упражнения по PDF оставляет для ручного запуска."""
    from .service import ProcessingService
    examples = directory / "examples"
    write_examples(examples)
    service = ProcessingService(directory / "bankstat.sqlite3", directory / "sources")
    jobs = []
    # Ключи предотвращают дубли в истории при перезапуске. При изменении файла
    # или настроек нужно сменить версию ключа, иначе импорт вернёт конфликт.
    for case in CASES:
        job = service.process_upload((examples / case["file"]).read_bytes(), case["file"],
                                     config=case["config"], idempotency_key="desktop-demo-v2:" + case["file"])
        jobs.append({**case, "job_id": job["job_id"], "status": job["status"]})
    return jobs
