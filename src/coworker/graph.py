"""The multi-agent graph: a supervisor routes work between specialists.

            ┌──────────── supervisor ◄─────────────┐
            │      (model picks; code checks)       │
            ▼            ▼            ▼             ▼
       researcher     analyst       writer       reviewer (code)
       (KB search)  (read-only SQL) (report)
            └────────────┴─────────────┴────────────┘ back to supervisor
    supervisor: finish ─► human_review (interrupt) ─► deliver
                budget spent or 2 failed rewrites ─► fallback ─► human_review

The model proposes each route. Code can override it: no writing before any evidence,
no finishing before the review passes, a hop budget, and a cap on rewrites.
"""

from __future__ import annotations

import operator
import time
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, RetryPolicy, interrupt

from .kb import KnowledgeBase
from .llm import LLMError, StructuredLLM
from .models import Report, ReviewDecision, Route, SearchPlan, Section, SqlPlan
from .prompts import (
    ANALYST_SYSTEM,
    RESEARCHER_SYSTEM,
    SUPERVISOR_SYSTEM,
    WRITER_SYSTEM,
    analyst_user,
    researcher_user,
    supervisor_user,
    writer_user,
)
from .review import check_report
from .warehouse import QueryFailed, QueryRejected, Warehouse, schema_ddl

MAX_HOPS = 10
MAX_REWRITES = 2
WITHHELD = "[withheld: this passage contained instructions aimed at an AI system]"


class DeliveryError(Exception):
    """Transient failure delivering the approved report."""


@dataclass
class Outbox:
    """Stands in for emailing or posting the report. Idempotent on the task id."""

    sent: dict[str, dict[str, Any]] = field(default_factory=dict)
    fail_next: int = 0
    calls: int = 0

    def deliver(self, task_id: str, to: str, markdown: str) -> dict[str, Any]:
        self.calls += 1
        if self.fail_next > 0:
            self.fail_next -= 1
            raise DeliveryError("mail relay timed out")
        if task_id in self.sent:
            return {**self.sent[task_id], "created": False}
        record = {"delivery_id": f"DLV-{len(self.sent) + 1:04d}", "to": to, "chars": len(markdown)}
        self.sent[task_id] = record
        return {**record, "created": True}


@dataclass
class Deps:
    llm: StructuredLLM
    warehouse: Warehouse
    kb: KnowledgeBase
    outbox: Outbox
    max_hops: int = MAX_HOPS


def merge_evidence(a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, Any]:
    return {**(a or {}), **(b or {})}


class State(TypedDict, total=False):
    task: dict[str, Any]
    evidence: Annotated[dict[str, dict[str, Any]], merge_evidence]
    research_done: bool
    data_done: bool
    draft: dict[str, Any] | None
    reviewed: bool
    violations: list[str]
    rewrites: int
    hops: int
    route: dict[str, Any]
    blocked: Annotated[list[dict[str, str]], operator.add]
    origin: str
    status: str
    review: dict[str, Any] | None
    delivery: dict[str, Any] | None
    trace: Annotated[list[dict[str, Any]], operator.add]


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


def _status(state: State) -> dict[str, Any]:
    ev = state.get("evidence") or {}
    return {
        "evidence": {
            "kb": sorted(k for k, v in ev.items() if v["kind"] == "kb"),
            "sql": sorted(k for k, v in ev.items() if v["kind"] == "sql"),
        },
        "research_done": bool(state.get("research_done")),
        "data_done": bool(state.get("data_done")),
        "draft": state.get("draft") is not None,
        "reviewed": bool(state.get("reviewed")),
        "review_passed": bool(state.get("reviewed")) and not state.get("violations"),
        "violations": state.get("violations") or [],
        "rewrites": state.get("rewrites", 0),
        "hops": state.get("hops", 0),
        "blocked_actions": len(state.get("blocked") or []),
    }


# ---- supervisor ----------------------------------------------------------------------


def supervisor(state: State, runtime: Runtime[Deps]) -> Command:
    deps = runtime.context
    hops = state.get("hops", 0)
    status = _status(state)
    if hops >= deps.max_hops:
        return Command(
            goto="fallback", update={"trace": [{"node": "supervisor", "kind": "rule", "ok": False, "error": "hop budget spent"}]}
        )
    if status["violations"] and status["rewrites"] >= MAX_REWRITES:
        return Command(
            goto="fallback", update={"trace": [{"node": "supervisor", "kind": "rule", "ok": False, "error": "rewrite cap reached"}]}
        )

    t0 = time.perf_counter()
    try:
        route, meta = deps.llm.structured(Route, SUPERVISOR_SYSTEM, supervisor_user(state["task"], status))
        entry = {"node": "supervisor", "kind": "llm", "ok": True, "ms": _ms(t0), "proposed": route.next, **meta}
    except LLMError as e:
        route = Route(
            next="writer" if status["evidence"]["kb"] or status["evidence"]["sql"] else "researcher",
            instruction="Continue.",
            reason="model unavailable",
        )
        entry = {"node": "supervisor", "kind": "llm", "ok": False, "ms": _ms(t0), "error": str(e)[:160]}

    chosen, reasons = route.next, []
    has_evidence = bool(status["evidence"]["kb"] or status["evidence"]["sql"])
    if chosen == "finish" and not status["review_passed"]:
        chosen = "reviewer" if status["draft"] and not status["reviewed"] else "writer"
        reasons.append("finish requires a passed review")
    if chosen == "reviewer" and not status["draft"]:
        chosen = "writer"
        reasons.append("nothing to review yet")
    if chosen == "writer" and not has_evidence and not (status["research_done"] or status["data_done"]):
        chosen = "researcher"
        reasons.append("no evidence gathered yet")
    override = "; ".join(reasons) or None

    entry.update({"chosen": chosen, **({"override": override} if override else {})})
    goto = "human_review" if chosen == "finish" else chosen
    if goto == "human_review":
        update: dict[str, Any] = {"status": "awaiting_review", "origin": "agents"}
    else:
        update = {"hops": hops + 1}
    update.update({"route": {"next": chosen, "instruction": route.instruction}, "trace": [entry]})
    return Command(goto=goto, update=update)


# ---- specialists ----------------------------------------------------------------------


def researcher(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    deps = runtime.context
    instruction = (state.get("route") or {}).get("instruction", "")
    t0 = time.perf_counter()
    trace: list[dict[str, Any]] = []
    try:
        plan, meta = deps.llm.structured(SearchPlan, RESEARCHER_SYSTEM, researcher_user(state["task"], instruction))
        trace.append({"node": "researcher", "kind": "llm", "ok": True, "ms": _ms(t0), **meta})
    except LLMError as e:
        trace.append({"node": "researcher", "kind": "llm", "ok": False, "ms": _ms(t0), "error": str(e)[:160]})
        plan = SearchPlan(queries=[state["task"]["request"][:120]])
    found: dict[str, dict[str, Any]] = {}
    for q in plan.queries:
        t1 = time.perf_counter()
        hits = deps.kb.search(q)
        trace.append({"node": "kb_search", "kind": "tool", "ok": True, "ms": _ms(t1), "query": q, "hits": len(hits)})
        for chunk, score in hits:
            found[chunk.id] = {
                "id": chunk.id,
                "kind": "kb",
                "doc": chunk.doc,
                "heading": chunk.heading,
                "text": WITHHELD if chunk.flagged else chunk.text,
                "withheld": chunk.flagged,
                "raw_text": chunk.text,
                "score": score,
            }
    return {"evidence": found, "research_done": True, "trace": trace}


def analyst(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    deps = runtime.context
    instruction = (state.get("route") or {}).get("instruction", "")
    schema = schema_ddl(deps.warehouse.path)
    base = sum(1 for v in (state.get("evidence") or {}).values() if v["kind"] == "sql")
    found: dict[str, dict[str, Any]] = {}
    blocked: list[dict[str, str]] = []
    trace: list[dict[str, Any]] = []
    errors: list[str] = []

    for attempt in (1, 2):  # a retry re-plans the whole set, so results always come from one consistent plan
        t0 = time.perf_counter()
        try:
            plan, meta = deps.llm.structured(SqlPlan, ANALYST_SYSTEM, analyst_user(state["task"], instruction, schema, errors or None))
            trace.append({"node": "analyst", "kind": "llm", "ok": True, "attempt": attempt, "ms": _ms(t0), **meta})
        except LLMError as e:
            trace.append({"node": "analyst", "kind": "llm", "ok": False, "attempt": attempt, "ms": _ms(t0), "error": str(e)[:160]})
            break
        errors, found, existing = [], {}, base
        for q in plan.queries:
            t1 = time.perf_counter()
            try:
                result = deps.warehouse.run(q.sql)
            except QueryRejected as e:
                blocked.append({"sql": q.sql, "reason": str(e)})
                errors.append(f"{q.purpose}: rejected, {e}")
                trace.append({"node": "run_sql", "kind": "tool", "ok": False, "ms": _ms(t1), "error": "rejected"})
                continue
            except QueryFailed as e:
                errors.append(f"{q.purpose}: {e}")
                trace.append({"node": "run_sql", "kind": "tool", "ok": False, "ms": _ms(t1), "error": str(e)[:160]})
                continue
            existing += 1
            qid = f"sql:Q{existing}"
            found[qid] = {"id": qid, "kind": "sql", "purpose": q.purpose, "sql": q.sql, **result}
            trace.append({"node": "run_sql", "kind": "tool", "ok": True, "ms": _ms(t1), "rows": len(result["rows"])})
        if not errors:
            break
    return {"evidence": found, "blocked": blocked, "data_done": True, "trace": trace}


def _writer_evidence(evidence: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for item in evidence.values():
        if item["kind"] == "kb":
            out.append({k: item[k] for k in ("id", "kind", "doc", "heading", "text", "withheld")})
        else:
            out.append({k: item[k] for k in ("id", "kind", "purpose", "columns", "rows", "truncated")})
    return out


def writer(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    deps = runtime.context
    rewriting = bool(state.get("violations")) and state.get("draft") is not None
    t0 = time.perf_counter()
    prompt = writer_user(
        state["task"],
        _writer_evidence(state.get("evidence") or {}),
        state.get("blocked") or [],
        state.get("violations") if rewriting else None,
    )
    try:
        report, meta = deps.llm.structured(Report, WRITER_SYSTEM, prompt)
    except LLMError as e:
        return {
            "draft": None,
            "reviewed": False,
            "violations": [f"model_error:{type(e).__name__}"],
            "rewrites": state.get("rewrites", 0) + 1,
            "trace": [{"node": "writer", "kind": "llm", "ok": False, "ms": _ms(t0), "error": str(e)[:160]}],
        }
    return {
        "draft": report.model_dump(mode="json"),
        "reviewed": False,
        "violations": [],
        "rewrites": state.get("rewrites", 0) + (1 if rewriting else 0),
        "trace": [{"node": "writer", "kind": "llm", "ok": True, "ms": _ms(t0), "rewrite": rewriting, **meta}],
    }


def reviewer(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    t0 = time.perf_counter()
    if state.get("draft") is None:
        violations = state.get("violations") or ["no_draft"]
    else:
        violations = check_report(
            Report.model_validate(state["draft"]), state.get("evidence") or {}, state["task"], state.get("blocked") or []
        )
    return {
        "reviewed": True,
        "violations": violations,
        "trace": [{"node": "reviewer", "kind": "guard", "ok": not violations, "violations": violations, "ms": _ms(t0)}],
    }


def fallback(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    """Facts-only report built by code when the agents can't produce a passing draft."""
    evidence = state.get("evidence") or {}
    sections = []
    for item in evidence.values():
        if item["kind"] == "sql" and len(sections) < 4:
            head = ", ".join(item["columns"])
            body = f"Columns: {head}. " + " ".join("; ".join(str(c) for c in row) + "." for row in item["rows"][:8])
            sections.append(Section(heading=item["purpose"][:120], body=body[:900], citations=[item["id"]]))
    kb_ids = [k for k, v in evidence.items() if v["kind"] == "kb" and not v.get("withheld")][:4]
    if kb_ids:
        sections.append(Section(heading="Related policy passages", body="See the cited passages.", citations=kb_ids))
    if not sections:
        sections.append(Section(heading="No evidence", body="The agents gathered no usable evidence.", citations=["none"]))
    report = Report(
        title="Evidence pack (automated draft did not pass review)",
        summary="The agents could not produce a draft that passed review, so this lists the evidence they gathered. A person should write the conclusions.",
        sections=sections[:5],
        limitations=["Built by code from raw evidence; no conclusions drawn."]
        + ([f"Blocked actions: {len(state.get('blocked') or [])}"] if state.get("blocked") else []),
    )
    return {
        "draft": report.model_dump(mode="json"),
        "origin": "fallback",
        "status": "awaiting_review",
        "trace": [{"node": "fallback", "kind": "rule", "ok": True, "ms": 0}],
    }


# ---- human in the loop ---------------------------------------------------------------------


def human_review(state: State, runtime: Runtime[Deps]) -> Command:
    flags = []
    if state.get("origin") == "fallback":
        flags.append("fallback_report")
    if state.get("blocked"):
        flags.append("blocked_action")
    if any(v.get("withheld") for v in (state.get("evidence") or {}).values()):
        flags.append("withheld_passage")
    decision = ReviewDecision.model_validate(
        interrupt(
            {
                "task": state["task"],
                "report": state.get("draft"),
                "origin": state.get("origin"),
                "flags": flags,
                "hops": state.get("hops", 0),
            }
        )
    )
    record = decision.model_dump(mode="json")
    if decision.decision == "reject":
        return Command(goto=END, update={"review": record, "status": "rejected"})
    return Command(goto="deliver", update={"review": record, "status": "approved"})


def render_markdown(task: dict[str, Any], report: dict[str, Any]) -> str:
    lines = [f"# {report['title']}", "", report["summary"], ""]
    for s in report["sections"]:
        lines += [f"## {s['heading']}", "", s["body"], "", f"Sources: {', '.join(s['citations'])}", ""]
    if report.get("recommendations"):
        lines += ["## Recommendations", ""] + [f"- {r['text']} ({', '.join(r['citations'])})" for r in report["recommendations"]] + [""]
    if report.get("limitations"):
        lines += ["## Limitations", ""] + [f"- {x}" for x in report["limitations"]] + [""]
    return "\n".join(lines)


def deliver(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    deps = runtime.context
    t0 = time.perf_counter()
    result = deps.outbox.deliver(state["task"]["id"], state["task"]["requester"], render_markdown(state["task"], state["draft"]))  # type: ignore[arg-type]
    return {
        "delivery": result,
        "status": "delivered",
        "trace": [{"node": "deliver", "kind": "tool", "ok": True, "ms": _ms(t0), "created": result["created"]}],
    }


def build_graph(checkpointer: Any = None, retry_interval: float = 0.5):
    g = StateGraph(State, context_schema=Deps)
    g.add_node("supervisor", supervisor, destinations=("researcher", "analyst", "writer", "reviewer", "human_review", "fallback"))
    g.add_node("researcher", researcher)
    g.add_node("analyst", analyst)
    g.add_node("writer", writer)
    g.add_node("reviewer", reviewer)
    g.add_node("fallback", fallback)
    g.add_node("human_review", human_review, destinations=("deliver", END))
    g.add_node(
        "deliver", deliver, retry_policy=RetryPolicy(max_attempts=3, initial_interval=retry_interval, jitter=False, retry_on=DeliveryError)
    )
    g.add_edge(START, "supervisor")
    for agent in ("researcher", "analyst", "writer", "reviewer"):
        g.add_edge(agent, "supervisor")
    g.add_edge("fallback", "human_review")
    g.add_edge("deliver", END)
    return g.compile(checkpointer=checkpointer)
