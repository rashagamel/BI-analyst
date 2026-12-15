"""Deterministic analysis of a query result. Pure Python, no LLM: every number the later
agents (chart, insight) use is computed here, so the model never does arithmetic."""
from __future__ import annotations

import math
import re
import statistics
from typing import Any

_TEMPORAL = re.compile(r"^\d{4}-\d{2}(-\d{2})?([ T]\d{2}:\d{2}(:\d{2})?)?$|^\d{4}-Q[1-4]$")
_TIME_NAMES = {"year", "month", "quarter", "week", "day", "date", "period"}
_NON_ADDITIVE = {"avg", "average", "mean", "pct", "percent", "percentage", "rate", "ratio", "share", "score",
                 "price", "growth", "margin", "median", "rank", "age", "days", "hours", "per"}
_ADDITIVE = {"revenue", "amount", "total", "count", "quantity", "qty", "sales", "spend", "orders", "customers",
             "units", "seats", "number", "sum", "users", "accounts", "tickets", "events", "payments", "invoices",
             "n", "cnt", "mrr"}


def _tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", name.lower()) if t}


def is_additive(name: str) -> bool:
    """Is it meaningful to SUM this column or compute shares of its total? Conservative:
    averages, percentages, prices and rates are never summed."""
    t = _tokens(name)
    return not (t & _NON_ADDITIVE) and bool(t & _ADDITIVE)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _col_type(name: str, vals: list[Any]) -> str:
    present = [v for v in vals if v is not None]
    if not present:
        return "empty"
    t = _tokens(name)
    if all(_is_num(v) for v in present):
        if "id" in t:
            return "id"
        if t & _TIME_NAMES and all(float(v).is_integer() for v in present):
            return "temporal"
        return "numeric"
    if all(isinstance(v, str) and _TEMPORAL.match(v) for v in present):
        return "temporal"
    return "categorical"


def _fmt(v: float) -> str:
    if float(v).is_integer() and abs(v) < 1e15:
        return f"{int(v):,}"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 100:
        return f"{v:,.1f}"
    return f"{v:,.2f}"


def _clean(x: Any) -> Any:
    return round(x, 6) if isinstance(x, float) else x


def _describe(t: str, vals: list[Any], additive: bool) -> dict:
    present = [v for v in vals if v is not None]
    d: dict[str, Any] = {"type": t, "nulls": len(vals) - len(present)}
    if t == "numeric":
        nums = [float(v) for v in present]
        d.update({"count": len(nums), "min": min(nums), "max": max(nums), "mean": statistics.fmean(nums),
                  "median": statistics.median(nums), "additive": additive})
        if additive:
            d["sum"] = math.fsum(nums)
        if len(nums) > 1:
            d["stdev"] = statistics.stdev(nums)
    elif t in ("categorical", "temporal"):
        d["distinct"] = len(set(present))
        if t == "temporal":
            d["first"], d["last"] = min(present), max(present)
    return {k: _clean(v) for k, v in d.items()}


def _fact(kind: str, text: str, *numbers: float) -> dict:
    return {"kind": kind, "text": text, "numbers": [_clean(float(n)) for n in numbers]}


def _outliers(pairs: list[tuple[str, float]]) -> list[dict]:
    if len(pairs) < 8:
        return []
    vals = [v for _, v in pairs]
    q1, _, q3 = statistics.quantiles(vals, n=4, method="inclusive")
    iqr = q3 - q1
    if iqr == 0:
        return []
    lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    med = statistics.median(vals)
    out = [{"label": l, "value": v, "direction": "high" if v > hi else "low"} for l, v in pairs if v < lo or v > hi]
    return sorted(out, key=lambda o: -abs(o["value"] - med))[:3]


def _slope(vals: list[float]) -> float:
    n = len(vals)
    mx, my = (n - 1) / 2, statistics.fmean(vals)
    den = sum((x - mx) ** 2 for x in range(n))
    return sum((x - mx) * (y - my) for x, y in zip(range(n), vals)) / den if den else 0.0


def analyze(columns: list[str], rows: list[list[Any]], question: str = "") -> dict:
    names: list[str] = []
    for i, c in enumerate(columns):               # make column names unique
        names.append(c if c not in names else f"{c}_{i}")
    n = len(rows)
    types, cols = {}, {}
    for i, name in enumerate(names):
        vals = [r[i] for r in rows]
        types[name] = _col_type(name, vals)
        cols[name] = _describe(types[name], vals, is_additive(name))

    nums = [c for c in names if types[c] == "numeric"]
    times = [c for c in names if types[c] == "temporal"]
    cats = [c for c in names if types[c] == "categorical"]
    measure = nums[0] if nums else None
    dim = times[0] if times else (cats[0] if cats else None)
    facts: list[dict] = [_fact("size", f"The result has {n} row{'s' if n != 1 else ''}.", n)] if n else []
    outliers: list[dict] = []

    if n == 1:
        for c in nums[:6]:
            v = rows[0][names.index(c)]
            if v is not None:
                facts.append(_fact("value", f"{c} is {_fmt(v)}.", v))
        for c in cats[:3]:
            facts.append(_fact("value", f"{c} is {rows[0][names.index(c)]}."))
    elif n > 1 and measure:
        mi = names.index(measure)
        additive = cols[measure]["additive"]
        li = names.index(dim) if dim else None
        pairs = [((str(r[li]) if li is not None else f"row {k + 1}"), float(r[mi]))
                 for k, r in enumerate(rows) if r[mi] is not None]
        if dim and types[dim] == "temporal" and len(pairs) >= 2:
            pairs.sort(key=lambda p: p[0])
            (fl, fv), (ll, lv) = pairs[0], pairs[-1]
            delta = lv - fv
            if fv:
                pct = 100 * delta / abs(fv)
                facts.append(_fact("change", f"{measure} went from {_fmt(fv)} in {fl} to {_fmt(lv)} in {ll}, "
                                   f"a change of {_fmt(delta)} ({pct:.1f}%).", fv, lv, delta, pct))
            else:
                facts.append(_fact("change", f"{measure} went from {_fmt(fv)} in {fl} to {_fmt(lv)} in {ll}.", fv, lv))
            pk, tr = max(pairs, key=lambda p: p[1]), min(pairs, key=lambda p: p[1])
            facts.append(_fact("extremes", f"The peak was {_fmt(pk[1])} in {pk[0]}; the lowest was {_fmt(tr[1])} in {tr[0]}.", pk[1], tr[1]))
            vals = [v for _, v in pairs]
            rel = abs(_slope(vals) * (len(vals) - 1)) / (abs(statistics.fmean(vals)) or 1)
            trend = "roughly flat" if rel < 0.05 else ("rising" if _slope(vals) > 0 else "falling")
            facts.append(_fact("trend", f"The overall trend is {trend}."))
            steps = [(pairs[k][0], 100 * (pairs[k][1] - pairs[k - 1][1]) / abs(pairs[k - 1][1]))
                     for k in range(1, len(pairs)) if pairs[k - 1][1]]
            if steps:
                up, down = max(steps, key=lambda s: s[1]), min(steps, key=lambda s: s[1])
                if up[1] > 0:
                    facts.append(_fact("step", f"The biggest increase was {up[1]:.1f}% in {up[0]}.", up[1]))
                if down[1] < 0:
                    facts.append(_fact("step", f"The biggest decrease was {abs(down[1]):.1f}% in {down[0]}.", abs(down[1])))
            outliers = _outliers(pairs)
        elif len(pairs) >= 2:
            ranked = sorted(pairs, key=lambda p: -p[1])
            (tl, tv), (ll, lv) = ranked[0], ranked[-1]
            total = cols[measure].get("sum")
            if additive and total:
                share = 100 * tv / total
                facts.append(_fact("top", f"{tl} has the highest {measure}: {_fmt(tv)} ({share:.1f}% of the total {_fmt(total)}).", tv, share, total))
                if len(ranked) >= 4:
                    s3 = 100 * sum(v for _, v in ranked[:3]) / total
                    facts.append(_fact("concentration", f"The top 3 account for {s3:.1f}% of the total.", s3))
            else:
                facts.append(_fact("top", f"{tl} has the highest {measure}: {_fmt(tv)}.", tv))
            facts.append(_fact("bottom", f"{ll} has the lowest {measure}: {_fmt(lv)}.", lv))
            if lv > 0 and len(ranked) >= 3 and tv / lv >= 1.5:
                facts.append(_fact("spread", f"The highest value is {tv / lv:.1f}x the lowest.", tv / lv))
            outliers = _outliers(pairs)
        for c in nums[1:3]:
            d = cols[c]
            facts.append(_fact("range", f"{c} ranges from {_fmt(d['min'])} to {_fmt(d['max'])} (average {_fmt(d['mean'])}).",
                               d["min"], d["max"], d["mean"]))
        for o in outliers:
            facts.append(_fact("outlier", f"{o['label']} looks unusually {o['direction']} at {_fmt(o['value'])}.", o["value"]))
    return {"row_count": n, "column_order": names, "columns": cols, "dimension": dim, "measure": measure,
            "facts": facts, "outliers": [{**o, "value": _clean(o["value"])} for o in outliers]}
