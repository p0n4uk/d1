"""Generate deterministic, entirely fictional bank statement samples."""

from pathlib import Path

HERE = Path(__file__).parent


def make_pdf(rows, *, ruled=True):
    objects = [None, b"<< /Type /Catalog /Pages 2 0 R >>", None,
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    content = []
    for index, cells in enumerate(rows):
        y = 760 - index * 25
        if ruled:
            content.append(f"50 {y - 8} m 550 {y - 8} l S".encode())
        for column, value in enumerate(cells):
            x = [50, 160, 270, 370][column]
            escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            content.append(f"BT /F1 10 Tf {x + 3} {y} Td ({escaped}) Tj ET".encode())
    bottom = 760 - len(rows) * 25 + 17
    if ruled:
        for x in (50, 160, 270, 370, 550):
            content.append(f"{x} {bottom} m {x} 777 l S".encode())
        content.append(b"50 777 m 550 777 l S")
    stream = b"\n".join(content)
    objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 3 0 R >> >> /Contents 4 0 R >>")
    objects[2] = b"<< /Type /Pages /Kids [5 0 R] /Count 1 >>"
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


def generate():
    HERE.mkdir(exist_ok=True)
    (HERE / "csv_standard.csv").write_text(
        "Date;Amount;Purpose;Account\n2026-04-01;12.50;Sample A;0001\n2026-04-02;-3.25;Sample B;0001\n", encoding="utf-8")
    (HERE / "csv_standard_train2.csv").write_text(
        "Date;Amount;Purpose;Account\n2026-04-07;8.00;Sample G;0001\n", encoding="utf-8")
    (HERE / "csv_standard_holdout.csv").write_text(
        "Date;Amount;Purpose;Account\n2026-04-08;-4.50;Sample H;0001\n", encoding="utf-8")
    (HERE / "csv_changed.csv").write_text(
        "Operation day|Value|Note|Account\n03.04.2026|7,10|Sample C|0001\n", encoding="utf-8")
    (HERE / "csv_changed_train2.csv").write_text(
        "Operation day|Value|Note|Account\n09.04.2026|2,40|Sample I|0001\n", encoding="utf-8")
    (HERE / "csv_changed_holdout.csv").write_text(
        "Operation day|Value|Note|Account\n10.04.2026|-6,20|Sample J|0001\n", encoding="utf-8")
    (HERE / "csv_type.csv").write_text(
        "Day;Value;Kind;Memo\n16.04.2026;8,00;DB;Sample debit A\n17.04.2026;3,00;CR;Sample credit B\n", encoding="utf-8")
    (HERE / "csv_type_train2.csv").write_text(
        "Day;Value;Kind;Memo\n18.04.2026;2,50;DB;Sample debit C\n", encoding="utf-8")
    (HERE / "csv_type_holdout.csv").write_text(
        "Day;Value;Kind;Memo\n20.04.2026;5,25;DB;Sample debit D\n21.04.2026;1,50;CR;Sample credit E\n", encoding="utf-8")
    (HERE / "one_c.txt").write_bytes((
        "1CClientBankExchange\nВерсияФормата=1.03\nРасчСчет=0001\n"
        "СекцияДокумент=Платежное поручение\nНомер=001\nДата=04.04.2026\nДатаСписано=04.04.2026\n"
        "Сумма=5,00\nПлательщикСчет=0001\nПолучательСчет=0002\n"
        "НазначениеПлатежа=Образец D\nКонецДокумента\nКонецФайла\n").encode("cp1251"))
    for suffix, number, day, amount, purpose in (
        ("train2", "002", "11", "4,00", "Образец K"),
        ("holdout", "003", "12", "3,50", "Образец L"),
    ):
        (HERE / f"one_c_{suffix}.txt").write_bytes((
            "1CClientBankExchange\nВерсияФормата=1.03\nРасчСчет=0001\n"
            f"СекцияДокумент=Платежное поручение\nНомер={number}\nДата={day}.04.2026\nДатаСписано={day}.04.2026\n"
            f"Сумма={amount}\nПлательщикСчет=0001\nПолучательСчет=0002\n"
            f"НазначениеПлатежа={purpose}\nКонецДокумента\nКонецФайла\n").encode("cp1251"))
    (HERE / "table.pdf").write_bytes(make_pdf([
        ["Date", "Amount", "Purpose", "Account"],
        ["2026-04-05", "9.75", "Sample E", "0001"],
        ["2026-04-06", "-1.25", "Sample F", "0001"],
    ]))
    (HERE / "table_train2.pdf").write_bytes(make_pdf([
        ["Date", "Amount", "Purpose", "Account"],
        ["2026-04-13", "3.00", "Sample M", "0001"],
    ]))
    (HERE / "table_holdout.pdf").write_bytes(make_pdf([
        ["Date", "Amount", "Purpose", "Account"],
        ["2026-04-14", "-2.75", "Sample N", "0001"],
    ]))
    for filename, first, second in (
        ("layout.pdf", ["2026-04-16", "4.00", "Sample O", "RUB"],
         ["2026-04-17", "-1.00", "Sample P", "RUB"]),
        ("layout_train2.pdf", ["2026-04-18", "2.00", "Sample Q", "RUB"],
         ["2026-04-19", "-0.50", "Sample R", "RUB"]),
        ("layout_holdout.pdf", ["2026-04-20", "-5.25", "Sample S", "RUB"],
         ["2026-04-21", "1.50", "Sample T", "RUB"]),
    ):
        (HERE / filename).write_bytes(make_pdf([
            ["Date", "Amount", "Description", "Currency"], first, second,
        ], ruled=False))
    (HERE / "unknown_structure.csv").write_text(
        "TransferDay;ValueAmount;Memo\n2026-04-15;11.20;Sample unknown\n", encoding="utf-8")
    (HERE / "empty.csv").write_bytes(b"")
    (HERE / "damaged.csv").write_bytes(b"\x00\x01\xff\x00")


if __name__ == "__main__":
    generate()
