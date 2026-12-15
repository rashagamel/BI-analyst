"""Groundedness check: every number in generated text must come from the data."""
from __future__ import annotations

import re
from typing import Any

_DATES = re.compile(r"\b\d{4}-\d{2}(-\d{2})?\b|\b\d{4}-Q[1-4]\b")
_NUM = re.compile(r"(?<![\w.])\$?(\d[\d,]*(?:\.\d+)?)\s?(%|[KkMmBb](?![A-Za-z])|x(?![A-Za-z]))?")
_MULT = {"k": 1e3, "m": 1e6, "b": 1e9}


def _digits_in(text: str) -> list[float]:
    return [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]


def allowed_numbers(analysis: dict, rows: list[list[Any]], question: str = "") -> list[float]:
    """Every number the narrative may legitimately mention."""
    out: list[float] = [float(analysis["row_count"])]
    out += [float(i) for i in range(1, min(analysis["row_count"], 20) + 1)]      # ranks: "top 3"
    for f in analysis["facts"]:
        out += [float(x) for x in f["numbers"]]
    for c in analysis["columns"].values():
        out += [float(c[k]) for k in ("min", "max", "mean", "median", "sum", "stdev", "count", "nulls", "distinct") if k in c
                and isinstance(c[k], (int, float))]
    for r in rows[:2000]:
        for v in r:
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(float(v))
            elif isinstance(v, str):
                out += _digits_in(v)                                                # labels like "Company 020"
    out += _digits_in(question)
    return out


def ungrounded_numbers(text: str, allowed: list[float]) -> list[str]:
    """Numbers in `text` that match nothing in `allowed` (within the precision they are written at)."""
    bad = []
    for m in _NUM.finditer(_DATES.sub(" ", text)):
        raw, suffix = m.group(1), (m.group(2) or "")
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        value = float(raw.replace(",", ""))
        if not suffix and decimals == 0 and 1900 <= value <= 2100:
            continue                                                                  # a year, not a statistic
        mult = _MULT.get(suffix.lower(), 1.0)
        v, tol = value * mult, 0.5 * 10 ** (-decimals) * mult + 1e-9
        ok = any(abs(abs(a) - v) <= tol or (suffix == "%" and abs(abs(a) * 100 - v) <= tol) for a in allowed)
        if not ok:
            bad.append(m.group(0).strip())
    return bad


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
