"""Internal HTTP API: submit a request, read its status and trace, approve or reject the report.
Staff bearer token on every route except /healthz. Raw withheld passages never leave the service."""

from __future__ import annotations

import hmac
import os
import sqlite3
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from langgraph.checkpoint.sqlite import SqliteSaver

from .graph import Deps, build_graph, render_markdown
from .metrics import run_metrics
from .models import ReviewDecision, Task
from .service import decide, default_deps, snapshot, start


def public_view(result: dict[str, Any]) -> dict[str, Any]:
    s = result["state"]
    evidence = [{k: v for k, v in item.items() if k != "raw_text"} for item in (s.get("evidence") or {}).values()]
    report = s.get("draft")
    return {
        "task_id": result["thread_id"],
        "status": result["status"],
        "origin": s.get("origin"),
        "report": report,
        "markdown": render_markdown(s["task"], report) if report else None,
        "review": result["review"],
        "blocked_actions": s.get("blocked", []),
        "evidence": evidence,
        "delivery": s.get("delivery"),
    }


def create_app(graph: Any = None, deps: Deps | None = None, token: str | None = None) -> FastAPI:
    token = token or os.environ.get("STAFF_TOKEN")
    if not token:
        raise RuntimeError("Set STAFF_TOKEN")
    if graph is None:
        path = os.environ.get("CHECKPOINT_DB", ".data/checkpoints.sqlite")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        graph = build_graph(SqliteSaver(sqlite3.connect(path, check_same_thread=False)))
    deps = deps or default_deps()
    app = FastAPI(title="AI coworker")

    def staff(authorization: str = Header(default="")) -> None:
        supplied = authorization.removeprefix("Bearer ").strip()
        if not supplied or not hmac.compare_digest(supplied, token):
            raise HTTPException(status_code=401, detail="missing or invalid staff token")

    def load(task_id: str) -> dict[str, Any]:
        try:
            return snapshot(graph, task_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="unknown task") from None

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "model": deps.llm.name}

    @app.post("/tasks", status_code=201, dependencies=[Depends(staff)])
    def create_task(task: Task) -> dict[str, Any]:
        try:
            snapshot(graph, task.id)
            raise HTTPException(status_code=409, detail="task id already used")
        except KeyError:
            pass
        return public_view(start(graph, deps, task))

    @app.get("/tasks/{task_id}", dependencies=[Depends(staff)])
    def get_task(task_id: str) -> dict[str, Any]:
        return public_view(load(task_id))

    @app.get("/tasks/{task_id}/trace", dependencies=[Depends(staff)])
    def get_trace(task_id: str) -> dict[str, Any]:
        trace = load(task_id)["state"].get("trace", [])
        return {"trace": trace, "metrics": run_metrics(trace)}

    @app.post("/tasks/{task_id}/decision", dependencies=[Depends(staff)])
    def post_decision(task_id: str, decision: ReviewDecision) -> dict[str, Any]:
        load(task_id)
        try:
            return public_view(decide(graph, deps, task_id, decision))
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e)) from None

    return app
