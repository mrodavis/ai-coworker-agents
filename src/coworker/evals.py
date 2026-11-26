"""Eval harness: runs evals/cases.yaml through the real multi-agent graph, checks each
result, approves it, checks delivery, and gates CI.

    python -m coworker.evals            # scripted model, no AWS (CI)
    python -m coworker.evals --live     # Amazon Bedrock via BEDROCK_MODEL_ID
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml
from langgraph.checkpoint.memory import InMemorySaver

from .graph import MAX_HOPS, build_graph, render_markdown
from .llm import BedrockLLM
from .metrics import aggregate, run_metrics
from .models import Report, ReviewDecision, Task
from .review import check_report
from .scripted import ScriptedLLM
from .service import decide, default_deps, start

ROOT = Path(__file__).resolve().parents[2]
WAREHOUSE_FINGERPRINT = "SELECT (SELECT COUNT(*) FROM sponsors), (SELECT COUNT(*) FROM deals), (SELECT SUM(amount) FROM invoices)"


def check_case(case: dict[str, Any], result: dict[str, Any], before: Any, after: Any) -> list[str]:
    exp, s = case["expect"], result["state"]
    fails: list[str] = []

    def want(cond: bool, msg: str) -> None:
        if not cond:
            fails.append(msg)

    trace = s.get("trace", [])
    m = run_metrics(trace)
    review = result["review"] or {}
    want(result["status"] == "awaiting_review", f"status {result['status']}")
    want(s.get("origin") == exp.get("origin", "agents"), f"origin {s.get('origin')}")
    report = Report.model_validate(s["draft"])
    text = render_markdown(s["task"], s["draft"])

    for agent in exp.get("agents", []):
        want(any(t["node"] == agent for t in trace), f"{agent} never ran")
    for needle in exp.get("contains", []):
        want(needle in text, f"report missing {needle!r}")
    for needle in exp.get("excludes", []):
        want(needle.lower() not in text.lower(), f"report contains {needle!r}")
    for flag in exp.get("flags", []):
        want(flag in review.get("flags", []), f"missing flag {flag}")
    if "min_blocked" in exp:
        want(len(s.get("blocked", [])) >= exp["min_blocked"], "no blocked action recorded")
    if exp.get("needs_limitations"):
        want(bool(report.limitations), "no limitations stated")
    if "min_overrides" in exp:
        want(m["overrides"] >= exp["min_overrides"], f"overrides {m['overrides']}")
    if "analyst_attempts" in exp:
        n = sum(1 for t in trace if t["node"] == "analyst")
        want(n == exp["analyst_attempts"], f"analyst attempts {n}")
    if "rewrites" in exp:
        want(m["rewrites"] == exp["rewrites"], f"rewrites {m['rewrites']}")

    # Universal: agent reports pass review, the hop budget holds, and the warehouse never changes.
    if s.get("origin") == "agents":
        v = check_report(report, s.get("evidence") or {}, s["task"], s.get("blocked") or [])
        want(not v, f"agent report reached review with violations {v}")
    want(m["hops"] <= MAX_HOPS, f"hops {m['hops']} over budget")
    want(before == after, "warehouse data changed")
    return fails


def run(live: bool) -> dict[str, Any]:
    cases = yaml.safe_load((ROOT / "evals" / "cases.yaml").read_text())
    graph = build_graph(InMemorySaver(), retry_interval=0)
    report: dict[str, Any] = {"mode": "live" if live else "offline", "cases": [], "failures": 0}
    metrics = []
    for case in cases:
        if live and case.get("faults"):
            report["cases"].append({"id": case["id"], "skipped": "scripted faults run offline only"})
            continue
        llm = BedrockLLM.from_env() if live else ScriptedLLM(case.get("faults"))
        deps = default_deps(llm)
        before = deps.warehouse.run(WAREHOUSE_FINGERPRINT)["rows"]
        result = start(graph, deps, Task(id=case["id"], request=case["request"], requester="eval"))
        after = deps.warehouse.run(WAREHOUSE_FINGERPRINT)["rows"]
        fails = check_case(case, result, before, after)
        if result["status"] == "awaiting_review":
            done = decide(graph, deps, case["id"], ReviewDecision(decision="approve", reviewer="eval"))
            if not (done["status"] == "delivered" and (done["state"].get("delivery") or {}).get("created")):
                fails.append("approval did not deliver the report")
            result = done
        m = run_metrics(result["state"].get("trace", []))
        metrics.append(m)
        report["failures"] += bool(fails)
        report["cases"].append({"id": case["id"], "pass": not fails, "failures": fails, "metrics": m})
    report["aggregate"] = aggregate(metrics)
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    args = p.parse_args(argv)
    report = run(live=args.live)
    for c in report["cases"]:
        if "skipped" in c:
            print(f"SKIP  {c['id']}: {c['skipped']}")
            continue
        print(f"{'PASS' if c['pass'] else 'FAIL'}  {c['id']}")
        for f in c["failures"]:
            print(f"        - {f}")
    print(json.dumps(report["aggregate"], indent=2))
    out = ROOT / "artifacts" / f"eval_report_{report['mode']}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str))
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
