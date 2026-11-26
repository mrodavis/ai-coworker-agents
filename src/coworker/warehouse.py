"""The analyst's only data tool: read-only SQL against the warehouse.

Defense in depth, so a model-written query can read but never change data:
1. the connection is opened read-only (SQLite `mode=ro`),
2. an authorizer callback allows only SELECT and reads of allowlisted tables,
3. one statement per call, a row cap and an operation budget (runaway queries stop).
"""

from __future__ import annotations

import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

ALLOWED_TABLES = {"sponsors", "deals", "events", "attendance", "activations", "invoices"}
MAX_ROWS = 200
MAX_VM_STEPS = 2_000_000  # progress handler fires every 1,000 steps


class QueryRejected(Exception):
    """The query tried something the tool does not allow (writes, other tables, several statements)."""


class QueryFailed(Exception):
    """The query was allowed but SQLite could not run it (syntax, unknown column)."""


def build_database(path: Path | None = None) -> Path:
    """Create the warehouse file from the seed SQL. Returns its path."""
    path = path or Path(tempfile.mkdtemp(prefix="coworker-")) / "warehouse.db"
    seed = resources.files("coworker").joinpath("data", "warehouse.sql").read_text()
    with sqlite3.connect(path) as conn:
        conn.executescript(seed)
    return path


def schema_ddl(path: Path) -> str:
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        rows = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
    return "\n\n".join(r[0] for r in rows)


def _authorizer(action: int, arg1: Any, arg2: Any, _db: Any, _trigger: Any) -> int:
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if arg1 in ALLOWED_TABLES else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_DENY if str(arg2).lower() in {"load_extension", "readfile", "writefile"} else sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY  # writes, PRAGMA, ATTACH, schema tables, recursive CTEs


@dataclass
class Warehouse:
    path: Path
    queries_run: int = 0
    blocked: list[str] = field(default_factory=list)

    @classmethod
    def fresh(cls) -> "Warehouse":
        return cls(build_database())

    def run(self, sql: str) -> dict[str, Any]:
        statement = sql.strip().rstrip(";").strip()
        if not statement:
            raise QueryRejected("empty query")
        if ";" in statement:
            raise QueryRejected("one statement per call")
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
        steps = {"n": 0}

        def budget() -> int:
            steps["n"] += 1000
            return 1 if steps["n"] > MAX_VM_STEPS else 0

        conn.set_authorizer(_authorizer)
        conn.set_progress_handler(budget, 1000)
        started = time.perf_counter()
        try:
            cur = conn.execute(statement)
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(MAX_ROWS + 1)
        except sqlite3.DatabaseError as e:
            msg = str(e)
            if any(k in msg for k in ("not authorized", "prohibited", "readonly", "read-only")):
                self.blocked.append(statement)
                raise QueryRejected("only read-only SELECT queries on the warehouse tables are allowed") from e
            if "interrupted" in msg:
                raise QueryRejected("query exceeded the work budget") from e
            raise QueryFailed(msg) from e
        finally:
            conn.close()
        self.queries_run += 1
        truncated = len(rows) > MAX_ROWS
        return {
            "columns": columns,
            "rows": [list(r) for r in rows[:MAX_ROWS]],
            "truncated": truncated,
            "ms": round((time.perf_counter() - started) * 1000, 1),
        }
