"""Rule-based operation categories: keywords in chosen fields, first matching rule wins.

Rules are data, not code: the user edits a table of «категория — слова — поля — направление»,
and every saved table becomes an immutable version referenced by the processing job.
"""

from decimal import Decimal, InvalidOperation

RULE_FIELDS = ("purpose", "payee", "payer", "payee_account", "payer_account", "payer_inn", "payee_inn")
DEFAULT_FIELDS = ["purpose", "payee", "payer"]
DIRECTIONS = ("any", "inflow", "outflow")
UNCATEGORIZED = "Без категории"
MAX_RULES = 200


class RuleError(ValueError):
    pass


DEFAULT_RULES = [
    {"category": "Комиссии банка", "direction": "outflow",
     "keywords": ["комисси", "плата за обслуживание", "обслуживание счета", "за ведение счета"]},
    {"category": "Налоги и взносы", "direction": "outflow",
     "keywords": ["налог", "ндфл", "уплата ндс", "перечисление ндс", "платеж ндс", "уфк", "фнс",
                  "страховые взносы", "енп", "единый налоговый"]},
    {"category": "Заработная плата", "direction": "outflow",
     "keywords": ["заработн", "зарплат", "з/п", "отпускн", "аванс за"]},
    {"category": "Аренда", "direction": "any", "keywords": ["аренд"]},
    {"category": "Связь и интернет", "direction": "outflow",
     "keywords": ["мтс", "мегафон", "megafon", "билайн", "beeline", "tele2", "ростелеком", "услуги связи", "интернет"]},
    {"category": "Наличные", "direction": "any",
     "keywords": ["atm", "банкомат", "снятие наличн", "взнос наличн"]},
    {"category": "Возвраты", "direction": "inflow", "keywords": ["возврат"]},
    {"category": "Поступления от покупателей", "direction": "inflow",
     "keywords": ["оплата по договор", "оплата по счет", "оплата по сч", "за товар", "за услуг", "оплата за"]},
    {"category": "Переводы", "direction": "any", "keywords": ["перевод", "сбп", "transfer"]},
    {"category": "Покупки по карте", "direction": "outflow", "keywords": ["покупка", "оплата товаров", "pay "]},
]


def _fold(text) -> str:
    return " ".join(str(text or "").casefold().replace("ё", "е").split())


def validate_rules(rules) -> list[dict]:
    """Return rules with defaults filled in; raise RuleError with a user-facing message."""
    if not isinstance(rules, list) or not rules or len(rules) > MAX_RULES:
        raise RuleError(f"Нужен список от 1 до {MAX_RULES} правил")
    cleaned = []
    for number, rule in enumerate(rules, 1):
        if not isinstance(rule, dict) or set(rule) - {"category", "keywords", "fields", "direction"}:
            raise RuleError(f"Правило {number}: недопустимые поля")
        category = rule.get("category")
        if not isinstance(category, str) or not category.strip() or len(category) > 100:
            raise RuleError(f"Правило {number}: укажите категорию")
        keywords = rule.get("keywords")
        if (not isinstance(keywords, list) or not keywords or len(keywords) > 100 or
                any(not isinstance(item, str) or not item.strip() or len(item) > 200 for item in keywords)):
            raise RuleError(f"Правило {number}: укажите хотя бы одно слово")
        fields = rule.get("fields", DEFAULT_FIELDS)
        if not isinstance(fields, list) or not fields or set(fields) - set(RULE_FIELDS):
            raise RuleError(f"Правило {number}: недопустимые поля поиска")
        direction = rule.get("direction", "any")
        if direction not in DIRECTIONS:
            raise RuleError(f"Правило {number}: направление any, inflow или outflow")
        cleaned.append({"category": category.strip(), "keywords": [item.strip() for item in keywords],
                        "fields": list(dict.fromkeys(fields)), "direction": direction})
    return cleaned


def is_legacy_builtin(rule_set: dict) -> bool:
    """Match the entire original bundled table, never an edited or imported copy."""
    if rule_set["origin"] != "builtin" or rule_set["version"] != 1:
        return False
    legacy = validate_rules(DEFAULT_RULES)
    tax = next(rule for rule in legacy if rule["category"] == "Налоги и взносы")
    tax["keywords"] = ["налог", "ндфл", "ндс", "уфк", "фнс", "страховые взносы", "енп", "единый налоговый"]
    return rule_set["rules"] == legacy


def categorize(result: dict, rules: list[dict], rules_version: int | None = None) -> dict:
    """Add a «category» field to each transaction dict in place and return the summary."""
    prepared = [(number, rule, [_fold(word) for word in rule["keywords"]])
                for number, rule in enumerate(rules, 1)]
    for transaction in result["transactions"]:
        fields = transaction["fields"]
        if "category" in fields:
            continue
        direction = (fields.get("direction") or {}).get("normalized")
        for number, rule, keywords in prepared:
            if rule["direction"] != "any" and rule["direction"] != direction:
                continue
            hit = next(((name, word) for name in rule["fields"] for word in keywords
                        if word and word in _fold((fields.get(name) or {}).get("normalized"))), None)
            if hit:
                name, word = hit
                marker = f"category_rule:{number}" + (f"@v{rules_version}" if rules_version else "")
                fields["category"] = {"raw": word, "normalized": rule["category"],
                                      "source": fields[name]["source"], "transformations": [marker]}
                break
    return summarize(result)


def summarize(result: dict) -> dict:
    groups: dict[str, dict] = {}
    for transaction in result["transactions"]:
        fields = transaction["fields"]
        name = (fields.get("category") or {}).get("normalized") or UNCATEGORIZED
        group = groups.setdefault(name, {"category": name, "count": 0,
                                         "inflow": Decimal(0), "outflow": Decimal(0)})
        group["count"] += 1
        direction = (fields.get("direction") or {}).get("normalized")
        try:
            amount = Decimal(str((fields.get("amount") or {}).get("normalized")))
        except (InvalidOperation, TypeError):
            continue
        if direction in ("inflow", "outflow") and amount.is_finite():
            group[direction] += amount
    items = sorted(groups.values(), key=lambda item: (item["category"] == UNCATEGORIZED, -item["count"], item["category"]))
    total = len(result["transactions"])
    categorized = total - groups.get(UNCATEGORIZED, {"count": 0})["count"]
    return {"total": total, "categorized": categorized,
            "coverage": round(categorized / total, 4) if total else None,
            "groups": [{**item, "inflow": str(item["inflow"]), "outflow": str(item["outflow"])} for item in items]}
