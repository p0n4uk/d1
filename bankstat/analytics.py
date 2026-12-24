"""Сводка движения денег по сохранённым выпискам с учётом ручных правок.

Для одного документа или совпадающих SHA-256 берём первый выбранный результат.
Исключение — разные счета, подтверждённые в каждой операции. Пересечение
периодов само по себе не доказывает дубль: предупреждаем, но сохраняем операции.
Суммы без кода валюты показываем отдельно для каждого источника.
"""
from datetime import date
from decimal import Decimal, localcontext

from .categorize import UNCATEGORIZED
from .transaction_view import DIRECTIONS, field, iso_date, operation_amount


def _date(value):
    try:
        return iso_date(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _scope(result):
    """Возвращает счёт, только если его подтверждают исходные поля каждой операции."""
    owner = result.get("account")
    if not owner or not result["transactions"]:
        return None
    for row in result["transactions"]:
        fields = row["fields"]
        if result["format"] == "one_c":
            sides = ("payer_account", "payee_account")
            if sum(field(fields, name) == owner for name in sides) != 1:
                return None
        else:
            sides = ("account",)
            if field(fields, "account") != owner:
                return None
        if any("manual_correction" in fields.get(name, {}).get("transformations", []) for name in sides):
            return None
    return owner


def _amount(raw):
    amount = operation_amount(raw)
    # Ограничиваем показатель степени: короткая запись вроде 1e999999 развернётся в миллион цифр.
    if amount is None or amount.adjusted() > 1000 or amount.as_tuple().exponent < -1000:
        return None
    return amount if amount else Decimal(0)


def _money(amount):
    return format(amount, "f")


def _totals():
    return {"count": 0, "inflow": Decimal(0), "outflow": Decimal(0)}


def _summary(totals):
    return {"count": totals["count"], "inflow": _money(totals["inflow"]),
            "outflow": _money(totals["outflow"]), "net": _money(totals["inflow"] - totals["outflow"])}


def _add(totals, side, amount):
    totals["count"] += 1
    if side in DIRECTIONS and amount is not None:
        totals[side] += amount


class _Currency:
    def __init__(self, code, job):
        self.code = code
        self.source = {} if code else {"source_job_id": job["id"], "source_filename": job["filename"]}
        self.totals = _totals()
        self.days = {}
        self.categories = {}
        self.vat_review = False
        self.largest = []
        self.moves = {"inflow_count": 0, "outflow_count": 0}
        self.start = self.end = None

    def add(self, job_id, index, fields, day, side, amount, category):
        _add(self.totals, side, amount)
        if day:
            self.start = min(self.start or day, day)
            self.end = max(self.end or day, day)
        if side not in DIRECTIONS or amount is None:
            return
        self.moves[side + "_count"] += 1
        if day:
            _add(self.days.setdefault(day, _totals()), side, amount)
        if side != "outflow":
            return
        _add(self.categories.setdefault(category, _totals()), side, amount)
        if amount and (len(self.largest) < 5 or amount > self.largest[-1]["amount"]):
            self.largest.append({"job_id": job_id, "index": index, "date": day, "amount": amount,
                                 "category": category, "purpose": str(field(fields, "purpose") or "")[:240],
                                 "payee": str(field(fields, "payee") or "")[:160]})
            self.largest.sort(key=lambda item: item["amount"], reverse=True)
            del self.largest[5:]

    def report(self):
        monthly = self.start and (date.fromisoformat(self.end) - date.fromisoformat(self.start)).days > 61
        periods = {}
        for day, totals in sorted(self.days.items()):
            period = day[:7] if monthly else day
            target = periods.setdefault(period, _totals())
            for key, value in totals.items():
                target[key] += value
        trend = [{"period": period, **_summary(totals)} for period, totals in periods.items()]
        peak = max(periods, key=lambda p: periods[p]["outflow"], default=None)
        peak_row = ({"period": peak, "outflow": _money(periods[peak]["outflow"])}
                    if peak and periods[peak]["outflow"] else None)
        ordered = sorted(self.categories.items(), key=lambda item: (-item[1]["outflow"], item[0]))[:5]
        top = [{"category": name, "count": data["count"], "outflow": _money(data["outflow"])}
               for name, data in ordered]
        largest = [{**item, "amount": _money(item["amount"])} for item in self.largest]
        insights = []
        total = self.totals["outflow"]
        if total:
            name, data = ordered[0]
            share = format(data["outflow"] * 100 / total, ".1f").replace(".", ",")
            if name == UNCATEGORIZED:
                insights.append(f"Без категории — {share}% суммы списаний. Проверьте правила классификации.")
            elif self.vat_review and name == "Налоги и взносы":
                insights.append(f"К налогам отнесено {share}% суммы списаний. Проверьте срабатывания по слову «НДС».")
            else:
                insights.append(f"На «{name}» приходится {share}% суммы списаний.")
            if len(largest) > 1 and self.largest[0]["amount"] * 2 >= total:
                insights.append("На одно списание приходится не меньше половины расхода. Сверьте его назначение.")
        elif self.moves["inflow_count"]:
            insights.append("В учтённых операциях есть поступления, но нет ненулевых списаний.")
        if self.totals["count"] > sum(self.moves.values()):
            insights.append("Не все операции вошли в суммы. Проверьте направление и сумму отмеченных строк.")
        if sum(row["count"] for row in trend) < sum(self.moves.values()):
            insights.append("Часть сумм не вошла в динамику из-за отсутствующей или неверной даты.")
        return {"currency": self.code, **self.source, **_summary(self.totals), **self.moves,
                "date_from": self.start, "date_to": self.end, "trend_unit": "month" if monthly else "day",
                "trend": trend, "peak_outflow": peak_row, "top_categories": top,
                "largest_outflows": largest, "insights": insights}


def analyze_statements(entries):
    """Принимает пары (задание, результат с правками) в порядке выбора выписок."""
    # На одно число приходится до 1001 цифры до запятой и 1000 после.
    # Запас нужен для переноса разрядов при сложении до 20 × 100 000 сумм.
    with localcontext() as ctx:
        ctx.prec = 2020
        return _analyze(entries)


def _analyze(entries):
    groups, jobs, warnings, seen, windows = {}, [], [], [], []
    quality = dict.fromkeys(("invalid_amount_count", "unknown_direction_count", "unknown_currency_count",
                             "invalid_date_count", "uncategorized_outflow_count", "excluded_amount_count",
                             "corrected_count"), 0)

    def warn(code, message, ids):
        warnings.append({"code": code, "message": message, "job_ids": list(dict.fromkeys(ids))})

    for job, result in entries:
        job_id = job["id"]
        rows = result["transactions"]
        meta = result.get("metadata") or {}
        account = result.get("account")
        scope = _scope(result)
        repeated = next((prior for prior, other_scope in seen
                         if (job["document_id"] == prior["document_id"] or
                             (job.get("sha256") and job["sha256"] == prior.get("sha256")))
                         and not (scope and other_scope and scope != other_scope)), None)
        summary = {"job_id": job_id, "filename": job["filename"], "count": len(rows),
                   "status": job["status"], "review_status": job["review_status"],
                   "included": repeated is None, "duplicate_of": repeated["id"] if repeated else None,
                   "date_from": None, "date_to": None, "by_currency": []}
        jobs.append(summary)
        if repeated:
            warn("duplicate_source", f"«{job['filename']}» уже учтена. Взята первая выбранная обработка файла.",
                 [repeated["id"], job_id])
            continue
        seen.append((job, scope))
        codes = {issue["code"] for issue in result.get("issues", [])}
        if not rows:
            warn("empty_result", f"«{job['filename']}»: нет операций. Проверьте формат и шаблон.", [job_id])
        elif job["status"] != "ok" or (job["review_status"] != "accepted" and
                                       codes.intersection({"direction_assumed", "ocr_review"})):
            warn("review_required", f"«{job['filename']}»: сверьте распознанные строки и диагностику с исходником.",
                 [job_id])
        if "possible_duplicate" in codes:
            warn("possible_duplicate", f"«{job['filename']}»: похожие операции сохранены. Сверьте их с исходником.",
                 [job_id])
        base = field(meta, "currency")
        per_file = {}
        vat_count = 0
        start = end = None
        for index, row in enumerate(rows):
            fields = row["fields"]
            side = field(fields, "direction")
            amount = _amount(field(fields, "amount"))
            day = _date(field(fields, "posting_date"))
            code = str(field(fields, "currency") or base or "").strip().upper() or None
            category = str(field(fields, "category") or "").strip() or UNCATEGORIZED
            if day:
                start, end = min(start or day, day), max(end or day, day)
            quality["invalid_date_count"] += day is None
            quality["unknown_currency_count"] += code is None
            quality["invalid_amount_count"] += amount is None
            quality["unknown_direction_count"] += side not in DIRECTIONS
            quality["excluded_amount_count"] += amount is None or side not in DIRECTIONS
            quality["uncategorized_outflow_count"] += side == "outflow" and category == UNCATEGORIZED
            quality["corrected_count"] += any("manual_correction" in f.get("transformations", [])
                                              for f in fields.values())
            key = (code, None if code else job_id)
            if key not in groups:
                groups[key] = _Currency(code, job)
            label = fields.get("category") or {}
            if (side == "outflow" and category == "Налоги и взносы"
                    and str(label.get("raw") or "").strip().casefold() == "ндс"
                    and "manual_correction" not in label.get("transformations", [])):
                groups[key].vat_review = True
                vat_count += 1
            groups[key].add(job_id, index, fields, day, side, amount, category)
            _add(per_file.setdefault(code, _totals()), side, amount)
        if vat_count:
            warn("vat_category_review", f"«{job['filename']}»: по слову «НДС» к налогам отнесено операций: {vat_count}. "
                 "«Без НДС» и «НДС не облагается» не означают уплату налога. Сверьте категории или повторите "
                 "обработку с уточнёнными правилами.", [job_id])
        summary.update(date_from=start, date_to=end, by_currency=[
            {"currency": code, **_summary(value)} for code, value in per_file.items()])
        declared_start, declared_end = _date(field(meta, "period_start")), _date(field(meta, "period_end"))
        if declared_start and declared_end and declared_start <= declared_end:
            start = min(start or declared_start, declared_start)
            end = max(end or declared_end, declared_end)
        if rows:
            windows.append((job_id, account, start, end))

    overlaps = []
    for pos, (job_id, account, start, end) in enumerate(windows):
        if not account or not start:
            continue
        for prior, other, left, right in windows[:pos]:
            if account == other and left and left <= end and start <= right:
                overlaps.extend([prior, job_id])
    included = [j for j in jobs if j["included"]]
    ids = [j["job_id"] for j in included]
    if overlaps:
        warn("overlapping_periods", "Периоды выписок одного счёта пересекаются. Операции не удалены: "
             "проверьте, нет ли двойного учёта.", overlaps)
    if len(windows) > 1 and any(not acc or not start for _, acc, start, _ in windows):
        warn("incomplete_scope", "Не везде известны счёт и период. Проверьте, не повторяются ли операции.", ids)
    if len({acc for _, acc, _, _ in windows if acc}) > 1:
        warn("multiple_accounts", "Выбраны разные счета. Переводы между ними остаются и в приходе, и в расходе.", ids)
    if quality["unknown_currency_count"]:
        warn("unknown_currency", "Для части операций валюта не указана. Эти суммы показаны отдельно по файлам. "
             "Уточните валюту в шаблоне.", ids)
    if quality["excluded_amount_count"]:
        warn("excluded_amounts", f"Не вошли в суммы: {quality['excluded_amount_count']} оп. "
             "Проверьте сумму и направление.", ids)
    if quality["invalid_date_count"]:
        warn("invalid_dates", f"Без корректной даты: {quality['invalid_date_count']} оп. "
             "Они исключены из динамики, но не из денежных итогов при известных сумме и направлении.", ids)
    reports = [g.report() for g in sorted(groups.values(), key=lambda g: (g.code is None, g.code or ""))]
    return {"requested_count": len(jobs), "included_count": len(included),
            "count": sum(j["count"] for j in included), "jobs": jobs,
            "date_from": min((j["date_from"] for j in included if j["date_from"]), default=None),
            "date_to": max((j["date_to"] for j in included if j["date_to"]), default=None),
            "quality": quality, "warnings": warnings, "by_currency": reports}
