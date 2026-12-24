"""Content-first format detection and explainable template ranking."""

from collections.abc import Iterable
import re

from .domain import RawStatement


GENERIC_HEADER = re.compile(r"Столбец \d+")


def detect_format(data: bytes, filename: str = "") -> dict:
    """Return a format and the observations behind it; filename is advisory only."""
    head = data.lstrip(b"\xef\xbb\xbf\r\n\t ")
    if head.startswith(b"%PDF-"):
        return {"format": "pdf", "matched": ["pdf_signature"], "missing": [], "reason": "content"}
    if head.startswith(b"1CClientBankExchange"):
        return {"format": "one_c", "matched": ["one_c_marker"], "missing": [], "reason": "content"}
    try:
        sample = data[:16384].decode("utf-8-sig")
    except UnicodeDecodeError:
        sample = data[:16384].decode("cp1251", errors="replace")
    if sample.lstrip().startswith("1CClientBankExchange"):
        return {"format": "one_c", "matched": ["one_c_marker"], "missing": [], "reason": "content"}
    if "\x00" in sample:
        return {"format": None, "matched": [], "missing": ["supported_signature"], "reason": "unknown_binary"}
    if any(delimiter in sample for delimiter in (",", ";", "\t", "|")):
        return {"format": "csv", "matched": ["delimited_text"], "missing": [], "reason": "content"}
    return {"format": None, "matched": [], "missing": ["supported_structure"], "reason": "unknown_content"}


def _attribute(version: object, name: str, default=None):
    return version.get(name, default) if isinstance(version, dict) else getattr(version, name, default)


def rank_templates(preview: RawStatement, versions: Iterable[object], *,
                   threshold: float = 0.75, min_gap: float = 0.15) -> dict:
    """Rank active versions using format, required headers and literal markers."""
    candidates = []
    headers = {header.strip().casefold() for header in preview.headers}
    for version in versions:
        if not _attribute(version, "active", True):
            continue
        matcher = _attribute(version, "matcher", {}) or {}
        # «Столбец N» назначает сам конструктор, поэтому такое имя не отличает один документ от другого.
        required = [str(item).strip().casefold() for item in matcher.get("headers", [])
                    if not GENERIC_HEADER.fullmatch(str(item).strip())]
        markers = [str(item).strip().casefold() for item in matcher.get("markers", []) if str(item).strip()]
        content = " ".join(preview.headers + list(preview.metadata.values()) + [preview.marker_text]).casefold()
        content = " ".join(content.split())
        matched = ["format"] if _attribute(version, "format") == preview.format else []
        missing = [] if matched else ["format"]
        if not required and not markers:
            missing.append("matcher_criteria")
        for header in required:
            (matched if header in headers else missing).append(f"header:{header}")
        for marker in markers:
            (matched if " ".join(marker.split()) in content else missing).append(f"marker:{marker}")
        score = len(matched) / max(1, len(matched) + len(missing))
        candidates.append({"id": _attribute(version, "id"), "score": round(score, 4),
                           "matched": matched, "missing": missing})
    candidates.sort(key=lambda item: (-item["score"], str(item["id"])))
    eligible = [candidate for candidate in candidates if not candidate["missing"]]
    if not eligible or eligible[0]["score"] < threshold:
        return {"selected": None, "reason": "low_confidence", "candidates": candidates}
    if len(eligible) > 1 and eligible[0]["score"] - eligible[1]["score"] < min_gap:
        return {"selected": None, "reason": "ambiguous", "candidates": candidates}
    return {"selected": eligible[0]["id"], "reason": "confident_match", "candidates": candidates}
