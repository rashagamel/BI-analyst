"""Rule-based chart choice. Output is a Vega-Lite spec (plain dict) with the data inlined, or
None when a table is the better display. No LLM involved."""
from __future__ import annotations

import json
import re
from typing import Any

SCHEMA = "https://vega.github.io/schema/vega-lite/v5.json"


def _pretty(name: str) -> str:
    return re.sub(r"[_\s]+", " ", name).strip()


def build_chart(question: str, columns: list[str], rows: list[list[Any]], analysis: dict) -> tuple[str, dict | None]:
    """Returns (chart_type, spec). chart_type is one of: none, kpi, line, bar, scatter, table."""
    n = len(rows)
    if n == 0:
        return "none", None
    if n == 1:
        return "kpi", None
    order = analysis["column_order"]
    types = [analysis["columns"][c]["type"] for c in order]
    num = [i for i, t in enumerate(types) if t == "numeric"]
    time = [i for i, t in enumerate(types) if t == "temporal"]
    cat = [i for i, t in enumerate(types) if t == "categorical"]
    distinct = lambda i: analysis["columns"][order[i]].get("distinct", 0)  # noqa: E731

    def rec(keys: dict[str, int], source=rows) -> list[dict]:
        return [{k: r[i] for k, i in keys.items()} for r in source]

    def title(m: int, d: int | None) -> str:
        return f"{_pretty(order[m])} by {_pretty(order[d])}" if d is not None else _pretty(order[m])

    def axis(i: int) -> dict:
        return {"title": _pretty(order[i])}

    if time and num:
        t, m = time[0], num[0]
        keys, enc = {"x": t, "y": m}, {
            "x": {"field": "x", "type": "temporal" if len(str(rows[0][t])) == 10 else "ordinal", "axis": axis(t)},
            "y": {"field": "y", "type": "quantitative", "axis": axis(m)}}
        if cat and distinct(cat[0]) <= 8:
            keys["color"] = cat[0]
            enc["color"] = {"field": "color", "type": "nominal", "title": _pretty(order[cat[0]])}
        data = sorted(rec(keys), key=lambda r: str(r["x"]))
        return "line", {"$schema": SCHEMA, "title": title(m, t), "data": {"values": data},
                        "mark": {"type": "line", "point": True, "tooltip": True}, "encoding": enc}

    if cat and num:
        d, m = cat[0], num[0]
        two = len(cat) > 1 and distinct(cat[0]) <= 12 and distinct(cat[1]) <= 8
        if not two and distinct(d) > 60:
            return "table", None
        keys = {"x": d, "y": m}
        if two:
            keys["color"] = cat[1]
        src = rows
        note = None
        if not two and distinct(d) > 25:
            src = sorted(rows, key=lambda r: -(r[m] if r[m] is not None else float("-inf")))[:20]
            note = f"top 20 of {distinct(d)}"
        horizontal = distinct(d) > 8 or max(len(str(r[d])) for r in src) > 12
        cat_enc = {"field": "x", "type": "nominal", "axis": axis(d), "sort": "-y" if not two else None}
        val_enc = {"field": "y", "type": "quantitative", "axis": axis(m)}
        enc = {"y": {**cat_enc, "sort": "-x" if not two else None}, "x": val_enc} if horizontal else {"x": cat_enc, "y": val_enc}
        if two:
            enc["color"] = {"field": "color", "type": "nominal", "title": _pretty(order[cat[1]])}
        for e in enc.values():
            if e.get("sort") is None:
                e.pop("sort", None)
        spec = {"$schema": SCHEMA, "title": title(m, d), "data": {"values": rec(keys, src)},
                "mark": {"type": "bar", "tooltip": True}, "encoding": enc}
        if note:
            spec["usermeta"] = {"note": note}
        return "bar", spec

    if len(num) >= 2:
        a, b = num[0], num[1]
        return "scatter", {"$schema": SCHEMA, "title": f"{_pretty(order[b])} vs {_pretty(order[a])}",
                           "data": {"values": rec({"x": a, "y": b})}, "mark": {"type": "point", "tooltip": True},
                           "encoding": {"x": {"field": "x", "type": "quantitative", "axis": axis(a)},
                                        "y": {"field": "y", "type": "quantitative", "axis": axis(b)}}}
    return "table", None


def render_chart_html(spec: dict, title: str = "Chart") -> str:
    """A standalone HTML page that draws the spec (loads Vega from a CDN, so it needs internet)."""
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<script src="https://cdn.jsdelivr.net/npm/vega@5"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-lite@5"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-embed@6"></script>
<style>body{{font-family:sans-serif;margin:2rem}}</style></head>
<body><div id="chart"></div>
<script>vegaEmbed('#chart', {json.dumps(spec)}, {{actions: true}});</script></body></html>"""
