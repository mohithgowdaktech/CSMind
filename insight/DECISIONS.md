# Implementation decisions

## 1. The model chooses metrics; code writes the SQL

The planner picks from named metrics and dimensions, and [`semantic.py`](semantic.py) compiles the query. Free text-to-SQL makes the model re-derive "revenue" on every question, and a wrong join still returns a plausible number. Governed definitions remove that class of error.

*Cost:* a question outside the catalogue needs the SQL analyst, where the model does write SQL. It runs inside the limits in decision 2.

## 2. The database enforces access, not the prompt

Each request opens a connection on which only the caller's regions and columns exist, as temporary views. SQLite's authoriser refuses any other read, any write and any function not on a list. A query that gets past the prompt still has nothing to steal.

Testing this found a real bypass. SQLite reports a CTE's name as the source of a read, so `WITH sales AS (SELECT cost FROM mart_sales) ...` could pose as the permitted `sales` view and return hidden costs. Base tables are now readable only through a view whose random name changes on every connection, and the attack is a regression test.

Document permissions are applied *before* ranking. Filtering afterwards would let hidden documents displace visible ones.

## 3. Every number is checked before it is returned

[`writer.py`](writer.py) extracts each figure and requires the cited evidence to contain it, to the precision shown. It also rejects "rose" when the cited data only fell. One failure goes back to the model with the reason. A second is replaced by a template built from the evidence.

The first live user asked for SAP's quarterly results and was given the sample retailer's figures under SAP's name: every number was right, and the owner was wrong. The planner can now mark a question as being about another company, the verifier rejects names that no document or catalogue entry contains, and the rules check the question the same way.

*Limit:* it checks figures, directions and names, not reasoning. A true number used in a misleading sentence can pass. The name check is a heuristic: without a model, a lower-case company name can be missed.

## 4. Two searches, because the first cannot know the cause

SQL and document search run in parallel for speed. In testing, the answer to "why did West electronics fall?" missed the port delay, because the search did not know that Voltaic was the product that fell. The investigator now searches again using the largest mover from the SQL result.

## 5. One immutable snapshot file for tables, text and vectors

Each load builds a new SQLite file and then swaps a pointer. SQL and documents always come from the same load, readers never see a partial one, rollback is a pointer change, and idle cost is close to zero. Exact vector search over about 100 passages takes around 2 ms, so a vector database would add cost and nothing else.

*When to change it:* above roughly 1 GB, with several concurrent writers, or when loads must appear within seconds. Then move tables to Aurora PostgreSQL or Redshift and vectors to pgvector or OpenSearch. Row and column rules would become database policies. `snapshot.py`, `access.py` and `retrieval.py` are the modules that change.

## 6. LangGraph here, Step Functions for research jobs

CSMind's research jobs run for minutes and wait for people, which suits Step Functions. These questions take seconds and need parallel branches with bounded loops, which suits an in-process graph. LangGraph's own retry policy ends the run when attempts are exhausted, so tools use a small wrapper that turns failure into evidence and leaves a partial answer.

## 7. It keeps working when the model does not

If the provider is busy, slow or returns an invalid plan twice, rules plan the question and a template writes the answer. The response says which was used, and an alarm fires when most answers are degraded. The same path gives CI a deterministic evaluation.

## 8. Bad data stops at the door

Rows that break a rule go to quarantine with a reason. A batch is abandoned if more than 2% of a file fails (with an allowance of 10 rows for small files), if a file does not match its manifest, or if the marts do not reconcile to the ledger. An older message cannot overwrite a newer correction. Documents without access roles are rejected, because the alternative is making them public by accident.

Instruction-like text in documents is quarantined. That pattern check is easy to evade, so the real protection is that the model can only fill in a typed plan, and decision 2 bounds what any plan can reach.

## 9. An audit trail that shows tampering

Each record includes the hash of the one before, so an edit or deletion breaks the chain. If the record cannot be written, the answer is not returned. Someone who can rewrite the whole table could still forge a complete chain. Closing that gap means exporting chain heads to S3 Object Lock in another account.

## Before production

| Gap | What I would do |
| --- | --- |
| Model planning is not measured (the first live run was spoiled by a since-fixed defect) | Repeat the run, write a fresh holdout from real user questions, and gate releases on it |
| Deployed but not load tested. The first page load took 5.5 s from a cold start | Measure p95 under load, and add provisioned concurrency if needed |
| Answers must finish within the 30-second gateway limit | Move long questions to a job endpoint, as CSMind research already does |
| A failed batch blocks the ones after it | Keep the ordering, which corrections rely on, and add a replay tool and an on-call runbook |
| No personal spending limit | Add per-user daily token quotas on top of gateway throttling |
| Scanned PDFs are rejected | Add Textract as an earlier ingestion step |
| Audit records include question text | Agree a retention period and who may read it |
| Sign-in is a password form | Federate Cognito with the company identity provider and require MFA |

## Written for this project, and reused

- **Written here:** ingestion and quality gates, the metric compiler, the access layer, fusion and ranking, the agent graph, both planners, the verifier, the audit chain, the evaluation harness and the interface.
- **Reused from CSMind:** the Groq and Bedrock gateway, hidden-character filtering, structured logs and metrics, and the Cognito key cache.
- **Libraries and models:** LangGraph, FastAPI, SQLite FTS5 for BM25, ONNX Runtime, all-MiniLM-L6-v2 and ms-marco-MiniLM-L6-v2.
