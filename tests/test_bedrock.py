"""Runs the whole multi-agent graph on the real BedrockLLM code path against a
stubbed boto3 client. botocore validates every request against the Converse API."""

import boto3
import pytest
from botocore.stub import Stubber
from conftest import LOW_ATTENDANCE, task

from coworker.llm import BedrockLLM
from coworker.scripted import SQL
from coworker.service import start

MODEL = "us.anthropic.claude-sonnet-5"


def reply(name, payload):
    return {
        "output": {"message": {"role": "assistant", "content": [{"toolUse": {"toolUseId": "t1", "name": name, "input": payload}}]}},
        "stopReason": "tool_use",
        "usage": {"inputTokens": 500, "outputTokens": 80, "totalTokens": 580},
        "metrics": {"latencyMs": 400},
    }


def route(nxt):
    return reply("Route", {"next": nxt, "instruction": f"go to {nxt}", "reason": "stub"})


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    c = boto3.client("bedrock-runtime", region_name="us-east-1")
    c.sent = []
    c.meta.events.register("provide-client-params.bedrock-runtime.Converse", lambda params, **_: c.sent.append(params))
    return c


def test_multi_agent_run_on_stubbed_bedrock(graph, make_deps, client):
    purpose, sql = SQL["low_attendance"][0]
    stub = Stubber(client)
    for r in [
        route("researcher"),
        reply("SearchPlan", {"queries": ["low attendance capacity playbook"]}),
        route("analyst"),
        reply("SqlPlan", {"queries": [{"purpose": purpose, "sql": sql}]}),
        route("writer"),
        reply(
            "Report",
            {
                "title": "Q3 events under 70% of capacity",
                "summary": "Three Q3 events sold under 70% of capacity.",
                "sections": [
                    {
                        "heading": "Events",
                        "body": "Regional Esports Cup sold 1,520 of 2,500 (60.8%). Jazz on the Pier sold 2,480 of 4,000 (62.0%).",
                        "citations": ["sql:Q1"],
                    },
                    {
                        "heading": "Playbook",
                        "body": "Review ticket pricing tiers within 5 business days.",
                        "citations": ["kb:venue-ops-playbook#2"],
                    },
                ],
                "recommendations": [],
                "limitations": [],
            },
        ),
        route("reviewer"),
        route("finish"),
    ]:
        stub.add_response("converse", r)
    with stub:
        r = start(graph, make_deps(BedrockLLM(MODEL, "us-east-1", client=client)), task("t-bedrock", LOW_ATTENDANCE))
    stub.assert_no_pending_responses()
    assert r["status"] == "awaiting_review" and r["state"]["origin"] == "agents"
    assert [p["toolConfig"]["toolChoice"]["tool"]["name"] for p in client.sent] == [
        "Route",
        "SearchPlan",
        "Route",
        "SqlPlan",
        "Route",
        "Report",
        "Route",
        "Route",
    ]
