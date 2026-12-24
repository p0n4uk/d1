"""Declarative template validation and application; no expression evaluation."""

import math

from .normalize import CSV_ALIASES


class TemplateConfigError(ValueError):
    pass


COMMON = {"date_format", "amount_format", "column_map", "required_fields", "skip_rows", "account"}
DIRECTION = {"direction_values", "unsigned_direction", "balance_order", "statement_currency"}
CSV = COMMON | DIRECTION | {"encoding", "delimiter", "header_row", "headerless", "metadata_labels"}
PDF = COMMON | DIRECTION | {"table_number", "table_bbox", "header_labels", "start_column",
                "join_continuations", "join_across_pages", "metadata_labels", "timeout_seconds",
                "table_strategy", "column_splits", "first_page_bbox", "column_names",
                "row_start_columns", "continuation_columns", "max_row_height", "metadata_regions"}
ONE_C = {"encoding", "date_format", "account", "required_fields"}
ALLOWED = {"csv": CSV, "pdf": PDF, "one_c": ONE_C}


METADATA_FIELDS = {"opening_balance", "closing_balance", "period_start", "period_end", "currency",
                   "account", "bank", "total_income", "total_expense"}


def _valid_bbox(bbox) -> bool:
    return (isinstance(bbox, list) and len(bbox) == 4 and
            all(not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(item)
                for item in bbox) and bbox[0] < bbox[2] and bbox[1] < bbox[3])


def validate_config(format: str, config: dict, matcher: dict | None = None) -> None:
    if format not in ALLOWED or not isinstance(config, dict) or set(config) - ALLOWED[format]:
        raise TemplateConfigError("Недопустимая конфигурация шаблона")
    if "column_map" in config:
        mapping = config["column_map"]
        if not isinstance(mapping, dict) or set(mapping) - set(CSV_ALIASES) or any(
            not isinstance(value, str) or not value.strip() for value in mapping.values()
        ):
            raise TemplateConfigError("Недопустимое сопоставление столбцов")
    if "amount_format" in config:
        amount_format = config["amount_format"]
        if (not isinstance(amount_format, dict) or
            set(amount_format) != {"decimal_separator", "thousands_separator"} or
            amount_format["decimal_separator"] not in (".", ",") or
            amount_format["thousands_separator"] not in (".", ",", " ", "\u00a0", "\u202f", "'") or
            amount_format["decimal_separator"] == amount_format["thousands_separator"]):
            raise TemplateConfigError("Недопустимый формат суммы")
    if "unsigned_direction" in config and config["unsigned_direction"] not in ("inflow", "outflow", "unknown"):
        raise TemplateConfigError("Недопустимое правило направления для суммы без знака")
    if "direction_values" in config:
        values = config["direction_values"]
        if (not isinstance(values, dict) or not values or set(values) - {"inflow", "outflow"}
                or any(not isinstance(items, list) or not items or
                       any(not isinstance(item, str) or not item.strip() for item in items)
                       for items in values.values())):
            raise TemplateConfigError("Недопустимые значения направления")
        normalized = [item.strip().casefold() for items in values.values() for item in items]
        if len(normalized) != len(set(normalized)):
            raise TemplateConfigError("Значение направления указано дважды")
    if "required_fields" in config and (not isinstance(config["required_fields"], list) or
                                        any(not isinstance(item, str) or item not in CSV_ALIASES
                                            for item in config["required_fields"])):
        raise TemplateConfigError("Недопустимые обязательные поля")
    if "skip_rows" in config:
        rules = config["skip_rows"]
        if not isinstance(rules, list) or any(
            not isinstance(rule, dict) or set(rule) != {"column", "equals"} or
            not all(isinstance(value, str) for value in rule.values()) for rule in rules
        ):
            raise TemplateConfigError("Недопустимые правила пропуска")
    for key in ("encoding", "date_format", "delimiter", "start_column", "account"):
        if key in config and not isinstance(config[key], str):
            raise TemplateConfigError(f"Недопустимое поле {key}")
    for key in ("header_row", "table_number"):
        if key in config and (not isinstance(config[key], int) or isinstance(config[key], bool) or
                              config[key] < (1 if key == "header_row" else 0)):
            raise TemplateConfigError(f"Недопустимое поле {key}")
    for key in ("join_continuations", "join_across_pages"):
        if key in config and not isinstance(config[key], bool):
            raise TemplateConfigError(f"Недопустимое поле {key}")
    if "headerless" in config and not isinstance(config["headerless"], bool):
        raise TemplateConfigError("Недопустимый признак отсутствия заголовка")
    if "header_labels" in config and (not isinstance(config["header_labels"], list) or
                                     any(not isinstance(item, str) for item in config["header_labels"])):
        raise TemplateConfigError("Недопустимые метки заголовка")
    if "table_strategy" in config and config["table_strategy"] not in ("auto", "lines", "text", "manual"):
        raise TemplateConfigError("Недопустимый способ извлечения таблицы")
    metadata_fields = METADATA_FIELDS
    if "metadata_labels" in config and (not isinstance(config["metadata_labels"], dict) or
                                       set(config["metadata_labels"]) - metadata_fields or
                                       any(not isinstance(value, str) or not value.strip()
                                           for value in config["metadata_labels"].values())):
        raise TemplateConfigError("Недопустимые метки реквизитов")
    if "table_bbox" in config and (not isinstance(config["table_bbox"], list) or
                                  len(config["table_bbox"]) != 4 or
                                  any(isinstance(item, bool) or not isinstance(item, (int, float))
                                      or not math.isfinite(item) for item in config["table_bbox"]) or
                                  config["table_bbox"][0] >= config["table_bbox"][2] or
                                  config["table_bbox"][1] >= config["table_bbox"][3]):
        raise TemplateConfigError("Недопустимая область таблицы")
    if "column_splits" in config and (not isinstance(config["column_splits"], list) or
                                      not config["column_splits"] or
                                      len(config["column_splits"]) > 40 or
                                      any(isinstance(value, bool) or not isinstance(value, (int, float))
                                          or not math.isfinite(value) for value in config["column_splits"]) or
                                      config["column_splits"] != sorted(set(config["column_splits"]))):
        raise TemplateConfigError("Недопустимые границы столбцов")
    if config.get("table_strategy") == "manual":
        bbox = config.get("table_bbox")
        splits = config.get("column_splits")
        if (not isinstance(bbox, list) or len(bbox) != 4 or not isinstance(splits, list)
                or not splits or any(not bbox[0] < split < bbox[2] for split in splits)):
            raise TemplateConfigError("Для ручной разметки нужны область таблицы и границы внутри неё")
    for key in ("first_page_bbox",):
        if key in config and not _valid_bbox(config[key]):
            raise TemplateConfigError("Недопустимая область таблицы первой страницы")
    if config.get("first_page_bbox") and isinstance(config.get("column_splits"), list) and any(
            not config["first_page_bbox"][0] < split < config["first_page_bbox"][2] for split in config["column_splits"]):
        raise TemplateConfigError("Границы столбцов должны лежать внутри области первой страницы")
    for key in ("column_names", "row_start_columns", "continuation_columns"):
        if key in config and (not isinstance(config[key], list) or not config[key] or len(config[key]) > 41 or
                              any(not isinstance(item, str) or not item.strip() for item in config[key])):
            raise TemplateConfigError(f"Недопустимое поле {key}")
    if "column_names" in config:
        if len(set(config["column_names"])) != len(config["column_names"]) or (
                isinstance(config.get("column_splits"), list) and
                len(config["column_names"]) != len(config["column_splits"]) + 1):
            raise TemplateConfigError("Число названий столбцов должно совпадать с числом столбцов разметки")
        for key in ("row_start_columns", "continuation_columns"):
            if set(config.get(key, [])) - set(config["column_names"]):
                raise TemplateConfigError(f"В {key} указан неизвестный столбец")
    if "max_row_height" in config and (isinstance(config["max_row_height"], bool) or
                                       not isinstance(config["max_row_height"], (int, float)) or
                                       not math.isfinite(config["max_row_height"]) or
                                       not 0 < config["max_row_height"] <= 1000):
        raise TemplateConfigError("Недопустимая высота строки операции")
    if "metadata_regions" in config:
        regions = config["metadata_regions"]
        if not isinstance(regions, dict) or set(regions) - METADATA_FIELDS:
            raise TemplateConfigError("Недопустимые области реквизитов")
        for region in regions.values():
            bbox, page = (region, 1) if isinstance(region, list) else (
                (region.get("bbox"), region.get("page", 1)) if isinstance(region, dict) and
                set(region) <= {"bbox", "page"} else (None, None))
            if not _valid_bbox(bbox) or isinstance(page, bool) or not isinstance(page, int) or                     not (page == -1 or 1 <= page <= 150):
                raise TemplateConfigError("Недопустимая область реквизита")
    if "balance_order" in config and config["balance_order"] not in ("asc", "desc"):
        raise TemplateConfigError("Порядок строк для сверки остатка: asc или desc")
    if "statement_currency" in config and (not isinstance(config["statement_currency"], str) or
                                           not 3 <= len(config["statement_currency"].strip()) <= 5):
        raise TemplateConfigError("Недопустимый код валюты")
    if "timeout_seconds" in config and (not isinstance(config["timeout_seconds"], (int, float)) or
                                       isinstance(config["timeout_seconds"], bool) or
                                       config["timeout_seconds"] < 0):
        raise TemplateConfigError("Недопустимый тайм-аут")
    if matcher is not None:
        if not isinstance(matcher, dict) or set(matcher) - {"headers", "markers"} or any(
            not isinstance(matcher.get(key, []), list) or
            any(not isinstance(item, str) for item in matcher.get(key, []))
            for key in ("headers", "markers")
        ):
            raise TemplateConfigError("Недопустимые признаки выбора")


def apply_raw_rules(raw, config: dict) -> None:
    if raw.format == "csv":
        from .csv_status import filter_card_status
        filter_card_status(raw)
    for rule in config.get("skip_rows", []):
        raw.rows = [row for row in raw.rows if row.values.get(rule["column"]) != rule["equals"]]
