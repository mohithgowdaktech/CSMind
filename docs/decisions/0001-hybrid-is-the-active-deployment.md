# 0001 Hybrid is the active deployment

- Status: Accepted
- Date: 2026-12-08
- Owner approval: 2026-12-08

## Context

Two deployment tracks coexisted. Hybrid deploys `hybrid.yaml` with FastAPI on Lambda, Step Functions and Groq or Bedrock reasoning; Classic deploys `template.yaml` with Bedrock Agents, a knowledge base and Elastic Beanstalk. CI builds only the Hybrid archives through `scripts/package_hybrid.py`, while `README.md` documents both tracks and `DEPLOY.md` describes Classic. `next_steps.md` line 70 proposes archiving the Classic files, but that work has not been done. Classic also depends on Bedrock Agents Classic eligibility, which AWS closed to new customers on 30 July 2026 (`DEPLOY.md`).

## Decision

Hybrid, the Sydney trial, is the single shipping path. Classic is frozen legacy: no new features, no deployment investment, and its files are retained in the repository. Changes target `hybrid.yaml`, its handlers and the shared modules Hybrid uses.

## Consequences

- New work is assessed against the Hybrid request flow in `stepfunctions/hybrid_research.json` and the handlers in `lambdas/showcase.py`, `lambdas/http_api.py`, `lambdas/minilm.py`, `lambdas/scholar.py` and `app/services/`.
- Classic fixes are limited to security or breakage and require owner sign-off.
- `app/services/aws.py` remains shared by both tracks even though Classic is frozen.
- Reviewers must identify which track a template or handler belongs to before approving a change.
- Archiving Classic is a separate future task and has not happened; the files remain where they are.

## Alternatives considered

- Keep both tracks active: not selected, because Hybrid is the single shipping path and CI builds only Hybrid archives.
- Archive Classic immediately: deferred as a separate repository task.
- Delete Classic: rejected because the owner chose to retain the files.

## Revisit when

Classic archiving is scheduled, a security or breakage fix requires a Classic change, or Hybrid is replaced as the shipping path.
