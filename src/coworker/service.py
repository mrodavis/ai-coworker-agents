"""Start a task (runs until the human review interrupt) and resume it with a decision.
Shared by the API, the CLI and the evals."""

from __future__ import annotations

import os
from typing import Any

from langgraph.types import Command

from .graph import Deps, Outbox
from .kb import KnowledgeBase
from .llm import BedrockLLM, StructuredLLM
from .models import ReviewDecision, Task
from .scripted import ScriptedLLM
from .warehouse import Warehouse


def llm_from_env() -> StructuredLLM:
    mode = os.environ.get("LLM_MODE", "offline")
    if mode == "bedrock":
        return BedrockLLM.from_env()
    if mode == "offline":
        return ScriptedLLM()
    raise RuntimeError(f"unknown LLM_MODE {mode!r} (use offline or bedrock)")


def default_deps(llm: StructuredLLM | None = None, **overrides: Any) -> Deps:
    deps = Deps(llm=llm or llm_from_env(), warehouse=Warehouse.fresh(), kb=KnowledgeBase(), outbox=Outbox())
    for k, v in overrides.items():
        setattr(deps, k, v)
    return deps


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 60}


def snapshot(graph: Any, thread_id: str) -> dict[str, Any]:
    snap = graph.get_state(_config(thread_id))
    if not snap.values:
        raise KeyError(thread_id)
    pending = [i.value for i in snap.interrupts] if snap.interrupts else []
    values = dict(snap.values)
    return {
        "thread_id": thread_id,
        "status": "awaiting_review" if pending else values.get("status", "running"),
        "review": pending[0] if pending else None,
        "state": values,
    }


def start(graph: Any, deps: Deps, task: Task) -> dict[str, Any]:
    graph.invoke({"task": task.model_dump(mode="json")}, _config(task.id), context=deps)
    return snapshot(graph, task.id)


def decide(graph: Any, deps: Deps, thread_id: str, decision: ReviewDecision) -> dict[str, Any]:
    current = snapshot(graph, thread_id)
    if current["status"] != "awaiting_review":
        raise ValueError(f"task {thread_id} is {current['status']}, not awaiting review")
    graph.invoke(Command(resume=decision.model_dump(mode="json")), _config(thread_id), context=deps)
    return snapshot(graph, thread_id)
