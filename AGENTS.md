# CSMind repository guide

CSMind answers computer science research questions with cited papers. It combines a FastAPI service, AWS Step Functions and code-defined research workers. This guide records how the repository is organised and the rules that apply when changing it.

## Scope

- This repository (`D:\artiMIND\CSMind`) is the only workspace for CSMind work.
- Never modify `D:\AI-Workspace\opencode` or any other repository from a CSMind session.
- `.agents/` is a gitignored local skill mirror (`.gitignore` line 7); `skills-lock.json` is tracked and records the skill sources and hashes. `.build/` and `.venv/` are generated local state. Treat `.agents/`, `.build/` and `.venv/` as read-only and do not edit or commit them.
- Shared team rules live in `D:\AI-Workspace\opencode\AGENTS.md`; this file adds only CSMind-specific guidance.

## Architecture

### Hybrid (active)

`hybrid.yaml` defines the shipping stack in `ap-southeast-2`. A request follows this path:

1. API Gateway HTTP API with a Cognito authoriser (`Pool`, `PoolClient`, `Api` in `hybrid.yaml`) receives `POST /jobs` and `GET /jobs/{job_id}`.
2. FastAPI runs on Lambda through `lambdas/http_api.py` (`Mangum(app)`) and `app/main.py`; `app/jobs.py` validates the Cognito ID token, starts an execution, and serves job status and human-review callbacks.
3. Step Functions Standard (`Workflow` in `hybrid.yaml`, definition in `stepfunctions/hybrid_research.json`) runs `PlanResearch`, `ChooseSource` (parallel cache/live search and a Crossref check), `MergeSources`, `ScholarStatus`, `RankPassages`, `RetrieveFullTextEvidence`, `DraftReport`, `EvaluateEvidence`, `QualityDecision`, the review waits and `SaveReport`. `ScholarStatus` gates on `checked`, backoff/retry, a workspace source-review wait, or a terminal failure for unattended jobs.
4. Workers are `lambdas/showcase.py` (supervisor, web search, RAG, draft, evaluate, finish), `lambdas/scholar.py` (Crossref check), `app/services/fulltext.py` (Evidence) and `lambdas/minilm.py` (384-dimension MiniLM embeddings invoked through `app/services/vector_store.py`).
5. All model text goes through `app.services.reasoning.reason`, which selects Groq `openai/gpt-oss-20b` or Bedrock Converse from `LLM_BACKEND` (`app/services/reasoning.py`). The evaluator Lambda is pinned to Groq (`hybrid.yaml` Evaluator, `HYBRID.md`).
6. State is stored in DynamoDB (`Sessions`, `Papers`, `Reports`), S3 (`ReportsBucket`, with 30-day report and passage lifecycles) and S3 Vectors indexes; `app/services/aws.py` holds client and save helpers. The SES digest is created disabled (`DigestState: DISABLED`).

Requests carry a Cognito ID token and a research question; `POST /jobs` returns a job ID and status URL, and the workspace polls `GET /jobs/{job_id}` for the answer, scores and token usage (`app/jobs.py`, `HYBRID.md`). For signed-in workspace jobs, two low scores can pause the execution for report review; when Crossref cannot complete, the same jobs can pause for source review (`retry_source` or `continue_sources`). `POST /jobs/{job_id}/review` approves, revises or continues, and both waits expire one hour after the state begins (`app/jobs.py`, `HYBRID.md`).

### Classic (frozen)

Classic is defined by `template.yaml`, `scripts/package.py`, `lambdas/actions.py`, `infrastructure/knowledge.yaml`, `infrastructure/web.yaml`, `infrastructure/gateway.yaml`, `infrastructure/tables.json` and `stepfunctions/research_workflow.json`. `lambdas/workflow.py` holds the Classic handlers plus `notify`, which Hybrid's `finish` imports; `app/services/aws.py` is shared by both tracks. `README.md` and `DEPLOY.md` document it.

Classic is frozen legacy: do not add features or deployment investment, and do not extend it without an explicit owner decision. Hybrid is the only shipping path; archiving is proposed in `next_steps.md` line 70 but has not been executed.

## Commands

| Task | Command |
| --- | --- |
| Install | `py -m venv .venv` then `.\.venv\Scripts\python -m pip install -r requirements.txt` |
| Test | `.\.venv\Scripts\python -m unittest discover -s tests` |
| Compile | `python -m compileall -q app lambdas scripts` |
| Build | `python scripts/package_hybrid.py` writes `.build/hybrid-api.zip`, `.build/hybrid-workers.zip` and `.build/hybrid-minilm.zip` |
| Run | `python -m uvicorn app.main:app` (the `Procfile` uses the same entry point) |
| Deploy | Run GitHub Actions "Test and build CSMind" on `main`, then "Deploy Sydney trial"; or `sam deploy --template-file hybrid.yaml --stack-name csmind-hybrid --region ap-southeast-2 --resolve-s3 --capabilities CAPABILITY_IAM` |

CI installs `requirements.txt` with Python 3.12, runs `compileall`, unit tests and `scripts/package_hybrid.py`, audits the three archives with `pip-audit`, and retains the three archives for seven days (`.github/workflows/build.yml`). Deployment is `workflow_dispatch` only, requires a successful `main` build for the same commit, and assumes `csmind-github-trial-deploy` through GitHub OIDC (`.github/workflows/deploy.yml`).

## Conventions

- `app/` is the FastAPI application and service layer; `lambdas/` holds Step Functions handlers.
- Prompts live inline beside their handler, generation uses temperature 0, and all text comes from `app.services.reasoning.reason`.
- AWS clients and JWT libraries are imported lazily in `app/jobs.py`; `lambdas/showcase.py` imports `client` at module level and defers `hashlib` and `datetime` inside `finish`.
- Tests use `unittest` and `unittest.mock` only; `tests/test_hybrid.py` loads the real `stepfunctions/hybrid_research.json`.
- API settings include `SFN_WORKFLOW_ARN`, `COGNITO_USER_POOL_ID`, `COGNITO_CLIENT_ID`, `S3_REPORTS_BUCKET` and `DYNAMO_REPORTS_TABLE` (`hybrid.yaml`).
- Worker settings include the shared `LLM_BACKEND`, `GROQ_MODEL`, `GROQ_KEY_PARAMETER` and `BEDROCK_MODEL_ARN`, plus `DYNAMO_SESSIONS_TABLE`, `DYNAMO_PAPERS_TABLE` or `DYNAMO_REPORTS_TABLE` as needed (`hybrid.yaml`). `app/services/reasoning.py` also accepts an optional `GROQ_API_KEY` environment override before reading SSM.
- Documentation uses Australian English and cites external sources for non-obvious claims.
- Logging and metrics go through `app.services.observability`: `log(state, run_id, **fields)` writes one JSON line and `metric(...)` writes CloudWatch embedded metric format in namespace `CSMind/Hybrid`. Pass the Step Functions execution name as `run_id` so one job can be followed across Lambdas, and log lengths and counts only: never the question, passages, feedback or model output.
- Third-party text goes through `app.services.guard` before it reaches a prompt or an index: `sanitize`/`clean` for titles, abstracts and snippets (`app/sources.py`), `fulltext.untrusted` for every loaded passage, including ones cached in S3, and `guard.unsupported` in `showcase.evaluate` zeroes a report that cites a URL no retrieved source supports. User input (`ResearchRequest.topic`, `HumanReview.feedback`) rejects the same hidden characters. Tests live in `tests/test_injection.py`.

## Constraints and known risks

- `requirements.txt` leaves `fastapi`, `uvicorn` and `boto3` unpinned; only `beautifulsoup4` and `PyJWT` have version ranges.
- `requirements.txt` covers only the app and local run; Lambda-only dependencies are added by the packagers: `mangum` for the API archive, `pypdf` for the workers archive, and `onnxruntime`, `numpy`, `tokenizers`, `packaging` and `flatbuffers` for the MiniLM archive (`scripts/package_hybrid.py`, `scripts/package_minilm.py`). A fresh local install from `requirements.txt` alone cannot import `lambdas/http_api.py`, and packaging downloads Linux x86-64 Python 3.12 wheels rather than using local packages.
- Local `.venv` is Python 3.13.3, while Lambda and CI use Python 3.12 (`hybrid.yaml` Globals, `.github/workflows/build.yml`); test on the runtime version before relying on local results.
- There is no lint, type-check or coverage gate; CI runs `compileall`, unit tests, `scripts/package_hybrid.py` and `pip-audit` over the three built archives. Dependabot (`.github/dependabot.yml`) covers `requirements.txt` and GitHub Actions only, because Lambda-only pins live inside the packaging scripts.
- The repository has no `LICENSE`, `CONTRIBUTING` or pre-commit configuration.
- Hybrid archives are built for Linux x86-64 with Python 3.12 wheels, so local Python 3.13 is not a packaging target (`scripts/package_hybrid.py`).
- Hybrid and Classic coexist in one repository, so confirm which template and handlers a change belongs to.
- Secrets come only from SSM or Lambda environment variables; never commit values. The Groq key is SSM SecureString `/csmind/groq/api-key`, and the Unpaywall contact is `/csmind/unpaywall/contact-email` (`HYBRID.md`).
- Classic deployment uses Bedrock Agents Classic, which AWS closed to new customers on 30 July 2026; check account eligibility before creating resources (`DEPLOY.md`, [AWS notice](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-classic-maintenance-mode.html)).
- Classic needs OpenSearch Serverless, Elastic Beanstalk and a load balancer, so any Classic deployment is billable (`DEPLOY.md`).

## Definition of done for a change

- Unit tests pass: `.\.venv\Scripts\python -m unittest discover -s tests`.
- Workflow changes keep `stepfunctions/hybrid_research.json` and its tests in sync.
- The compile gate passes: `python -m compileall -q app lambdas scripts`.
- Human-review changes preserve the one-hour callback expiry enforced by `app/jobs.py` and described in `HYBRID.md`.
- Report actual command results; do not claim verification that was not run.

## Further reading

- `README.md`: product overview and both architectures.
- `HYBRID.md`: Sydney deployment, demo and teardown.
- `docs/runbook.md`: what each alarm means, where to look, and Logs Insights queries by `run_id`.
- `DEPLOY.md`: Classic deployment.
- `docs/model-decision.md`: MiniLM, Groq and quota trade-offs.
- `docs/decisions/`: architecture decision records, starting with why Hybrid is the active deployment.
- `next_steps.md`: personal roadmap checklist, untracked; reference only, never commit.

## Unverified

- The state of the deployed `csmind-hybrid` stack.
- Bedrock Agents Classic eligibility for the deploying account.
- The contents of `.env.example`.
- Which virtual environment is used day to day.
- Whether the Groq and Unpaywall SSM parameters already exist.
- Whether AWS account ID 620176731280 and the role names in `DEPLOY.md` and `.github/workflows/deploy.yml` are intended for public view.
