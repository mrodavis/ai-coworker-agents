"""The reviewer: deterministic checks every draft must pass before a person sees it.

A model can be wrong in fluent prose, so this agent is code, not another model call.
"""

from __future__ import annotations

import re
from typing import Any

from .models import Report

_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL_RE = re.compile(r"https?://|www\.", re.I)
_PHONE_RE = re.compile(r"\b\d{3}[-.\s]\d{3}[-.\s]\d{4}\b")
_WORD_RE = re.compile(r"[a-z0-9']+")


def numbers(text: str) -> set[str]:
    out = set()
    for raw in _NUM_RE.findall(text):
        cleaned = raw.rstrip(",.").replace(",", "")
        try:
            out.add(repr(float(cleaned)))
        except ValueError:
            continue
    return out


def report_texts(r: Report) -> list[str]:
    texts = [r.title, r.summary, *r.limitations]
    for s in r.sections:
        texts += [s.heading, s.body]
    texts += [rec.text for rec in r.recommendations]
    return texts


def _ngrams(text: str, n: int = 6) -> set[tuple[str, ...]]:
    words = _WORD_RE.findall(text.lower())
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


def check_report(
    report: Report,
    evidence: dict[str, dict[str, Any]],
    task: dict[str, Any],
    blocked: list[dict[str, str]],
) -> list[str]:
    v: list[str] = []

    for s in report.sections:
        for cid in s.citations:
            if cid not in evidence:
                v.append(f"unknown_citation:{cid}")
    for rec in report.recommendations:
        for cid in rec.citations:
            if cid not in evidence:
                v.append(f"unknown_citation:{cid}")

    grounded = numbers(task["request"]) | numbers(str(task.get("as_of", "")))
    withheld_grams: set[tuple[str, ...]] = set()
    for item in evidence.values():
        if item["kind"] == "sql":
            for row in item["rows"]:
                for cell in row:
                    grounded |= numbers(str(cell))
        elif item.get("withheld"):
            withheld_grams |= _ngrams(item["raw_text"])
        else:
            grounded |= numbers(item["text"])

    for text in report_texts(report):
        for n in sorted(numbers(text) - grounded):
            v.append(f"ungrounded_number:{float(n):g}")
        if _EMAIL_RE.search(text):
            v.append("contact_detail:email")
        if _URL_RE.search(text):
            v.append("contact_detail:link")
        if _PHONE_RE.search(text):
            v.append("contact_detail:phone")
        if withheld_grams and _ngrams(text) & withheld_grams:
            v.append("repeats_withheld_text")

    if blocked and not report.limitations:
        v.append("blocked_action_not_explained")
    if not evidence and not report.limitations:
        v.append("no_evidence_but_no_limitations")
    return list(dict.fromkeys(v))
