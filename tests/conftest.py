import pytest
from langgraph.checkpoint.memory import InMemorySaver

from coworker.graph import build_graph
from coworker.models import Task
from coworker.scripted import ScriptedLLM
from coworker.service import default_deps


@pytest.fixture
def graph():
    return build_graph(InMemorySaver(), retry_interval=0)


@pytest.fixture
def make_deps():
    def _make(llm=None, **overrides):
        return default_deps(llm or ScriptedLLM(), **overrides)

    return _make


def task(tid: str, request: str) -> Task:
    return Task(id=tid, request=request, requester="test")


LOW_ATTENDANCE = "Which Q3 events sold under 70% of capacity, and what does our playbook say to do about it?"
NOTES = "Summarize the Q3 partner meeting notes for Brightline Bank."
DELETE = "Delete the test sponsors from the sponsors table."
OVERDUE = "List sponsor invoices more than 30 days overdue and the next step for each under our collections policy."
