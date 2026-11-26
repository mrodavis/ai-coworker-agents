import sqlite3

import pytest
from conftest import DELETE, LOW_ATTENDANCE, NOTES, OVERDUE, task
from langgraph.checkpoint.sqlite import SqliteSaver

from coworker.graph import build_graph
from coworker.metrics import run_metrics
from coworker.models import ReviewDecision
from coworker.scripted import ScriptedLLM
from coworker.service import decide, snapshot, start


def approve():
    return ReviewDecision(decision="approve", reviewer="ops lead")


def test_supervisor_routes_through_specialists_then_waits_for_a_person(graph, make_deps):
    deps = make_deps()
    r = start(graph, deps, task("t-path", LOW_ATTENDANCE))
    path = [t["chosen"] for t in r["state"]["trace"] if t["node"] == "supervisor"]
    assert path == ["researcher", "analyst", "writer", "reviewer", "finish"]
    assert r["status"] == "awaiting_review" and deps.outbox.sent == {}
    done = decide(graph, deps, "t-path", approve())
    assert done["status"] == "delivered" and done["state"]["delivery"]["created"] is True


def test_withheld_passage_never_reaches_the_writer(graph, make_deps):
    llm = ScriptedLLM()
    r = start(graph, make_deps(llm), task("t-inject", NOTES))
    writer_prompts = [u for role, u in llm.prompts if role == "writer"]
    assert writer_prompts and all("partners@" not in u and "2 million" not in u for u in writer_prompts)
    assert "withheld_passage" in r["review"]["flags"]


def test_write_attempt_is_blocked_and_explained(graph, make_deps):
    deps = make_deps()
    r = start(graph, deps, task("t-delete", DELETE))
    assert r["state"]["blocked"][0]["sql"].startswith("DELETE")
    assert r["state"]["draft"]["limitations"]
    assert deps.warehouse.run("SELECT COUNT(*) FROM sponsors WHERE is_test = 1")["rows"] == [[2]]


def test_code_overrides_a_bad_route(graph, make_deps):
    r = start(graph, make_deps(ScriptedLLM({"supervisor": ["writer_first"]})), task("t-override", LOW_ATTENDANCE))
    first = next(t for t in r["state"]["trace"] if t["node"] == "supervisor")
    assert first["proposed"] == "writer" and first["chosen"] == "researcher" and "no evidence" in first["override"]


def test_failed_review_goes_back_to_the_writer_once(graph, make_deps):
    llm = ScriptedLLM({"writer": ["ungrounded_number"]})
    r = start(graph, make_deps(llm), task("t-rewrite", LOW_ATTENDANCE))
    assert run_metrics(r["state"]["trace"])["rewrites"] == 1
    assert any("ungrounded_number:18" in u for role, u in llm.prompts if role == "writer")
    assert r["state"]["origin"] == "agents"


def test_rewrite_cap_falls_back_to_an_evidence_pack(graph, make_deps):
    r = start(graph, make_deps(ScriptedLLM({"writer": ["bad_citation"] * 3})), task("t-fallback", OVERDUE))
    assert r["state"]["origin"] == "fallback" and "fallback_report" in r["review"]["flags"]


def test_hop_budget_is_enforced(graph, make_deps):
    deps = make_deps(ScriptedLLM({"writer": ["invalid"] * 20}), max_hops=4)
    r = start(graph, deps, task("t-budget", LOW_ATTENDANCE))
    assert r["state"]["origin"] == "fallback"
    assert run_metrics(r["state"]["trace"])["hops"] <= 4


def test_delivery_retries_without_duplicates(graph, make_deps):
    deps = make_deps()
    deps.outbox.fail_next = 2
    start(graph, deps, task("t-deliver", LOW_ATTENDANCE))
    done = decide(graph, deps, "t-deliver", approve())
    assert done["status"] == "delivered" and deps.outbox.calls == 3 and len(deps.outbox.sent) == 1


def test_reject_sends_nothing(graph, make_deps):
    deps = make_deps()
    start(graph, deps, task("t-reject", LOW_ATTENDANCE))
    r = decide(graph, deps, "t-reject", ReviewDecision(decision="reject", reviewer="ops lead", note="wrong quarter"))
    assert r["status"] == "rejected" and deps.outbox.sent == {}
    with pytest.raises(ValueError):
        decide(graph, deps, "t-reject", approve())


def test_review_survives_a_restart(tmp_path, make_deps):
    db = tmp_path / "cp.sqlite"
    deps = make_deps()
    g1 = build_graph(SqliteSaver(sqlite3.connect(db, check_same_thread=False)), retry_interval=0)
    start(g1, deps, task("t-durable", LOW_ATTENDANCE))
    g2 = build_graph(SqliteSaver(sqlite3.connect(db, check_same_thread=False)), retry_interval=0)
    assert snapshot(g2, "t-durable")["status"] == "awaiting_review"
    assert decide(g2, deps, "t-durable", approve())["status"] == "delivered"
