"""Numeric grounding check for language-model answers.

Every number in an answer must be traceable to the facts retrieved for that answer (or to the question): it must equal
a retrieved value at the precision written (e.g. "34.2 %" matches 0.34188 as a percentage; "121" matches 121). Dates,
times, ids, list markers, p95/p99 labels and inspection ids are not quantities and are ignored. An answer with any
unverified number is withheld by the service, which shows the retrieved facts instead.
"""
from __future__ import annotations

import json
import math
import re

_IGNORE = [
    re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),   # uuids
    re.compile(r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{6,}\b", re.I),                                  # hex id prefixes
    re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}(?::\d{2}(?::\d{2}(?:\.\d+)?)?)?)?(?:Z|[+-]\d{2}:\d{2})?"),   # dates/times
    re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b"),                                              # clock times
    re.compile(r"\bp(?:50|90|95|99)\b", re.I),                                                # percentile labels
    re.compile(r"(?m)^\s*\d+[.)]\s"),                                                         # list markers
    re.compile(r"\b[A-Za-z]+[_/-]?\d+[A-Za-z_]*\b"),                                          # tokens like v1, 11Filter, serve-v1
    re.compile(r"\b\d+(?:st|nd|rd|th)\b"),
]
_NUM = re.compile(r"(?<![\w.])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w])|(?<![\w.])-?\d+(?:\.\d+)?(?![\w])")


def numbers_in_text(text: str) -> list[str]:
    t = text
    for rx in _IGNORE:
        t = rx.sub(" ", t)
    return _NUM.findall(t)


def _collect(obj, out: set[float]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        if math.isfinite(obj):
            out.add(float(obj))
        return
    if isinstance(obj, str):
        for n in numbers_in_text(obj):
            out.add(float(n.replace(",", "")))
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _collect(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect(v, out)


def allowed_values(results: list, question: str = "") -> set[float]:
    vals: set[float] = set()
    for r in results:
        _collect(r, vals)
    for n in numbers_in_text(question):
        vals.add(float(n.replace(",", "")))
    extra = set()
    for v in vals:
        if 0.0 <= v <= 1.0:
            extra.add(v * 100.0)              # ratios written as percentages
        if v >= 1000:
            extra.add(v / 1000.0)             # ms written as s
    return vals | extra


def _matches(token: str, vals: set[float]) -> bool:
    x = float(token.replace(",", ""))
    dec = len(token.split(".")[1]) if "." in token else 0
    for v in vals:
        if round(v, dec) == round(x, dec) or abs(v - x) < 1e-9:
            return True
        if dec == 0 and abs(v - x) <= 0.5 and not float(v).is_integer():
            return True                       # "34 %" for 34.19 %
    return False


def check(answer: str, results: list, question: str = "") -> dict:
    vals = allowed_values([json.loads(json.dumps(r, default=str)) for r in results], question)
    unverified = [t for t in numbers_in_text(answer) if not _matches(t, vals)]
    return {"verified": not unverified, "unverified_numbers": unverified[:20],
            "checked_numbers": len(numbers_in_text(answer))}
