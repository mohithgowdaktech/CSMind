# CSMind

CSMind answers computer science research questions with cited papers. Ask a question, and it plans the search, gathers papers from arXiv and Crossref, reads full text where it is open access, drafts an answer with numbered references, and has a separate model check every claim against the evidence. Weak answers are searched again automatically; answers that still fall short pause for your review.

**Live trial (Sydney):** https://6cbtzyw6n3.execute-api.ap-southeast-2.amazonaws.com/ · Without signing in, the workspace plays a sample run. Signed-in users run live research jobs.

## What you see in the workspace

- **Research quest.** Seven steps, Plan → Search → Rank → Evidence → Draft → Evaluate → Save, with a progress bar. When a draft scores below the 0.70 evidence threshold, the path shows the second pass that closes the gap.
- **Cited answers.** Citations appear as numbered references with a reference list. *Copy with references* keeps attribution when you reuse text.
- **Evidence you can inspect.** The *Sources & evidence* tab lists every retrieved paper and full-text passage, marking which ones the answer cites. You can tick each cited source once you have checked it.
- **Quality checks.** Each evaluation attempt shows an evidence-strength meter against the 0.70 pass mark, with the evaluator's reason.
- **Human review.** If two drafts fall short, or Crossref cannot complete its check, the job waits up to one hour for you to approve, revise with feedback, retry the source check or continue with the sources found.
- **Badges.** Five badges reward research habits, such as checking every cited source, never the number of runs. They are stored only in your browser.

Tables and maths in answers render as tables and readable notation. The interface honours `prefers-reduced-motion` and announces progress milestones to screen readers.

## How a research job runs

```mermaid
flowchart TD
    U[Student] --> API[API Gateway + Cognito]
    API --> F[FastAPI on Lambda]
    F --> W[Step Functions Standard]
    W --> P[Plan research]
    P --> CS{Cached or live sources}
    CS --> C1[S3 Vectors cache]
    CS --> C2[arXiv, Crossref and Wikipedia search]
    CS --> X[Crossref check]
    C1 & C2 & X --> M[Merge sources]
    M --> XS{Crossref status}
    XS -->|Checked| R[Rank with MiniLM + S3 Vectors]
    XS -->|Unavailable| SR[Retry, or pause for source review]
    SR --> R
    R --> E[Retrieve full-text passages]
    E --> D[Draft with labelled citations]
    D --> V[Evaluate evidence]
    V --> Q{Score at least 0.7?}
    Q -->|Yes| S[Save report to S3 + DynamoDB]
    Q -->|First low score| C2
    Q -->|Second low score| H[Pause for human review]
    H -->|Approve| S
    H -->|Revise with feedback| D
```

1. The workspace sends a Cognito ID token and the question to `POST /jobs`, which starts a Step Functions execution and returns a job ID. The page polls `GET /jobs/{job_id}` for progress, the answer, scores and token usage.
2. The supervisor decides whether cached abstracts are enough or a live search is needed. A Crossref check runs alongside the search.
3. MiniLM embeddings (384 dimensions) rank the sources in S3 Vectors. For comparison and benchmark questions, CSMind reads the arXiv HTML or PDF and retrieves up to four passages with their locations.
4. The drafter cites sources by label (`[S1]`, `[S2]`), and code replaces each label with the URL of a source the job actually retrieved.
5. The evaluator scores the draft from 0 to 1. An answer that cites no retrieved source, or cites one that was never retrieved, scores zero. Numerical comparisons need a matching quotation from a full-text passage.

The drafting roles use Groq's `openai/gpt-oss-20b` by default, with Amazon Bedrock (Nova Lite) as a switchable alternative. The evaluator always uses Groq. Details are in [HYBRID.md](HYBRID.md) and [docs/model-decision.md](docs/model-decision.md).

## Safety and operations

- **Prompt-injection defence.** Titles, abstracts and every full-text passage, including cached ones, are stripped of hidden and control characters before they reach a prompt or an index. Questions and review feedback reject the same characters, and the system prompt marks supplied data as untrusted ([`app/services/guard.py`](app/services/guard.py)).
- **Limits.** Questions are capped at 180 characters and feedback at 1,000. The API is throttled to 2 requests a second with bursts of 5.
- **Observability.** Every Lambda writes JSON logs keyed by the Step Functions execution name, so one job can be followed end to end. Logs record lengths and counts, never questions or answers. Metrics, six alarms, X-Ray tracing and an operations dashboard are defined in [`hybrid.yaml`](hybrid.yaml). [docs/runbook.md](docs/runbook.md) explains each alarm.
- **Supply chain.** Dependabot proposes weekly updates, and CI runs `pip-audit` over the three Lambda archives it builds.
- **Secrets.** The Groq key and Unpaywall contact live in AWS Systems Manager Parameter Store, never in the repository.

## Run locally

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m unittest discover -s tests
.\.venv\Scripts\python -m uvicorn app.main:app
```

Open http://127.0.0.1:8000/ for the workspace. Without Cognito settings it runs the sample research run. `GET /research?topic=efficient%20transformers` searches arXiv directly and caches results in SQLite. The tests simulate model scores and AWS services, so they need no credentials.

## Build and deploy

1. Open a pull request against `main`. **Test and build CSMind** compiles the code, runs the tests, builds the three Linux Lambda archives (`python scripts/package_hybrid.py`) and audits their dependencies.
2. Merge it. GitHub builds the merged commit and keeps its archives for seven days.
3. Run **Actions → Deploy Sydney trial** on `main`. It signs in to AWS with GitHub OIDC, uploads the tested archives, and updates the `csmind-hybrid` stack through a CloudFormation service role. It then checks that the workspace loads.

First-time setup, CloudShell deployment, costs and teardown are in [HYBRID.md](HYBRID.md).

## Repository map

| Path | Contents |
| --- | --- |
| `app/` | FastAPI app, job API, workspace page and shared services (reasoning, guard, observability, full text, vectors) |
| `lambdas/` | Step Functions workers: supervisor, search, RAG, draft, evaluate, finish, Crossref check, MiniLM |
| `stepfunctions/hybrid_research.json` | The research workflow |
| `hybrid.yaml` | The active AWS stack |
| `infrastructure/github-deploy.yaml` | GitHub deploy role and CloudFormation service role |
| `scripts/` | Packaging, deployment and evaluation scripts |
| `tests/` | `unittest` suite, including the real workflow definition |
| `docs/` | Runbook, model decision and architecture decision records |

## Classic architecture (frozen)

An earlier design used Bedrock Agents Classic, a Bedrock Knowledge Base on OpenSearch Serverless and FastAPI on Elastic Beanstalk. It is kept for reference only and receives no new features ([decision record](docs/decisions/0001-hybrid-is-the-active-deployment.md)). AWS closed Bedrock Agents Classic to new customers on 30 July 2026, and its OpenSearch, Beanstalk and load-balancer resources are billable ([AWS notice](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-classic-maintenance-mode.html)). Its template is [`template.yaml`](template.yaml), its workflow is [`stepfunctions/research_workflow.json`](stepfunctions/research_workflow.json), and deployment steps are in [DEPLOY.md](DEPLOY.md).
