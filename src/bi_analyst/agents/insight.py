from __future__ import annotations

import re
from typing import Any

from ..llm import LLM
from .grounding import allowed_numbers, split_sentences, ungrounded_numbers

SYSTEM = (
    "You are the insight agent of a BI analyst. Write a short business summary of a query result "
    "for a non-technical reader: 3 to 5 sentences in plain language. Use ONLY the facts and data "
    "provided. Do not calculate new numbers, do not mention any number that is not in FACTS or "
    "DATA, and do not speculate about causes. If something looks unusual, say it is worth checking. "
    "Then add one final line starting with 'Follow-up:' containing one question the same database "
    "could answer."
)
_FOLLOW = re.compile(r"(?i)[*_]*\bfollow[- ]?up\b[*_]*\s*:[*_\s]*")


def template_insight(analysis: dict) -> dict:
    """No-LLM fallback: the computed facts, in order."""
    facts = [f["text"] for f in analysis["facts"] if f["kind"] != "size"][:4]
    if not facts:
        facts = [f["text"] for f in analysis["facts"]][:1]
    return {"insight": " ".join(facts), "followup": "", "source": "template"}


def _parse(text: str) -> tuple[str, str]:
    """Split the narrative from the follow-up question, wherever 'Follow-up:' appears."""
    parts = _FOLLOW.split(text, maxsplit=1)
    body = parts[0].strip()
    follow = parts[1].strip().splitlines()[0].strip() if len(parts) > 1 and parts[1].strip() else ""
    return body, follow


def _prompt(question: str, columns: list[str], rows: list[list[Any]], analysis: dict, feedback: str = "") -> str:
    facts = "\n".join(f"- {f['text']}" for f in analysis["facts"])
    data = "\n".join(" | ".join(str(v) for v in r) for r in rows[:10])
    more = f"\n(first 10 of {len(rows)} rows)" if len(rows) > 10 else ""
    return (f"QUESTION: {question}\n\nFACTS:\n{facts}\n\nDATA ({' | '.join(columns)}):\n{data}{more}"
            + (f"\n\n{feedback}" if feedback else ""))


def generate_insight(llm: LLM, question: str, columns: list[str], rows: list[list[Any]], analysis: dict) -> dict:
    """LLM narrative, checked against the data. Unsupported numbers trigger one rewrite; sentences
    that still contain unsupported numbers are dropped; if nothing is left, use the template."""
    allowed = allowed_numbers(analysis, rows, question)
    body, follow = _parse(llm.complete(SYSTEM, _prompt(question, columns, rows, analysis), agent="insight"))
    bad = ungrounded_numbers(body, allowed)
    removed: list[str] = []
    if bad:
        feedback = (f"Your previous answer used numbers that are not in the data: {', '.join(bad)}. "
                    "Rewrite it using only numbers that appear in FACTS or DATA.")
        body, follow = _parse(llm.complete(SYSTEM, _prompt(question, columns, rows, analysis, feedback), agent="insight"))
        bad = ungrounded_numbers(body, allowed)
    source = "llm"
    if bad:
        kept = [s for s in split_sentences(body) if not ungrounded_numbers(s, allowed)]
        removed = bad
        body, source = " ".join(kept), "llm_filtered"
    if ungrounded_numbers(follow, allowed):
        follow = ""
    if not body:
        t = template_insight(analysis)
        return {**t, "followup": follow, "removed_numbers": removed}
    return {"insight": body, "followup": follow, "source": source, "removed_numbers": removed}
