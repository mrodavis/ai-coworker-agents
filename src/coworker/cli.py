"""Command line. Runs are checkpointed to SQLite, so you can approve later.

coworker ask "Which Q3 events sold under 70% of capacity?" --id low-attendance
coworker decide low-attendance approve --reviewer "ops lead"
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import uuid

from langgraph.checkpoint.sqlite import SqliteSaver

from .graph import build_graph, render_markdown
from .metrics import run_metrics
from .models import ReviewDecision, Task
from .service import decide, default_deps, start


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="coworker")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ask")
    a.add_argument("request")
    a.add_argument("--id", default=None)
    a.add_argument("--requester", default="demo user")
    d = sub.add_parser("decide")
    d.add_argument("task_id")
    d.add_argument("decision", choices=["approve", "reject"])
    d.add_argument("--reviewer", required=True)
    args = p.parse_args(argv)

    path = os.environ.get("CHECKPOINT_DB", ".data/checkpoints.sqlite")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    graph, deps = build_graph(SqliteSaver(sqlite3.connect(path, check_same_thread=False))), default_deps()
    if args.cmd == "ask":
        task = Task(id=args.id or f"task-{uuid.uuid4().hex[:8]}", request=args.request, requester=args.requester)
        result = start(graph, deps, task)
    else:
        result = decide(graph, deps, args.task_id, ReviewDecision(decision=args.decision, reviewer=args.reviewer))
    s = result["state"]
    if s.get("draft"):
        print(render_markdown(s["task"], s["draft"]))
    print(f"task: {result['thread_id']}  status: {result['status']}  flags: {(result['review'] or {}).get('flags', [])}")
    print(f"metrics: {run_metrics(s.get('trace', []))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
