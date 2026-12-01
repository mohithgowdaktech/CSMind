# CSMind

CSMind answers computer science research questions with cited papers. The student deployment uses Groq for four research roles, MiniLM on Lambda for embeddings, Groq for evaluation, and Step Functions to decide when the answer needs more evidence. [Sydney deployment guide](HYBRID.md). [Model decision and trade-offs](docs/model-decision.md).

## Hybrid architecture

```mermaid
flowchart TD
    Student --> API[API Gateway + Cognito]
    API --> F[FastAPI on Lambda]
    F --> W[Step Functions Standard]
    W --> P[Supervisor Lambda]
    P --> C{Cached evidence sufficient?}
    C -->|Yes| R[RAG Lambda]
    C -->|No| S[Web Search Lambda]
    S --> I[MiniLM Lambda + S3 Vectors]
    I --> R
    R --> A[CS Actions Lambda]
    A --> E[Groq evaluator]
    E --> Q{Score at least 0.7?}
    Q -->|Yes| D[Save report and audit to S3 + DynamoDB]
    Q -->|First low score| S
    Q -->|Second low score| V[Flag for review]
    V --> D
    W --> L[CloudWatch]
```

The four reasoning roles share a provider switch. The default is Groq's `openai/gpt-oss-20b`. The Bedrock setting uses Nova Lite for those roles. The hybrid stack runs independently of the Classic deployment. [Hybrid template](hybrid.yaml) · [CloudShell guide](HYBRID.md).

## Classic architecture

```mermaid
flowchart TD
    U[CS student] --> API[API Gateway + Cognito]
    API --> F[FastAPI on Elastic Beanstalk]
    F --> W[Step Functions workflow]
    EV[EventBridge digest schedule] --> W
    W --> L1[Ingestion Lambdas]
    L1 --> AX[arXiv CS + Papers with Code + GitHub]
    AX --> S[S3 paper corpus]
    S --> KB[Bedrock Knowledge Base + OpenSearch Serverless]
    W --> B[Bedrock Supervisor Agent]
    B --> R[RAG subagent]
    R --> KB
    B --> WS[Web Search subagent]
    WS --> L2[live_search Lambda]
    L2 --> EXT[arXiv + Semantic Scholar + Wikipedia]
    B --> CS[CS Actions subagent]
    CS --> D[DynamoDB + S3 reports]
    W --> E[Evaluator Lambda]
    E --> Q{"Evaluation score ≥ 0.7?"}
    Q -->|Yes| N[Notifier Lambda]
    Q -->|First failure| RET[Retry with broader context]
    RET --> E
    Q -->|Second failure| REV[Flag for review]
    REV --> N
    N --> SES[SES email digest]
    N --> OUT[API response to user]
    W --> CW[CloudWatch logs + metrics]
```

## Run locally

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m unittest discover -s tests -v
.\.venv\Scripts\python -m uvicorn app.main:app
```

Open http://127.0.0.1:8000/docs and try `GET /research` with `efficient transformers`. This local preview searches arXiv, returns titles and abstracts, and caches sufficient results in SQLite. The tests exercise the cloud decision rules with simulated model scores and services.

## Follow one Classic cloud request

1. A student sends a Cognito ID token and a question to `POST /jobs`. FastAPI returns a job ID. Standard Step Functions lets the job continue while the knowledge base indexes new papers.
2. Ingestion collects arXiv CS abstracts, looks up linked repositories in the Papers with Code catalog, and fetches current GitHub metadata. It writes papers to S3 and waits for the Bedrock ingestion job to complete. The corpus contains abstracts and repository metadata. [Papers with Code API](https://github.com/huggingface/paperswithcode/blob/main/docs/public-api.md)
3. The supervisor has three collaborators. RAG searches the indexed corpus, Web Search retrieves additional sources, and CS Actions saves a cited draft.
4. The evaluator scores the answer against the evidence. A score of **0.7 or higher** delivers the report. On the first lower score, the evaluator supplies a search query for the missing evidence. The supervisor receives the expanded evidence and produces a new answer. A second score below 0.7 marks the report **review required**.
5. The student reads the answer, score, reason and attempt count at `GET /jobs/{job_id}`. The scheduled EventBridge path uses the same workflow and sends the labeled report through SES. The evaluation score is a model judgment of evidence quality.

[Deployment instructions](DEPLOY.md) · [Step Functions definition](stepfunctions/research_workflow.json) · [Evaluator and task handlers](lambdas/workflow.py) · [Agents and action groups](template.yaml)

**AWS account eligibility matters for this design.** The four managed agents use Bedrock Agents Classic. AWS closed Classic to new customers on July 30, 2026. Check eligibility before creating billable resources. [AWS availability notice](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-classic-maintenance-mode.html)
