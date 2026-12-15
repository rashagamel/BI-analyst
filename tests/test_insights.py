import dataclasses
import json

import pytest

from bi_analyst import BIAnalyst
from bi_analyst.agents.analyst import analyze, is_additive
from bi_analyst.agents.grounding import allowed_numbers, split_sentences, ungrounded_numbers
from bi_analyst.agents.insight import generate_insight, template_insight
from bi_analyst.agents.viz import build_chart, render_chart_html
from bi_analyst.llm import FakeLLM

ROWS3 = [["A", 50.0], ["B", 30.0], ["C", 20.0]]


def kinds(a):
    return [f["kind"] for f in a["facts"]]


def fact(a, kind):
    return next(f for f in a["facts"] if f["kind"] == kind)


# ======================= analyst: numbers computed by hand =======================
def test_categorical_shares_and_extremes():
    a = analyze(["category", "revenue"], ROWS3)
    assert a["dimension"] == "category" and a["measure"] == "revenue"
    assert a["columns"]["revenue"]["sum"] == 100.0 and a["columns"]["revenue"]["additive"] is True
    assert fact(a, "top")["numbers"] == [50.0, 50.0, 100.0]       # value, share %, total
    assert fact(a, "bottom")["numbers"] == [20.0]
    assert fact(a, "spread")["numbers"] == [2.5]
    assert "concentration" not in kinds(a)                         # needs 4+ rows


def test_top3_concentration():
    a = analyze(["category", "revenue"], [["A", 50], ["B", 30], ["C", 15], ["D", 5]])
    assert fact(a, "concentration")["numbers"] == [95.0]


def test_non_additive_measures_get_no_sum_or_share():
    a = analyze(["region", "avg_order_value"], [["EU", 10.0], ["US", 20.0]])
    assert a["columns"]["avg_order_value"]["additive"] is False and "sum" not in a["columns"]["avg_order_value"]
    assert "% of the total" not in fact(a, "top")["text"]


def test_time_series_change_peak_trend_and_steps():
    rows = [["2025-03", 120], ["2025-01", 100], ["2025-02", 150]]   # deliberately unsorted
    a = analyze(["month", "revenue"], rows)
    assert fact(a, "change")["numbers"] == [100.0, 120.0, 20.0, 20.0]   # first, last, delta, pct
    assert fact(a, "extremes")["numbers"] == [150.0, 100.0]
    assert "rising" in fact(a, "trend")["text"]
    steps = [f for f in a["facts"] if f["kind"] == "step"]
    assert [f["numbers"] for f in steps] == [[50.0], [20.0]]          # +50% in 2025-02, -20% in 2025-03


def test_single_row_and_empty_and_nulls():
    one = analyze(["customers"], [[55]])
    assert one["row_count"] == 1 and "customers is 55." in [f["text"] for f in one["facts"]]
    assert analyze(["a"], [])["facts"] == [] and analyze(["a"], [])["row_count"] == 0
    n = analyze(["k", "v"], [["A", None], ["B", 10]])
    assert n["columns"]["v"]["nulls"] == 1 and n["columns"]["v"]["count"] == 1


def test_outlier_detected_with_enough_rows():
    vals = [10, 11, 10, 12, 11, 10, 12, 11, 500]
    a = analyze(["name", "revenue"], [[f"r{i}", v] for i, v in enumerate(vals)])
    assert [(o["label"], o["direction"]) for o in a["outliers"]] == [("r8", "high")]
    assert "outlier" in kinds(a)
    assert analyze(["name", "revenue"], [[f"r{i}", v] for i, v in enumerate(vals[:5])])["outliers"] == []


def test_id_and_year_columns_are_typed_sensibly():
    a = analyze(["customer_id", "spend"], [[1, 5.5], [2, 7.5]])
    assert a["columns"]["customer_id"]["type"] == "id" and a["measure"] == "spend"
    assert analyze(["year", "revenue"], [[2024, 1.0], [2025, 2.0]])["columns"]["year"]["type"] == "temporal"
    assert analyze(["count", "count"], [[1, 2], [3, 4]])["column_order"] == ["count", "count_1"]


def test_analysis_is_json_serializable():
    for cols, rows in [(["category", "revenue"], ROWS3), (["month", "r"], [["2025-01", 1], ["2025-02", 2]]), (["x"], [])]:
        json.dumps(analyze(cols, rows))


@pytest.mark.parametrize("name,expected", [
    ("total_revenue", True), ("avg_revenue", False), ("COUNT(*)", True), ("revenue_per_customer", False),
    ("growth_pct", False), ("north_america_customer_count", True), ("x", False), ("usage_units", True)])
def test_is_additive(name, expected):
    assert is_additive(name) is expected


# ======================= chart choice =======================
def chart(cols, rows):
    return build_chart("q", cols, rows, analyze(cols, rows))


def test_no_chart_for_empty_and_single_row():
    assert chart(["a", "b"], []) == ("none", None)
    assert chart(["customers"], [[55]]) == ("kpi", None)


def test_bar_chart_for_category_and_measure():
    kind, spec = chart(["category", "revenue"], ROWS3)
    assert kind == "bar" and spec["title"] == "revenue by category"
    assert spec["encoding"]["x"]["type"] == "nominal" and spec["encoding"]["x"]["sort"] == "-y"
    assert spec["data"]["values"][0] == {"x": "A", "y": 50.0}
    json.dumps(spec)


def test_many_categories_become_horizontal_top_20():
    rows = [[f"Item {i}", float(i)] for i in range(30)]
    kind, spec = chart(["item", "units"], rows)
    assert kind == "bar" and len(spec["data"]["values"]) == 20 and spec["usermeta"]["note"] == "top 20 of 30"
    assert spec["encoding"]["y"]["type"] == "nominal"              # horizontal
    assert spec["data"]["values"][0]["y"] == 29.0                  # largest first


def test_too_many_categories_fall_back_to_table():
    assert chart(["item", "units"], [[f"Item {i}", float(i)] for i in range(70)]) == ("table", None)


def test_line_chart_for_time_series():
    kind, spec = chart(["month", "revenue"], [["2025-02", 2.0], ["2025-01", 1.0]])
    assert kind == "line" and spec["encoding"]["x"]["type"] == "ordinal"
    assert [r["x"] for r in spec["data"]["values"]] == ["2025-01", "2025-02"]       # sorted
    _, daily = chart(["day", "revenue"], [["2025-01-01", 1.0], ["2025-01-02", 2.0]])
    assert daily["encoding"]["x"]["type"] == "temporal"


def test_time_by_category_gets_one_line_per_category():
    rows = [["2025-01", "EU", 1.0], ["2025-01", "US", 2.0], ["2025-02", "EU", 3.0], ["2025-02", "US", 4.0]]
    kind, spec = chart(["month", "region", "revenue"], rows)
    assert kind == "line" and spec["encoding"]["color"]["field"] == "color"


def test_two_categories_and_a_measure_get_colored_bars():
    rows = [["Books", "EU", 1.0], ["Books", "US", 2.0], ["Home", "EU", 3.0], ["Home", "US", 4.0]]
    kind, spec = chart(["category", "region", "revenue"], rows)
    assert kind == "bar" and spec["encoding"]["color"]["title"] == "region"


def test_scatter_and_table_fallbacks():
    assert chart(["a", "b"], [[1.0, 2.0], [2.0, 3.0]])[0] == "scatter"
    assert chart(["name", "email"], [["x", "a@b.c"], ["y", "d@e.f"]]) == ("table", None)


def test_html_preview_embeds_the_spec():
    _, spec = chart(["category", "revenue"], ROWS3)
    html = render_chart_html(spec, "T")
    assert "vegaEmbed" in html and '"revenue by category"' in html


# ======================= groundedness =======================
A3 = analyze(["category", "revenue"], [["Home Item 7", 994154.38], ["B", 359977.48], ["C", 167870.55]])
OK3 = allowed_numbers(A3, [["Home Item 7", 994154.38], ["B", 359977.48], ["C", 167870.55]], "revenue by category")


@pytest.mark.parametrize("text", [
    "Revenue reached $994,154 in total for the top item.",      # rounded to 0 decimals
    "The leader earned about 1.0M.",                            # abbreviated, within its precision
    "Home Item 7 sold well.",                                   # digits inside a label
    "In 2025-12 and 2025-Q3 things moved.",                     # dates are not statistics
    "In 2025 the top item led.",                                # a year
    "The top 3 items matter most.",                             # rank within the row count
])
def test_grounded_text_passes(text):
    assert ungrounded_numbers(text, OK3) == []


@pytest.mark.parametrize("text,bad", [
    ("Revenue grew 42% last year.", ["42%"]),
    ("It reached 1,234,567.", ["1,234,567"]),
    ("About 2.0M in revenue.", ["2.0M"]),
])
def test_invented_numbers_are_caught(text, bad):
    assert ungrounded_numbers(text, OK3) == bad


def test_percent_and_ratio_and_negative_forms():
    allowed = [57.9, 0.532, 2.5, -12.5]
    assert ungrounded_numbers("About 58% share.", allowed) == []
    assert ungrounded_numbers("That is 53.2% of it.", allowed) == []      # stored as a fraction
    assert ungrounded_numbers("It is 2.5x larger.", allowed) == []
    assert ungrounded_numbers("It fell 12.5%.", allowed) == []            # sign-insensitive
    assert ungrounded_numbers("About 73% share.", allowed) == ["73%"]


def test_rank_numbers_need_enough_rows():
    rows = [["A", 10.0], ["B", 20.0]]
    two = analyze(["k", "revenue"], rows)
    assert ungrounded_numbers("the top 3", allowed_numbers(two, rows)) == ["3"]
    assert ungrounded_numbers("the top 3", allowed_numbers(two, rows, "show the top 3")) == []


def test_split_sentences():
    assert split_sentences("One. Two! Three?") == ["One.", "Two!", "Three?"]


# ======================= insight agent =======================
AN = analyze(["category", "revenue"], ROWS3)
GOOD = ("A leads with 50 out of a total of 100, which is 50.0% of revenue. C is the lowest at 20.\n"
        "Follow-up: How does revenue vary by region?")


def gen(replies):
    llm = FakeLLM({"insight": replies})
    return generate_insight(llm, "revenue by category", ["category", "revenue"], ROWS3, AN), llm


def test_grounded_reply_is_kept_and_followup_parsed():
    r, llm = gen([GOOD])
    assert r["source"] == "llm" and r["followup"] == "How does revenue vary by region?"
    assert r["insight"].startswith("A leads with 50") and len(llm.calls) == 1


def test_invented_number_triggers_one_rewrite():
    r, llm = gen(["A accounts for 73 of the total.", "A accounts for 50 of the total of 100."])
    assert r["source"] == "llm" and r["insight"] == "A accounts for 50 of the total of 100." and len(llm.calls) == 2
    assert "not in the data: 73" in llm.calls[1][1]                      # the model was told what was wrong


def test_unsupported_sentences_are_dropped():
    r, _ = gen(["A leads with 99. Overall performance is mixed."])
    assert r["source"] == "llm_filtered" and r["insight"] == "Overall performance is mixed."
    assert r["removed_numbers"] == ["99"]


def test_everything_unsupported_falls_back_to_the_template():
    r, _ = gen(["A is 99. B is 98."])
    assert r["source"] == "template" and r["insight"] == template_insight(AN)["insight"] and "99" not in r["insight"]


def test_followup_with_invented_number_is_dropped():
    r, _ = gen([GOOD.replace("by region?", "when it reached 77?")])
    assert r["followup"] == "" and r["source"] == "llm"


def test_template_insight_handles_empty_results():
    assert template_insight(analyze(["a"], []))["insight"] == ""


# ======================= end to end through the graph =======================
SQL4 = "```sql\nSELECT category, COUNT(*) AS n FROM products GROUP BY category\n```"
REGION_SQL = "```sql\nSELECT region, COUNT(*) AS customers FROM customers GROUP BY region\n```"
MULTI = json.dumps({"route": "multi_step", "sub_questions": ["products per category", "customers per region"]})


def test_full_result_has_analysis_chart_and_llm_insight(settings):
    cfg = dataclasses.replace(settings, enable_insights=True)
    reply = "There are 4 categories. Follow-up: Which has the highest average price?"
    llm = FakeLLM({"planner": ["p"], "sql_writer": [SQL4], "insight": [reply]})
    r = BIAnalyst(cfg, llm=llm).ask("products per category")
    assert r["chart_type"] == "bar" and r["analysis"]["row_count"] == 4
    assert r["insight"] == "There are 4 categories." and r["insight_source"] == "llm"
    assert r["followup"] == "Which has the highest average price?"
    assert r["usage"]["by_agent"]["insight"]["calls"] == 1 and r["usage"]["total"]["calls"] == 3


def test_insights_off_still_gives_stats_chart_and_a_template_summary(settings):
    llm = FakeLLM({"planner": ["p"], "sql_writer": [SQL4]})
    r = BIAnalyst(settings, llm=llm).ask("products per category")          # fixture: enable_insights=False
    assert r["chart_type"] == "bar" and r["insight_source"] == "template" and r["insight"]
    assert all(agent != "insight" for agent, _ in llm.calls)


def test_analysis_can_be_switched_off(settings):
    cfg = dataclasses.replace(settings, enable_analysis=False)
    r = BIAnalyst(cfg, llm=FakeLLM({"planner": ["p"], "sql_writer": [SQL4]})).ask("products per category")
    assert r["analysis"] is None and r["chart_type"] == "none" and r["insight"] == "" and r["status"] == "success"


def test_empty_result_skips_analysis(settings):
    sql = "```sql\nSELECT name FROM products WHERE 1 = 0\n```"
    r = BIAnalyst(settings, llm=FakeLLM({"planner": ["p"], "sql_writer": [sql]})).ask("none")
    assert r["rows"] == [] and r["analysis"] is None and r["insight"] == ""


def test_insight_llm_failure_never_loses_the_result(settings):
    cfg = dataclasses.replace(settings, enable_insights=True)
    llm = FakeLLM({"planner": ["p"], "sql_writer": [SQL4]})                # no "insight" script -> the call raises
    r = BIAnalyst(cfg, llm=llm).ask("products per category")
    assert r["status"] == "success" and len(r["rows"]) == 4
    assert r["insight_source"] == "template_after_error" and r["insight"]
    assert any("Insight generation failed" in w for w in r["warnings"])


def test_multi_step_carries_chart_and_insight_per_sub_question(settings):
    cfg = dataclasses.replace(settings, enable_router=True)
    llm = FakeLLM({"router": [MULTI], "planner": ["p"], "sql_writer": [SQL4, REGION_SQL]})
    r = BIAnalyst(cfg, llm=llm).ask("two things")
    assert [s["chart_type"] for s in r["sub_results"]] == ["bar", "bar"]
    assert all(s["insight"] for s in r["sub_results"])
    assert r["chart_type"] == r["sub_results"][1]["chart_type"] and r["insight"] == r["sub_results"][1]["insight"]


def test_followup_is_found_inline_or_on_its_own_line():
    from bi_analyst.agents.insight import _parse
    assert _parse("Revenue is 50. Follow-up: What about 2025?") == ("Revenue is 50.", "What about 2025?")
    assert _parse("Revenue is 50.\n**Follow-up:** What about 2025?\nthanks") == ("Revenue is 50.", "What about 2025?")
    assert _parse("Revenue is 50. A follow-up analysis would help.") == ("Revenue is 50. A follow-up analysis would help.", "")
    assert _parse("Only text.") == ("Only text.", "")


# ======================= robustness on real result shapes =======================
def test_analysis_and_charts_never_crash_on_any_reference_result(demo_db, tmp_path):
    from pathlib import Path

    from bi_analyst.db import Database
    from bi_analyst.demo_data import create_saas_db
    from eval.run import load_questions

    root = Path(__file__).resolve().parents[1] / "eval"
    saas = f"sqlite:///{create_saas_db(str(tmp_path / 'saas.db'))}"
    seen = set()
    for url, file in [(demo_db, "questions.jsonl"), (saas, "questions_v2.jsonl")]:
        db = Database(url, max_rows=100_000)
        for q in load_questions(root / file):
            if not q.get("gold_sql"):
                continue
            res = db.run(q["gold_sql"])
            a = analyze(res.columns, res.rows, q["question"])
            kind, spec = build_chart(q["question"], res.columns, res.rows, a)
            json.dumps(a), json.dumps(spec)
            assert (spec is None) == (kind in ("none", "kpi", "table")), q["id"]
            assert template_insight(a)["insight"] or not res.rows, q["id"]
            seen.add(kind)
    assert {"kpi", "bar", "line"} <= seen
