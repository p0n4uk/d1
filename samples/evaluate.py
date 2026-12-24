"""Reproducible API evaluation on a small fictional, held-out corpus."""

import json
import gc
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.testclient import TestClient

from bankstat.api import create_app
from samples.generate import generate


HERE = Path(__file__).parent
FIELDS = ("posting_date", "amount", "direction", "purpose")


def ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def match_operations(expected, actual):
    def identity(row):
        amount = row.get("amount")
        return (row.get("posting_date"), Decimal(str(amount)) if amount is not None else None,
                row.get("direction"), row.get("purpose"))

    matched = sum((Counter(map(identity, expected)) & Counter(map(identity, actual))).values())
    return matched, len(actual) - matched, len(expected) - matched


def upload(client, path, filename, **data):
    return client.post(path, files={"file": (filename, (HERE / filename).read_bytes())}, data=data)


def evaluate():
    generate()
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    totals = defaultdict(int)
    rows = []
    setup_seconds = 0.0
    setup_actions = 0
    with TemporaryDirectory() as temporary:
        with TestClient(create_app(Path(temporary) / "test.sqlite3", Path(temporary) / "sources")) as client:
            ids = {}
            for template in manifest["templates"]:
                start = perf_counter()
                created = client.post("/api/templates", json={"name": template["name"]})
                assert created.status_code == 201, created.text
                setup_actions += 1
                version = client.post(f"/api/templates/{created.json()['id']}/versions", json={
                    "format": template["format"], "config": template["config"], "matcher": template["matcher"]})
                assert version.status_code == 201, version.text
                setup_actions += 1
                ids[template["name"]] = version.json()["id"]
                for filename in template["train"]:
                    tested = upload(client, f"/api/template-versions/{version.json()['id']}/test", filename)
                    assert tested.status_code == 200, tested.text
                    assert tested.json()["transactions_count"] > 0, filename
                    setup_actions += 1
                activated = client.post(f"/api/template-versions/{version.json()['id']}/activate")
                assert activated.status_code == 200, activated.text
                setup_actions += 1
                setup_seconds += perf_counter() - start

            for case in manifest["cases"]:
                filename = case["file"]
                start = perf_counter()
                detection = upload(client, "/api/detect", filename)
                selected = detection.json().get("selection", {}).get("selected") if detection.status_code == 200 else None
                detected_format = detection.json().get("format") if detection.status_code == 200 else None
                expected_version = ids.get(case["template"])
                totals["format_correct"] += detected_format == case["format"]
                totals["template_correct"] += selected == expected_version
                totals["cases"] += 1
                expected = case["expected"]
                actual = []
                status = "not_processed"
                if detected_format and selected is None:
                    status = "manual_review"
                elif detected_format:
                    processed = upload(client, "/api/documents", filename, template_version_id=selected)
                    status = str(processed.status_code)
                    if processed.status_code == 201:
                        result = client.get(f"/api/jobs/{processed.json()['job_id']}/result")
                        assert result.status_code == 200, result.text
                        actual = [{field: tx["fields"].get(field, {}).get("normalized")
                                   for field in FIELDS} for tx in result.json()["transactions"]]
                elapsed_ms = round((perf_counter() - start) * 1000, 2)
                tp, fp, fn = match_operations(expected, actual)
                matched = min(len(expected), len(actual))
                totals["tp"] += tp
                totals["fp"] += fp
                totals["fn"] += fn
                field_correct = {field: sum(actual[index][field] == expected[index][field]
                                            for index in range(matched)) for field in FIELDS}
                for field in FIELDS:
                    totals[f"{field}_correct"] += field_correct[field]
                totals["matched"] += matched
                totals["manual_review"] += bool(expected) and selected is None
                rows.append({"file": filename, "format": detected_format, "template_selected": selected == expected_version,
                             "expected": len(expected), "found": len(actual), "field_correct": field_correct,
                             "status": status, "elapsed_ms": elapsed_ms})
        # sqlite connections opened by the repository's context managers are finalized by GC.
        gc.collect()
    precision = ratio(totals["tp"], totals["tp"] + totals["fp"])
    recall = ratio(totals["tp"], totals["tp"] + totals["fn"])
    result = {"corpus": manifest["corpus"], "cases": rows,
              "metrics": {"operations_precision": precision, "operations_recall": recall,
                          "operations_f1": ratio(2 * totals["tp"], 2 * totals["tp"] + totals["fp"] + totals["fn"]),
                          "format_accuracy": ratio(totals["format_correct"], totals["cases"]),
                          "template_accuracy": ratio(totals["template_correct"], totals["cases"]),
                          "manual_review_count": totals["manual_review"],
                          "manual_review_share": ratio(totals["manual_review"], sum(bool(c["expected"]) for c in manifest["cases"])),
                          **{f"{field}_accuracy": ratio(totals[f"{field}_correct"], totals["matched"]) for field in FIELDS}},
              "setup": {"api_actions": setup_actions, "seconds": round(setup_seconds, 3),
                        "template_count": len(manifest["templates"])},
              "processing_ms": {"mean": round(sum(row["elapsed_ms"] for row in rows) / len(rows), 2),
                                "max": max(row["elapsed_ms"] for row in rows)}}
    return result


if __name__ == "__main__":
    print(json.dumps(evaluate(), ensure_ascii=False, indent=2))
