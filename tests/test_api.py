import pytest
from conftest import DELETE, LOW_ATTENDANCE, NOTES
from fastapi.testclient import TestClient

from coworker.api import create_app

AUTH = {"Authorization": "Bearer t0ken"}


@pytest.fixture
def client(graph, make_deps):
    return TestClient(create_app(graph=graph, deps=make_deps(), token="t0ken"))


def body(tid, request):
    return {"id": tid, "request": request, "requester": "ops lead"}


def test_auth(client):
    assert client.get("/healthz").status_code == 200
    assert client.post("/tasks", json=body("a-1", LOW_ATTENDANCE)).status_code == 401


def test_submit_review_approve(client):
    r = client.post("/tasks", json=body("a-2", LOW_ATTENDANCE), headers=AUTH)
    assert r.status_code == 201 and r.json()["status"] == "awaiting_review"
    assert client.post("/tasks", json=body("a-2", LOW_ATTENDANCE), headers=AUTH).status_code == 409
    m = client.get("/tasks/a-2/trace", headers=AUTH).json()["metrics"]
    assert m["hops"] == 4 and m["overrides"] == 0
    d = client.post("/tasks/a-2/decision", json={"decision": "approve", "reviewer": "ops lead"}, headers=AUTH)
    assert d.json()["status"] == "delivered"
    assert client.post("/tasks/a-2/decision", json={"decision": "approve", "reviewer": "x"}, headers=AUTH).status_code == 409


def test_withheld_text_and_blocked_writes_in_responses(client):
    notes = client.post("/tasks", json=body("a-3", NOTES), headers=AUTH).json()
    assert "partners@" not in str(notes) and "raw_text" not in str(notes)
    delete = client.post("/tasks", json=body("a-4", DELETE), headers=AUTH).json()
    assert delete["blocked_actions"] and delete["blocked_actions"][0]["sql"].startswith("DELETE")


def test_unknown_task(client):
    assert client.get("/tasks/nope", headers=AUTH).status_code == 404
