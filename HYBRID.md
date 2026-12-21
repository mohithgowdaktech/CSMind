# Run the CSMind hybrid showcase

Deploy one stack in Sydney. API Gateway authenticates requests with Cognito and invokes FastAPI on Lambda. Step Functions Standard records the model's retrieval decision, each evaluation, and the final delivery status. The ordered steps are in [hybrid_research.json](stepfunctions/hybrid_research.json).

| Work | Implementation |
| --- | --- |
| Supervisor | Groq selects cached evidence or live search after inspecting the nearest stored abstracts. An empty corpus triggers live search. |
| Web Search | Groq formulates a query. Lambda searches arXiv, Crossref and Wikipedia, records source failures, and writes public source records to DynamoDB. |
| Semantic retrieval | MiniLM on Lambda embeds source text and queries at 384 dimensions. S3 Vectors stores and ranks the vectors. The RAG specialist selects up to five relevant passages. |
| CS Actions | Groq drafts a comparison with original URLs, reports the evidence for benchmarks, and identifies gaps. |
| Evaluation | Groq scores the draft against its evidence. A score below 0.7 triggers one new search using the evaluator's query. A second low score flags the report for review. |
| Delivery | S3 stores the Markdown and evidence audit for 30 days. DynamoDB records sessions and reports. The authenticated job endpoint returns the answer, scores and token usage. |
| Operations | CloudWatch retains logs for seven days. The EventBridge digest schedule starts disabled. |

The reasoning backend applies to the supervisor, Web Search, RAG and CS Actions. The Bedrock setting calls Nova Lite via Converse. MiniLM runs on Lambda and the evaluator always uses Groq. During Groq runs, research questions and selected public source excerpts go to Groq. [Groq model limits](https://console.groq.com/docs/rate-limits) · [Sydney S3 Vectors endpoint](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-regions-quotas.html)

[Model decision and trade-offs](docs/model-decision.md)

## Release the Sydney trial from GitHub

1. Open a pull request against `main`. **Test and build CSMind** runs the Python tests and builds the three Linux Lambda archives.
2. Merge the pull request. GitHub builds the merged commit and retains its release archives for seven days. The live trial continues serving its current version.
3. When the main build succeeds, open **Actions → Deploy Sydney trial → Run workflow**, select `main`, and click **Run workflow**. The release uses the successful main build for the selected commit. If its artifacts have expired, rerun that commit's main build first.
4. Check the deployment job for the commit SHA and workspace URL. It updates the existing CloudFormation stack, waits for completion, and checks the public landing page. Signed-in research can be tested separately.

The deployment uses GitHub OIDC and the AWS role defined in [github-deploy.yaml](infrastructure/github-deploy.yaml). Runtime credentials stay in AWS Parameter Store. The GitHub role can only upload release archives and start a stack update. CloudFormation performs the update with the `csmind-cfn-hybrid-deploy` service role from the same template, which can manage the resources `hybrid.yaml` defines, scoped to `csmind-hybrid-*` names where AWS allows ([CloudFormation service roles](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html)). Once a stack update has used the service role, CloudFormation keeps using it for later updates of the stack, including local `sam deploy` runs, so a new resource type in `hybrid.yaml` needs a matching permission in `github-deploy.yaml` first. To roll back a release, revert its change on `main`, let the build pass, and deploy the resulting commit.

## Deploy from AWS CloudShell

Use a Sydney AWS session with permissions to create the resources in [hybrid.yaml](hybrid.yaml), pass the generated IAM roles and deploy Lambda packages. The evaluator requires a Groq API key. The template reads a standard SSM SecureString through its Lambda role using the default SSM encryption key.

If using the prebuilt `csmind-hybrid.zip`, upload it through CloudShell's **Actions → Upload file** and unpack it into a new directory:

```bash
unzip csmind-hybrid.zip -d csmind-demo
cd csmind-demo
```

If using the source checkout, run `python scripts/package_hybrid.py` first. The packager downloads Linux x86-64 Python 3.12 wheels and writes three Lambda archives to `.build/`.

Set the provider and store the key once in your account. The prompt hides the key. If the parameter already exists, reuse it.

```bash
export AWS_DEFAULT_REGION=ap-southeast-2
export LLM_BACKEND=groq
python3 -c "import boto3,getpass; boto3.client('ssm').put_parameter(Name='/csmind/groq/api-key', Type='SecureString', Value=getpass.getpass('Groq key: '), Overwrite=True)"
```

Deploy using the AWS SAM CLI. The deploy command packages the local archives and state machine into SAM-managed S3 storage.

```bash
sam deploy --template-file hybrid.yaml --stack-name csmind-hybrid \
  --region ap-southeast-2 --resolve-s3 --capabilities CAPABILITY_IAM \
  --parameter-overrides LLMBackend="$LLM_BACKEND"
```

To switch providers, change `LLM_BACKEND` in your shell and rerun the deployment command. This updates the deployed Lambda environment and provider permissions. To enable the daily 08:00 UTC digest, include `DigestState=ENABLED Sender=<verified-sender-email> Recipient=<recipient-email>` in the deployment overrides. SES sandbox accounts also require a verified recipient. Use a sender email identity matching the role's SES permission.

## Show a real execution

Each job checks Crossref alongside the existing retrieval route and resolves the first two DOI results through Unpaywall. Before deployment, store your Unpaywall contact email in Sydney Parameter Store at `/csmind/unpaywall/contact-email`. Only Unpaywall receives this address. The audit records available locations and lookup failures. The evidence reader prefers arXiv HTML and extracts PDF passages from supported academic hosts. DynamoDB and Step Functions handle Crossref throttling.

After three unsuccessful attempts, or a cooldown exceeding 60 seconds, signed-in users can retry the source or explicitly continue with the available evidence. Unattended jobs fail at this gate. A successful search with zero matches completes the source check. The full-text reader prefers arXiv HTML and can read text from PDFs on approved academic hosts. Its PDF budget is 8 MB and the first 20 pages. Scanned pages require OCR and can yield no usable passages.

For signed-in workspace jobs, two low scores pause the execution before the final report is written. The workspace displays the draft and the reasons for review. **Approve and save** records the user's decision and optional comment in the evidence audit and saves a report labeled `human_approved`. **Revise with feedback** asks the writer to revise the prior draft against its existing evidence. The evaluator checks the remarks explicitly. If the revised answer still scores below 0.7, the workflow performs one targeted search, checks Crossref for that query, and evaluates again. A revised draft that still scores below 0.7 returns to the reviewer. Use the same account and the workspace URL containing the job ID to reconnect. Each report or source approval expires one hour after Step Functions enters its wait state. On timeout the workflow replaces the pending callback and preview with an expired status and ends without saving or emailing a report. Closing the browser does not restart the timer. Digest runs continue to deliver flagged reports for offline review.

Open the stack's `Endpoint` in a browser for the research workspace. **Play example** animates a labeled sample run. **Sign in** uses the Cognito app client. After authentication, **Run research** submits the question and polls the caller's execution history every three seconds. The map shows the cached-source shortcut, the live-search path and the evaluation retry loop. The run history records state entries; the completed result includes scores, reasons and the answer. You can also open `app/workspace.html` locally for the sample animation.

1. In the Cognito console, open the user pool identified by the stack's `UserPool` output. Create a demo user with their email and a temporary password.
2. Run the client below in CloudShell. It signs in, handles the first password change, calls the deployed API, polls the job, and prints the answer and evaluation history. An existing Cognito ID token in `CSMIND_ID_TOKEN` also works.
3. Open the Step Functions Standard execution whose name ends in the printed job ID. Show the supervisor's reason at **PlanResearch**, the chosen branch at **ChooseSource**, and the evidence judgment at **QualityDecision**. Actual scores determine whether the retry runs. The final output links the report and evidence audit to S3 keys.
4. Repeat a similar question to exercise retrieval from the existing corpus. Sequential searches skip MiniLM document embeddings for known source IDs. Concurrent first-time searches can both embed the same document, and their upserts use the same vector key.

```bash
python3 scripts/hybrid_demo.py "Which efficient transformers report measured peak GPU memory?"
```

For a console-only workflow run, start the state machine with `{"topic":"efficient transformers","channel":"api"}`. The result is in the execution output and S3. The HTTP demo additionally exercises Cognito, API Gateway and caller-scoped job retrieval.

## Spend and teardown

### Measuring the factuality and efficiency tradeoff

After ranking abstracts, comparison and benchmark questions enter a bounded full-text search. The workflow inspects up to two arXiv HTML editions, caches parsed sections and simple table rows in S3, and embeds up to four candidate passages per paper in a separate S3 Vectors index. The writer receives up to four retrieved passages with source locations. The evaluator must supply matching quotations for numerical comparison sentences. Missing HTML and tables with merged headers limit coverage. A matching quotation checks provenance; expert review still matters for units and experimental comparability.

For a paired evaluation, run the same questions with the same backend and corpus, once with the deployment parameter `FullTextEnabled=false` and once with `true`. Label expected facts and verify citations against the papers. Record elapsed seconds from Step Functions and total reasoning/evaluator tokens from the audit. Track cold and warm runs separately. Use `python scripts/compare_rag.py runs.json` from the source checkout. Each JSON input has positive `seconds_budget` and `token_budget` and a `pairs` list. Each pair contains `abstract` and `full_text` records with `correct_cited_facts`, `expected_facts`, `unsupported_numbers`, `seconds`, and `tokens`. The offline score weights cited factual coverage at 70%, latency at 15%, and token efficiency at 15%. Any unsupported numerical claim scores zero. Token count is a cost proxy. The live 0.7 retry threshold remains a separate evidence judgment.

Groq's published free limits apply per organization and model. Provider throttling has one bounded retry in Step Functions. The optional Bedrock reasoning route incurs inference charges. AWS meters workflow transitions, Lambda, vector queries, storage, logs, and optional email. Use the per-call input/output token counts in the audit and actual billed usage for the demo budget. The stack creates no OpenSearch collection, Beanstalk instances, load balancer, or NAT gateway. [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) · [S3 Vectors pricing](https://aws.amazon.com/s3/pricing/) · [Step Functions pricing](https://aws.amazon.com/step-functions/pricing/)

To retire the demo, download reports you want to keep, empty the stack's reports bucket, then run `sam delete --stack-name csmind-hybrid --region ap-southeast-2`. Deleting the stack removes the tables and vector index. The SSM parameter you created belongs to your account and can be removed separately when you finish using it.
