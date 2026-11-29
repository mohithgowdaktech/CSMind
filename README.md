# CSMind

CSMind helps CS students find public research papers and see why the system searched again or reused earlier evidence.

## Run the first milestone

From this folder on Windows:

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn app.main:app
```

Open http://127.0.0.1:8000/docs and try GET /research with `efficient transformers`. Live searches require internet access. Each result includes the title, arXiv link and abstract. The workflow broadens a sparse query once, deduplicates papers and caches sufficient results locally for seven days. Five papers is a volume threshold. Relevance and citation support need separate evaluation.

## Target architecture

```mermaid
flowchart TD
    U[CS student] --> API[API Gateway with Cognito]
    API --> F[FastAPI on Elastic Beanstalk]
    F --> W[Step Functions]
    W --> L[Search and ingestion Lambdas]
    L --> A[arXiv CS]
    L --> S[S3 paper corpus]
    S --> KB[Bedrock Knowledge Base with OpenSearch Serverless]
    W --> B[Bedrock supervisor]
    B --> R[RAG agent]
    R --> KB
    B --> WS[Live search agent]
    WS --> L
    B --> CS[CS actions agent]
    CS --> D[DynamoDB and S3 reports]
    B --> E[Evaluate cited answer]
    E --> Q{Evidence supports claims?}
    Q -->|Yes| OUT[Deliver report]
    Q -->|First failure| RET[Retrieve missing evidence and regenerate once]
    RET --> E
    Q -->|Second failure| REV[Flag for review]
    EV[EventBridge digest schedule] --> W
    OUT --> SES[SES digest]
    W --> CW[CloudWatch]
```

## Implementation boundary

The local API, classifier, arXiv fetcher, volume gate, AWS service wrappers and DynamoDB table definitions form the starter milestone. Package app and lambdas together for the handlers. The diagram describes the cloud build still ahead.

For the agent milestone, ask “How do efficient transformers reduce attention memory?” Have the supervisor inspect retrieved passages, identify a missing comparison and choose a targeted follow-up query. Record that decision, the passages retrieved, and whether they support the final cited answer. Evaluate the revised answer before deciding whether to deliver or flag it. Gate retries with a persisted attempt counter.

For deployment, keep full documents in S3 and pass keys through Step Functions. Parse uploaded PDFs before indexing. Enrich discovered repository links after paper retrieval. Check model availability and actual regional pricing before provisioning.
