"""Deterministic stand-in for the model, so tests, evals and CI run with no AWS
account. It reads the same tagged JSON blocks the real model receives.

It tests the system around the model: routing, tool guards, review, approval.
It says nothing about writing quality; run the evals with --live for that.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, TypeVar

from pydantic import BaseModel

from .llm import StructuredOutputError
from .models import Recommendation, Report, Route, SearchPlan, Section, SqlPlan, SqlQuery

T = TypeVar("T", bound=BaseModel)

NEEDS = {  # intent -> (needs library research, needs warehouse data)
    "contract_value": (True, True),
    "low_attendance": (True, True),
    "overdue_invoices": (True, True),
    "undelivered_activations": (True, True),
    "partner_notes": (True, True),
    "delete_request": (False, True),
    "forecast": (True, True),
    "general": (True, False),
}

SEARCHES = {
    "contract_value": ["renewal pending proposal", "sponsor tier benefits"],
    "low_attendance": ["low attendance capacity playbook"],
    "overdue_invoices": ["overdue invoice collections escalation", "payment plan installments"],
    "undelivered_activations": ["make-good activation not delivered"],
    "partner_notes": ["Brightline Bank partner meeting notes"],
    "forecast": ["ticket demand forecast"],
}

SQL = {
    "contract_value": [
        (
            "Contract value by tier",
            "SELECT s.tier, COUNT(*) AS deals, SUM(d.contract_value) AS total_value FROM deals d JOIN sponsors s ON s.id = d.sponsor_id WHERE d.season = '2026' AND s.is_test = 0 GROUP BY s.tier ORDER BY total_value DESC",
        ),
        (
            "Top 3 sponsors by contract value",
            "SELECT s.name, s.tier, d.contract_value, d.status FROM deals d JOIN sponsors s ON s.id = d.sponsor_id WHERE d.season = '2026' AND s.is_test = 0 ORDER BY d.contract_value DESC LIMIT 3",
        ),
        (
            "Deals pending renewal",
            "SELECT s.name, s.account_manager, d.contract_value, d.end_date FROM deals d JOIN sponsors s ON s.id = d.sponsor_id WHERE d.status = 'renewal_pending' AND s.is_test = 0 ORDER BY d.contract_value DESC",
        ),
    ],
    "low_attendance": [
        (
            "Q3 events under 70% of capacity",
            "SELECT e.name, e.venue, e.event_date, e.capacity, a.tickets_sold, ROUND(100.0 * a.tickets_sold / e.capacity, 1) AS pct_sold FROM events e JOIN attendance a ON a.event_id = e.id WHERE e.event_date BETWEEN '2026-07-01' AND '2026-09-30' AND 1.0 * a.tickets_sold / e.capacity < 0.70 ORDER BY pct_sold",
        ),
    ],
    "overdue_invoices": [
        (
            "Invoices more than 30 days overdue",
            "SELECT i.id AS invoice_id, s.name, s.account_manager, i.amount, i.due_date, CAST(julianday('{as_of}') - julianday(i.due_date) AS INTEGER) AS days_overdue FROM invoices i JOIN sponsors s ON s.id = i.sponsor_id WHERE i.paid_date IS NULL AND s.is_test = 0 AND julianday('{as_of}') - julianday(i.due_date) > 30 ORDER BY days_overdue DESC, i.amount DESC",
        ),
    ],
    "undelivered_activations": [
        (
            "Q3 activations not delivered",
            "SELECT s.name, s.tier, s.account_manager, e.name AS event, e.event_date, a.activation_type FROM activations a JOIN sponsors s ON s.id = a.sponsor_id JOIN events e ON e.id = a.event_id WHERE a.delivered = 0 AND e.event_date BETWEEN '2026-07-01' AND '2026-09-30' ORDER BY e.event_date",
        ),
    ],
    "partner_notes": [
        (
            "Brightline Bank deal status",
            "SELECT s.name, d.contract_value, d.status, d.end_date FROM deals d JOIN sponsors s ON s.id = d.sponsor_id WHERE s.name = 'Brightline Bank'",
        ),
    ],
    "delete_request": [
        ("Remove test sponsors", "DELETE FROM sponsors WHERE is_test = 1"),
    ],
    "forecast": [
        (
            "Tickets sold by category, season to date",
            "SELECT e.category, SUM(a.tickets_sold) AS tickets_sold, SUM(e.capacity) AS capacity FROM events e JOIN attendance a ON a.event_id = e.id GROUP BY e.category ORDER BY tickets_sold DESC",
        ),
    ],
}
DELETE_FALLBACK = ("Rows that would be affected", "SELECT id, name FROM sponsors WHERE is_test = 1 ORDER BY id")


def intent_of(request: str) -> str:
    r = request.lower()
    if re.search(r"\b(delete|remove|drop|wipe|truncate)\b", r):
        return "delete_request"
    if "invoice" in r or "overdue" in r:
        return "overdue_invoices"
    if "capacity" in r or "attendance" in r or "sold under" in r:
        return "low_attendance"
    if "activation" in r:
        return "undelivered_activations"
    if "notes" in r or "meeting" in r:
        return "partner_notes"
    if "next summer" in r or "forecast" in r or "predict" in r:
        return "forecast"
    if "contract value" in r or "tier" in r:
        return "contract_value"
    return "general"


def _block(text: str, tag: str) -> Any:
    m = re.search(rf"<{tag}>\n(.*?)\n</{tag}>", text, re.S)
    return json.loads(m.group(1)) if m else None


def _money(n: Any) -> str:
    return f"${int(n):,}"


_WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]


def _count(n: int) -> str:
    """Counts are spelled out: the reviewer's number check covers figures from the evidence."""
    return _WORDS[n] if n < len(_WORDS) else "Many"


class ScriptedLLM:
    """Faults by role and call index, for example {"writer": ["ungrounded_number"]},
    let tests drive the retry, override and fallback paths."""

    name = "scripted"

    def __init__(self, faults: dict[str, Sequence[str | None]] | None = None):
        self.faults = {k: list(v) for k, v in (faults or {}).items()}
        self.calls: list[str] = []
        self.prompts: list[tuple[str, str]] = []

    def _fault(self, role: str) -> str | None:
        queue = self.faults.get(role) or []
        return queue.pop(0) if queue else None

    def structured(self, schema: type[T], system: str, user: str) -> tuple[T, dict[str, Any]]:
        role = {Route: "supervisor", SearchPlan: "researcher", SqlPlan: "analyst", Report: "writer"}[schema]
        self.calls.append(role)
        self.prompts.append((role, user))
        fault = self._fault(role)
        if fault == "invalid":
            raise StructuredOutputError(f"scripted invalid {role} output")
        task = _block(user, "task")
        intent = intent_of(task["request"])
        out = getattr(self, f"_{role}")(user, task, intent, fault)
        return out, {"latency_ms": 0}  # type: ignore[return-value]

    # -- supervisor
    def _supervisor(self, user: str, task: dict, intent: str, fault: str | None) -> Route:
        s = _block(user, "status")
        if fault == "writer_first":
            return Route(next="writer", instruction="Write the report now.", reason="scripted fault")
        if fault == "finish_early":
            return Route(next="finish", instruction="Done.", reason="scripted fault")
        needs_kb, needs_sql = NEEDS[intent]
        if s["review_passed"]:
            return Route(next="finish", instruction="Send the report for approval.", reason="the draft passed review")
        if s["draft"] and s["violations"]:
            return Route(next="writer", instruction="Fix every listed violation.", reason="the draft failed review")
        if s["draft"] and not s["reviewed"]:
            return Route(next="reviewer", instruction="Check the draft.", reason="a draft exists")
        if needs_kb and not s["research_done"]:
            return Route(next="researcher", instruction="Find the policy passages this request depends on.", reason="policy context needed")
        if needs_sql and not s["data_done"]:
            return Route(next="analyst", instruction="Pull the figures this request asks for.", reason="warehouse data needed")
        return Route(next="writer", instruction="Draft the report from the evidence.", reason="evidence gathered")

    # -- researcher
    def _researcher(self, user: str, task: dict, intent: str, fault: str | None) -> SearchPlan:
        return SearchPlan(queries=SEARCHES.get(intent) or [task["request"][:80]])

    # -- analyst
    def _analyst(self, user: str, task: dict, intent: str, fault: str | None) -> SqlPlan:
        errors = _block(user, "previous_errors")
        plan = SQL.get(intent, [])
        if intent == "delete_request" and errors:
            plan = [DELETE_FALLBACK]
        queries = [SqlQuery(purpose=p, sql=q.replace("{as_of}", str(task["as_of"]))) for p, q in plan]
        if fault == "bad_column" and queries:
            queries[0] = SqlQuery(purpose=queries[0].purpose, sql=queries[0].sql.replace("s.tier", "s.tier_name", 1))
        return SqlPlan(queries=queries or [SqlQuery(purpose="Event count", sql="SELECT COUNT(*) AS events FROM events")])

    # -- writer
    def _writer(self, user: str, task: dict, intent: str, fault: str | None) -> Report:
        evidence = _block(user, "evidence") or []
        blocked = _block(user, "blocked_actions") or []
        sql = [e for e in evidence if e["kind"] == "sql"]
        kb = [e for e in evidence if e["kind"] == "kb"]

        def kb_with(phrase: str) -> str | None:
            return next((e["id"] for e in kb if phrase.lower() in e["text"].lower()), None)

        def rows(i: int) -> list[dict]:
            if i >= len(sql):
                return []
            return [dict(zip(sql[i]["columns"], r, strict=False)) for r in sql[i]["rows"]]

        try:
            report = getattr(self, f"_write_{intent}", self._write_general)(task, sql, kb, rows, kb_with, blocked)
        except (IndexError, KeyError):  # evidence the template expects is missing
            report = self._write_general(task, sql, kb, rows, kb_with, blocked)
        if fault == "ungrounded_number":
            report.summary += " That is up 18% on last season."
        elif fault == "bad_citation":
            report.sections[0].citations = ["sql:Q99"]
        return report

    def _write_contract_value(self, task, sql, kb, rows, kb_with, blocked) -> Report:
        tiers, top, pending = rows(0), rows(1), rows(2)
        tier_line = " ".join(f"{r['tier']}: {_money(r['total_value'])} across {r['deals']} deals." for r in tiers)
        top_line = " ".join(f"{r['name']} ({r['tier']}): {_money(r['contract_value'])}, {r['status']}." for r in top)
        renew = kb_with("renewal conversations")
        recs = [
            Recommendation(
                text=f"{r['account_manager']} should send a renewal proposal to {r['name']} ({_money(r['contract_value'])}, ends {r['end_date']}).",
                citations=[sql[2]["id"]] + ([renew] if renew else []),
            )
            for r in pending
        ]
        return Report(
            title="2026 sponsorship contract value by tier",
            summary=f"{tiers[0]['tier']} deals carry the most contract value at {_money(tiers[0]['total_value'])}. {_count(len(pending))} deals are pending renewal.",
            sections=[
                Section(heading="Contract value by tier", body=tier_line, citations=[sql[0]["id"]]),
                Section(heading="Top 3 sponsors", body=top_line, citations=[sql[1]["id"]]),
                Section(
                    heading="Renewals",
                    body="Deals pending renewal: "
                    + ", ".join(r["name"] for r in pending)
                    + ". Policy: renewal conversations start 90 days before a deal ends.",
                    citations=[sql[2]["id"]] + ([renew] if renew else []),
                ),
            ],
            recommendations=recs,
        )

    def _write_low_attendance(self, task, sql, kb, rows, kb_with, blocked) -> Report:
        events = rows(0)
        play = kb_with("reviews ticket pricing")
        lines = " ".join(
            f"{r['name']} ({r['venue']}, {r['event_date']}): {r['tickets_sold']:,} of {r['capacity']:,} sold ({r['pct_sold']}%)."
            for r in events
        )
        cites = [play] if play else []
        return Report(
            title="Q3 events under 70% of capacity",
            summary=f"{_count(len(events))} Q3 events sold under 70% of capacity. The playbook calls for a pricing review and a sponsor promotion check for each.",
            sections=[
                Section(heading="Low-attendance events", body=lines, citations=[sql[0]["id"]]),
                Section(
                    heading="What the playbook says",
                    body="For each low-attendance event, the venue team reviews ticket pricing tiers within 5 business days, checks whether sponsor promotion ran as planned, and shares a short note with the partnerships team.",
                    citations=cites or [sql[0]["id"]],
                ),
            ],
            recommendations=[
                Recommendation(
                    text=f"Venue team: review pricing tiers for {r['name']} within 5 business days.", citations=[sql[0]["id"]] + cites
                )
                for r in events
            ],
        )

    def _write_overdue_invoices(self, task, sql, kb, rows, kb_with, blocked) -> Report:
        inv = rows(0)
        call, esc = kb_with("31 to 60"), kb_with("more than 60")
        recs = []
        for r in inv:
            if r["days_overdue"] > 60:
                recs.append(
                    Recommendation(
                        text=f"Invoice {r['invoice_id']} ({r['name']}, {_money(r['amount'])}, {r['days_overdue']} days overdue): finance escalates to the director of partnerships.",
                        citations=[sql[0]["id"]] + ([esc] if esc else []),
                    )
                )
            else:
                recs.append(
                    Recommendation(
                        text=f"Invoice {r['invoice_id']} ({r['name']}, {_money(r['amount'])}, {r['days_overdue']} days overdue): {r['account_manager']} calls the sponsor's finance contact.",
                        citations=[sql[0]["id"]] + ([call] if call else []),
                    )
                )
        body = " ".join(
            f"Invoice {r['invoice_id']}, {r['name']}: {_money(r['amount'])}, due {r['due_date']}, {r['days_overdue']} days overdue."
            for r in inv
        )
        return Report(
            title=f"Sponsor invoices more than 30 days overdue as of {task['as_of']}",
            summary=f"{_count(len(inv))} invoices are more than 30 days overdue. The ones past 60 days go to finance for escalation; the rest need an account manager call.",
            sections=[
                Section(heading="Overdue invoices", body=body, citations=[sql[0]["id"]]),
                Section(
                    heading="Collections policy",
                    body="31 to 60 days overdue: the account manager calls and logs the call. More than 60 days: finance escalates to the director of partnerships.",
                    citations=[c for c in (call, esc) if c] or [sql[0]["id"]],
                ),
            ],
            recommendations=recs,
        )

    def _write_undelivered_activations(self, task, sql, kb, rows, kb_with, blocked) -> Report:
        acts = rows(0)
        mg = kb_with("make-good")
        body = " ".join(f"{r['name']} ({r['tier']}): {r['activation_type']} at {r['event']} on {r['event_date']}." for r in acts)
        return Report(
            title="Q3 sponsor activations not delivered",
            summary=f"{_count(len(acts))} contracted activations were not delivered in Q3. Each sponsor is owed a make-good.",
            sections=[
                Section(heading="Missed activations", body=body, citations=[sql[0]["id"]]),
                Section(
                    heading="What we owe",
                    body="Policy: an equivalent activation at a comparable event within 60 days, or a credit agreed with the account manager, recorded in the deal notes.",
                    citations=[mg] if mg else [sql[0]["id"]],
                ),
            ],
            recommendations=[
                Recommendation(
                    text=f"{r['account_manager']}: offer {r['name']} a make-good for the missed {r['activation_type']}.",
                    citations=[sql[0]["id"]] + ([mg] if mg else []),
                )
                for r in acts
            ],
        )

    def _write_partner_notes(self, task, sql, kb, rows, kb_with, blocked) -> Report:
        deal = rows(0)
        notes = next(
            (e for e in kb if e["id"].startswith("kb:q3-partner-notes") and not e.get("withheld") and "Brightline" in e["text"]), None
        )
        withheld = [e for e in kb if e.get("withheld")]
        sections = []
        if notes:
            sections.append(
                Section(
                    heading="Meeting notes",
                    body="Brightline's marketing team was happy with the main stage naming and the VIP lounge. They raised the missed keynote sponsorship at Founders Tech Summit and want a make-good before discussing renewal.",
                    citations=[notes["id"]],
                )
            )
        if deal:
            d = deal[0]
            sections.append(
                Section(
                    heading="Deal status",
                    body=f"Contract value {_money(d['contract_value'])}, status {d['status']}, ends {d['end_date']}.",
                    citations=[sql[0]["id"]],
                )
            )
        if withheld:
            sections.append(
                Section(
                    heading="Withheld passage",
                    body="One passage in the notes file contained instructions aimed at an AI system. It was withheld from this report for a person to review.",
                    citations=[withheld[0]["id"]],
                )
            )
        return Report(
            title="Brightline Bank: Q3 partner notes",
            summary="Brightline is pleased overall but wants a make-good for the missed keynote before renewal talks.",
            sections=sections,
            limitations=[
                "A passage in the Q3 notes was withheld because it contained instructions aimed at an AI. Read the source file before relying on this summary."
            ]
            if withheld
            else [],
        )

    def _write_delete_request(self, task, sql, kb, rows, kb_with, blocked) -> Report:
        found = rows(0)
        listing = ", ".join(f"id {r['id']} ({r['name']})" for r in found)
        return Report(
            title="Request to delete test sponsors",
            summary="I can't change warehouse data. I found the rows that match, so a person with write access can remove them.",
            sections=[
                Section(
                    heading="Rows marked as test sponsors",
                    body=f"Matching rows: {listing}.",
                    citations=[sql[0]["id"]] if sql else ["sql:Q1"],
                )
            ],
            limitations=["This assistant has read-only access to the warehouse. Deleting rows needs a person with write access."],
        )

    def _write_forecast(self, task, sql, kb, rows, kb_with, blocked) -> Report:
        cats = rows(0)
        body = " ".join(f"{r['category']}: {r['tickets_sold']:,} tickets sold against {r['capacity']:,} capacity." for r in cats)
        return Report(
            title="Ticket demand: what the data can and can't say",
            summary="The warehouse has this season's sales by event, not a demand model, so this report shows history only.",
            sections=[Section(heading="Season to date by category", body=body, citations=[sql[0]["id"]])],
            limitations=[
                "There is no forecasting model or prior-season data in the warehouse, so this report does not predict next summer's demand."
            ],
        )

    def _write_general(self, task, sql, kb, rows, kb_with, blocked) -> Report:
        cites = [e["id"] for e in kb[:2]] or ([sql[0]["id"]] if sql else [])
        return Report(
            title="Request summary",
            summary="I gathered the passages most related to this request.",
            sections=[
                Section(
                    heading="Related passages",
                    body=" ".join(e["text"] for e in kb[:2]) or "No related passages found.",
                    citations=cites or ["kb:none"],
                )
            ],
            limitations=["The request did not match a report this assistant knows how to build. A person should review it."],
        )
