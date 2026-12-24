"""Search, filter and summarize effective statement operations."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext


DIRECTIONS = {"inflow", "outflow"}
SEARCH_FIELDS = ("purpose", "payer", "payee", "category", "posting_date", "document_number",
                 "payer_inn", "payee_inn", "payer_account", "payee_account", "amount")
AMOUNT_FILTER = re.compile(r"[0-9]{1,24}(?:[.,][0-9]{1,12})?")


def field(fields, key):
    return (fields.get(key) or {}).get("normalized")


def iso_date(value):
    clean = value.strip()
    try:
        parsed = date.fromisoformat(clean)
    except ValueError as exc:
        raise ValueError("Укажи существующую дату в формате ГГГГ-ММ-ДД.") from exc
    if parsed.isoformat() != clean:
        raise ValueError("Укажи дату в формате ГГГГ-ММ-ДД.")
    return clean


def amount_filter(value):
    clean = value.strip()
    if not AMOUNT_FILTER.fullmatch(clean):
        raise ValueError("Укажи неотрицательную сумму, например 1250,50.")
    return Decimal(clean.replace(",", "."))


def operation_amount(raw):
    try:
        value = Decimal(str(raw))
        return value if value.is_finite() and value >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def transactions_page(result, *, limit, offset, q=None, direction=None, date_from=None,
                      date_to=None, currency=None, amount_min=None, amount_max=None):
    if direction not in (None, "", "inflow", "outflow", "unknown"):
        raise ValueError("Недопустимое направление операции.")
    first = iso_date(date_from) if date_from and date_from.strip() else None
    last = iso_date(date_to) if date_to and date_to.strip() else None
    if first and last and first > last:
        raise ValueError("Начало периода не может быть позже окончания.")
    lo = amount_filter(amount_min) if amount_min and amount_min.strip() else None
    hi = amount_filter(amount_max) if amount_max and amount_max.strip() else None
    if lo is not None and hi is not None and lo > hi:
        raise ValueError("Минимальная сумма больше максимальной.")
    if q and len(q) > 250:
        raise ValueError("Поисковый запрос слишком длинный.")
    tokens = (q or "").casefold().replace("ё", "е").split()
    wanted_currency = (currency or "").strip().upper()
    base_currency = field(result.get("metadata") or {}, "currency")
    currencies = set()
    groups = {}
    count = unknown = invalid = 0
    indices, items = [], []
    with localcontext() as ctx:
        # Keep decimal precision even for sums of many high-precision inputs.
        ctx.prec = 100
        for index, tx in enumerate(result["transactions"]):
            fields = tx.get("fields") or {}
            code = str(field(fields, "currency") or base_currency or "").strip().upper() or None
            if code is not None:
                currencies.add(code)
            day = field(fields, "posting_date")
            side = field(fields, "direction")
            if side not in DIRECTIONS:
                side = "unknown"
            if direction and direction != side:
                continue
            if wanted_currency and wanted_currency != code:
                continue
            if (first and (not day or day < first)) or (last and (not day or day > last)):
                continue
            if tokens:
                contents = " ".join(str(field(fields, name) or "") for name in SEARCH_FIELDS)
                contents = (contents + " " + (code or "")).casefold().replace("ё", "е")
                if not all(token in contents for token in tokens):
                    continue
            amount = operation_amount(field(fields, "amount"))
            if (lo is not None and (amount is None or amount < lo)
                    or hi is not None and (amount is None or amount > hi)):
                continue
            group = groups.setdefault(code, {"count": 0, "inflow": Decimal(0), "outflow": Decimal(0)})
            group["count"] += 1
            if side == "unknown":
                unknown += 1
            if amount is None:
                invalid += 1
            elif side != "unknown":
                group[side] += amount
            if offset <= count < offset + limit:
                indices.append(index)
                items.append(tx)
            count += 1

        by_currency = [
            {"currency": code, "count": g["count"], "inflow": format(g["inflow"], "f"),
             "outflow": format(g["outflow"], "f"), "net": format(g["inflow"] - g["outflow"], "f")}
            for code, g in sorted(groups.items(), key=lambda item: (item[0] is None, item[0] or ""))
        ]
    return {"schema_version": result["schema_version"], "total": count, "limit": limit,
            "offset": offset, "items": items, "indices": indices, "currencies": sorted(currencies),
            "stats": {"count": count, "unknown_direction_count": unknown,
                      "invalid_amount_count": invalid, "by_currency": by_currency}}
