# CSMind operations runbook

How to respond when a `csmind-hybrid` alarm fires. Every alarm in `hybrid.yaml` sends to the `AlarmTopic` SNS topic, which emails the `AlarmEmail` parameter when it is set. Without an email address, the alarms still appear in the CloudWatch console but nobody is notified.

## Where to look

- **Dashboard:** CloudWatch → Dashboards → `csmind-hybrid-operations` (API errors and latency, workflow outcomes, tokens per role, review scores, provider and Crossref failures).
- **Traces:** X-Ray is on for every Lambda (`Tracing: Active` in `Globals`) and for the state machine. Open the failed execution in Step Functions and choose **View trace** to see which Lambda was slow or failed.
- **Logs:** every log line is one JSON object with `level`, `service`, `state`, `time` and `run_id`. The `run_id` is the Step Functions execution name (`<user hash>-<job id>`), so one job can be followed across all Lambdas. Questions, passages and model output are never logged, only their lengths and counts.

Follow one job across the Lambdas with CloudWatch Logs Insights, selecting all `/aws/lambda/csmind-hybrid-*` log groups:

```
fields @timestamp, state, level, @message
| filter run_id = "<execution name>"
| sort @timestamp asc
```

Find recent warnings and errors:

```
fields @timestamp, @log, state, run_id, @message
| filter level in ["WARNING", "ERROR"]
| sort @timestamp desc
| limit 50
```

## Alarms

### `csmind-hybrid-api-5xx` and `csmind-hybrid-api-lambda-errors`

The HTTP API returned a 5xx, or the FastAPI Lambda raised an unhandled error.

1. Open the `Http` function's log group and filter for `ERROR`. A 503 with "Configure Cognito" means `COGNITO_USER_POOL_ID` or `COGNITO_CLIENT_ID` is missing from the function's environment.
2. Check the API access log group (`ApiAccessLogs`) for the failing route and status. It records the route, status and latency, but not the caller's IP address.
3. A Step Functions `start_execution` failure points at the API role's permissions or a wrong `SFN_WORKFLOW_ARN`.

### `csmind-hybrid-workflow-failed` and `csmind-hybrid-workflow-timed-out`

A research execution failed or ran past its timeout.

1. In Step Functions, open the failed execution. The first red state names the Lambda. Open its trace and log stream from there.
2. Search that Lambda's logs for the execution's `run_id`.
3. A timeout during a review wait is expected when nobody answers within an hour (the callback expiry in `app/jobs.py`). Treat it as an incident only if the job was not waiting for review.

### `csmind-hybrid-provider-busy`

Groq returned 429, 502, 503 or 504 at least 3 times in each of two consecutive 5-minute periods (`app/services/reasoning.py`).

1. Check the `provider_busy` log lines for `backend` and `code`. 429 means the Groq rate or token quota is exhausted; 502 to 504 mean the provider is unwell.
2. Check that the Groq key in SSM (`/csmind/groq/api-key`) is valid. A wrong or revoked key returns 401, which is not counted here: the worker fails instead, so it shows up as `workflow-failed`.
3. To switch the workers to Bedrock, redeploy with `LLMBackend=bedrock`. The evaluator stays on Groq (`hybrid.yaml` `Evaluator`), so judging resumes only when Groq recovers.

### `csmind-hybrid-crossref-unavailable`

Crossref could not complete a source check after its retries.

1. Check the `scholar` log lines for `failure` (for example `Crossref HTTP 429`) and `attempt`.
2. Signed-in workspace jobs pause for source review, and the user can choose `retry_source` or `continue_sources`. Unattended jobs fail, so expect a matching `workflow-failed` alarm.
3. Repeated 429s mean the polite-pool contact (`/csmind/unpaywall/contact-email`) is missing or Crossref is limiting the account; wait, or reduce traffic.

## After an incident

Write a short review in `docs/` covering what broke, how the alarm and trace led to the cause, the fix, and what would catch it sooner. Link the execution and the dashboard time range.
