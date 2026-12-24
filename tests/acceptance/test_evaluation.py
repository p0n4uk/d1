"""The held-out synthetic evaluation remains reproducible."""

import json
from pathlib import Path

from samples.evaluate import evaluate
from samples.generate import generate


ROOT = Path(__file__).resolve().parents[2]


def test_corpus_has_separate_training_and_cp1251_holdout():
    generate()
    manifest = json.loads((ROOT / "samples" / "manifest.json").read_text(encoding="utf-8"))
    training = {filename for template in manifest["templates"] for filename in template["train"]}
    holdout = {case["file"] for case in manifest["cases"]}
    assert not training & holdout
    one_c = (ROOT / "samples" / "one_c_holdout.txt").read_bytes()
    assert "Образец L".encode("cp1251") in one_c
    assert "Образец L".encode("utf-8") not in one_c
    assert (ROOT / "samples" / "layout_holdout.pdf").read_bytes().startswith(b"%PDF-")


def test_evaluation_reports_real_holdout_fields_and_rejections():
    report = evaluate()
    assert report["metrics"]["format_accuracy"] == 1
    assert report["metrics"]["template_accuracy"] == 1
    assert report["metrics"]["operations_f1"] == 0.9412
    assert report["metrics"]["manual_review_share"] == 0.1429
    assert report["metrics"]["purpose_accuracy"] == 1
    cases = {case["file"]: case for case in report["cases"]}
    assert len(cases) == 9
    assert cases["layout_holdout.pdf"]["template_selected"]
    assert cases["layout_holdout.pdf"]["found"] == 2
    assert cases["csv_type_holdout.csv"]["found"] == 2
    assert cases["csv_type_holdout.csv"]["field_correct"]["direction"] == 2
    assert cases["unknown_structure.csv"]["status"] == "manual_review"
    assert cases["empty.csv"]["status"] == "not_processed"
