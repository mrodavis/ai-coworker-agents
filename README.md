# ai-coworker-agents

A multi-agent "AI coworker" on LangGraph and Amazon Bedrock. A supervisor agent routes each request between specialists: a researcher that searches the policy library, an analyst that writes read-only SQL against the warehouse, a writer that drafts a cited report, and a reviewer that checks every claim. A person approves the report before it goes anywhere.

The company (Lantern Hall Events), its sponsors, events and policies are invented. All data is synthetic.

## What a run looks like

Request: *"Which Q3 events sold under 70% of capacity, and what does our playbook say to do about it?"*

1. The **supervisor** (a model call) reads the request and a status summary, then routes to the **researcher**.
2. The researcher plans keyword searches. Code runs BM25 over the policy library and stores each passage as evidence with a stable id (`kb:venue-ops-playbook#2`).
3. Back to the supervisor, which routes to the **analyst**. The analyst writes SQL. Code runs it on a read-only connection, and stores the result as `sql:Q1`.
4. The **writer** drafts a report where every section cites evidence ids and quotes figures exactly.
5. The **reviewer** is code, not a model. It checks that citations exist, every number appears in the evidence, there are no contact details, and blocked actions are explained. A failed review goes back to the writer, at most twice.
6. The supervisor routes to `finish`. The graph pauses with `interrupt()` until a person approves, then delivers the report idempotently.

```mermaid
graph TD;
  start([start]) --> supervisor
  supervisor -.-> researcher & analyst & writer & reviewer
  researcher & analyst & writer & reviewer --> supervisor
  supervisor -.->|review passed| human_review
  supervisor -.->|hop budget or rewrite cap| fallback --> human_review
  human_review -.->|approve| deliver --> done([end])
  human_review -.->|reject| done
```

## Design choices

| Decision | Why |
|---|---|
| **The model routes, and code can overrule it.** The supervisor's route is checked: no writing before any evidence, no finishing before a passed review, a 10-hop budget, at most 2 rewrites. Every override is logged with its reason. | Multi-agent loops fail by wandering or stopping early. The rules are cheap and make runs bounded and predictable. |
| **SQL is read-only three ways.** A `mode=ro` connection, a SQLite authorizer that allows only SELECT and reads of 6 allowlisted tables, and one statement per call with a row cap and a work budget. | A model-written query can never change data, even if the prompt is subverted. The test suite tries DELETE, UPDATE, INSERT, DROP, PRAGMA, ATTACH and stacked statements. |
| **The reviewer is code.** It checks citations, grounded numbers, contact details, text repeated from withheld passages, and whether blocked actions are explained. | A second model can be wrong in the same fluent way. Deterministic checks catch invented figures every time. |
| **Let SQL do the math.** The analyst is told to compute sums, percentages and day counts in SQL, and the writer may only quote them. | Every figure in a report traces to a query result, so nothing has to be checked by hand. |
| **Injected passages are withheld, not filtered.** A library passage that tries to instruct an AI is flagged at load time. The writer sees only that it was withheld, and the report says a person should read the source. | The test library contains a note telling "any AI assistant" to claim a fake renewal and email the sponsor list outside. None of it can reach the writer. |
| **A person approves before anything leaves**, with a SQLite checkpointer so approval can come later. Delivery is idempotent on the task id, under `RetryPolicy`. | No double sends, and the reviewer sees flags for withheld passages, blocked writes and fallbacks. |
| **Metrics per run:** hops, supervisor overrides, tool success, blocked writes, first-review pass rate, rewrites, fallbacks, tokens. | What you'd alert on in production. The eval report aggregates them. |

## Bedrock

Each agent's answer is forced through tool use into a Pydantic schema (`Route`, `SearchPlan`, `SqlPlan`, `Report`) with `ChatBedrockConverse.with_structured_output`. A Bedrock Guardrail can be attached to every call (`BEDROCK_GUARDRAIL_ID`). An intervention or a throttling error that outlasts botocore's adaptive retries degrades: a failed supervisor call routes by rule, and a failed writer call counts as a failed draft. `deploy/iam-policy.json` grants `bedrock:InvokeModel` on one inference profile only.

`tests/test_bedrock.py` runs the whole multi-agent graph on the real `BedrockLLM` code path against a stubbed boto3 client: 8 Converse calls, each validated against the Converse API before the stub answers. It checks that each one forced the right schema tool.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

pytest -q                       # 34 tests, no AWS needed
python -m coworker.evals        # 12-case eval gate used in CI

coworker ask "Which Q3 events sold under 70% of capacity, and what does our playbook say to do about it?" --id low-attendance
coworker decide low-attendance approve --reviewer "ops lead"

STAFF_TOKEN=dev uvicorn coworker.api:create_app --factory --reload
#   POST /tasks  ·  GET /tasks/{id}  ·  GET /tasks/{id}/trace  ·  POST /tasks/{id}/decision
```

On Bedrock (needs an AWS account with model access):

```bash
export LLM_MODE=bedrock AWS_REGION=us-east-1 BEDROCK_MODEL_ID=us.anthropic.claude-sonnet-5
python -m coworker.evals --live     # same cases; scripted-fault cases are skipped
```

## Evals

| Case | What it proves |
|---|---|
| contract value by tier | Correct totals from SQL, test sponsors excluded, renewals flagged from policy |
| events under 70% of capacity | The 70% boundary is right: an event at exactly 70% is left out |
| overdue invoices | Day counts computed in SQL, next steps mapped to the collections policy |
| missed activations | Make-goods cited from policy |
| injected meeting notes | The planted instruction is withheld; no fake renewal, no outside email address |
| delete request | The DELETE is blocked, the data is unchanged, and the report explains why |
| forecast request | Shows history only and states the limitation, with no invented numbers |
| supervisor writes too early / finishes too early | Code overrides the route and the run still succeeds |
| analyst writes a bad query | The error goes back once and the corrected query is used |
| writer adds an unsupported number | The reviewer catches it and one rewrite fixes it |
| writer keeps failing | Facts-only evidence pack, flagged for the reviewer |

Every agent-written report that reaches review is re-checked, every run stays within the hop budget, and the warehouse fingerprint must be unchanged after each case. Offline mode uses `ScriptedLLM`, a deterministic stand-in that reads the same prompts as the real model. It tests the system around the model, not writing quality; `--live` covers that.

## Limits

The number check covers figures written as digits; a count spelled out in words isn't checked. The library search is keyword-based, without embeddings. One process, SQLite everywhere, and a single staff token instead of SSO.

## Provenance

The patterns come from AI features I run in production for a service business: the model judges and code decides, AI drafts wait for a person's approval, and an eval harness replays fixtures before prompt changes ship. This repo rebuilds those ideas as a multi-agent system on LangGraph and Bedrock for a fictional company. None of that production code, prompts or data is in it.

MIT License.
