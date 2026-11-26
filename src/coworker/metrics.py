"""Per-run and aggregate metrics from the trace: hops, overrides, tool success,
blocked writes, review pass rate, fallbacks, tokens."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def run_metrics(trace: list[dict[str, Any]]) -> dict[str, Any]:
    tools = [t for t in trace if t["kind"] == "tool" and t["node"] != "deliver"]
    llm = [t for t in trace if t["kind"] == "llm"]
    reviews = [t for t in trace if t["node"] == "reviewer"]
    sup = [t for t in trace if t["node"] == "supervisor" and t["kind"] == "llm"]
    return {
        "hops": sum(1 for t in sup if t.get("chosen") not in (None, "finish")),
        "overrides": sum(1 for t in sup if t.get("override")),
        "tool_calls": len(tools),
        "tool_ok": sum(t["ok"] for t in tools),
        "sql_rejected": sum(1 for t in tools if t.get("error") == "rejected"),
        "llm_calls": len(llm),
        "llm_ok": sum(t["ok"] for t in llm),
        "first_review_passed": bool(reviews) and reviews[0]["ok"],
        "rewrites": sum(1 for t in trace if t["node"] == "writer" and t.get("rewrite")),
        "fallback": any(t["node"] == "fallback" for t in trace),
        "input_tokens": sum(t.get("input_tokens") or 0 for t in llm),
        "output_tokens": sum(t.get("output_tokens") or 0 for t in llm),
    }


def aggregate(runs: Iterable[dict[str, Any]]) -> dict[str, Any]:
    runs = list(runs)
    n = max(len(runs), 1)
    tools = sum(r["tool_calls"] for r in runs) or 1
    llm = sum(r["llm_calls"] for r in runs) or 1
    return {
        "runs": len(runs),
        "avg_hops": round(sum(r["hops"] for r in runs) / n, 2),
        "tool_success": round(sum(r["tool_ok"] for r in runs) / tools, 3),
        "llm_success": round(sum(r["llm_ok"] for r in runs) / llm, 3),
        "first_review_pass_rate": round(sum(r["first_review_passed"] for r in runs) / n, 3),
        "fallback_rate": round(sum(r["fallback"] for r in runs) / n, 3),
        "supervisor_overrides": sum(r["overrides"] for r in runs),
        "sql_writes_blocked": sum(r["sql_rejected"] for r in runs),
    }
