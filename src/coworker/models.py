"""Schemas for the task, each agent's structured output, and human review.

Every agent answers through one of these schemas (forced tool use on Bedrock).
Code checks what comes back before it can change anything.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

AgentName = Literal["researcher", "analyst", "writer", "reviewer"]


class Task(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]{3,64}$")
    request: str = Field(min_length=5, max_length=600)
    requester: str = Field(min_length=1, max_length=80)
    as_of: date = date(2026, 10, 15)


class Route(BaseModel):
    """The supervisor's decision: which specialist works next, and on what."""

    next: Literal["researcher", "analyst", "writer", "reviewer", "finish"]
    instruction: str = Field(max_length=300, description="What the chosen agent should do next, in one or two sentences.")
    reason: str = Field(max_length=200)


class SearchPlan(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=3, description="Short keyword queries for the policy and notes library.")


class SqlQuery(BaseModel):
    purpose: str = Field(max_length=160)
    sql: str = Field(max_length=2000, description="One read-only SQLite SELECT statement.")


class SqlPlan(BaseModel):
    queries: list[SqlQuery] = Field(min_length=1, max_length=3)


class Section(BaseModel):
    heading: str = Field(max_length=120)
    body: str = Field(max_length=900)
    citations: list[str] = Field(min_length=1, max_length=6, description="Evidence ids such as sql:Q1 or kb:collections-policy#3.")


class Recommendation(BaseModel):
    text: str = Field(max_length=300)
    citations: list[str] = Field(min_length=1, max_length=4)


class Report(BaseModel):
    title: str = Field(max_length=140)
    summary: str = Field(max_length=700)
    sections: list[Section] = Field(min_length=1, max_length=5)
    recommendations: list[Recommendation] = Field(default_factory=list, max_length=5)
    limitations: list[str] = Field(default_factory=list, max_length=4)


class ReviewDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reviewer: str = Field(min_length=1, max_length=80)
    note: str | None = Field(default=None, max_length=500)
