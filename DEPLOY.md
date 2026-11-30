# Deploy the Classic architecture in ap-southeast-2

For the student hybrid deployment with Groq, S3 Vectors and FastAPI on Lambda, use the [hybrid CloudShell guide](HYBRID.md). The following commands deploy the separate Classic architecture.

Confirm the AWS account can create **Bedrock Agents Classic** before creating the knowledge stack. AWS limited new agent creation to existing eligible accounts on July 30, 2026. Select a model or inference profile available to the account in Sydney that supports multi-agent collaboration and Converse. The embedding model in this project is Titan Text Embeddings V2. [AWS account availability](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-classic-maintenance-mode.html) · [Multi-agent model support](https://docs.aws.amazon.com/bedrock/latest/userguide/multi-agents-supported.html)

The stacks create billable infrastructure including OpenSearch Serverless, Elastic Beanstalk compute, and a load balancer. The digest schedule starts disabled. Deployment requires AWS CLI credentials, a private S3 artifact bucket in the region, two private subnets in different availability zones with outbound HTTPS, a verified SES sender email identity, and a verified recipient if SES is sandboxed. The knowledge stack uses a CloudFormation execution role with stack creation permissions and OpenSearch Serverless data-plane IAM access (`aoss:APIAccessAll`). Pass this IAM role ARN as both the execution role and index administrator. The collection endpoint accepts signed requests from the two principals in its data access policy.

An empty `ListAgents` result confirms permission to list agents. AWS applies its account eligibility check to `CreateAgent` and `InvokeInlineAgent`. A profile with status `ACTIVE` can still refer to a retired model. Claude 3 Haiku reached end of life in Sydney on September 10, 2026. [Classic access details](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-classic-maintenance-mode.html) · [Regional model lifecycle](https://docs.aws.amazon.com/bedrock/latest/userguide/model-lifecycle-legacy.html)

The supplied Sydney profiles map to the following roles in `.env.example`.

| Requested role | Profile ARN | Deployment support |
| --- | --- | --- |
| Supervisor | `arn:aws:bedrock:ap-southeast-2:620176731280:inference-profile/au.anthropic.claude-haiku-5-5` | Haiku 5.5 launched after the Classic catalog freeze. |
| RAG, Web Search and CS Actions | `arn:aws:bedrock:ap-southeast-2:620176731280:inference-profile/au.anthropic.claude-haiku-4-5-20251001-v1:0` | AWS omits Haiku 4.5 from its published Classic collaborator list. |
| Evaluator | `arn:aws:bedrock:ap-southeast-2:620176731280:inference-profile/au.anthropic.claude-haiku-4-5-20251001-v1:0` | The evaluator invokes Bedrock Converse directly. |
| Classic agent alternative | `arn:aws:bedrock:ap-southeast-2:620176731280:inference-profile/apac.amazon.nova-lite-v1:0` | AWS lists Nova Lite for multi-agent collaboration. |

The PowerShell example below uses Nova Lite for the four Classic agents and Haiku 4.5 for the evaluator. The account-specific ARNs are independent stack parameters. Existing deployments using only `ModelId` still apply that model to every role. [Classic catalog freeze](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-classic-maintenance-mode.html) · [Collaborator model list](https://docs.aws.amazon.com/bedrock/latest/userguide/multi-agents-supported.html) · [Haiku 5.5 launch date](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html) · [Haiku 4.5 inference profiles](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-4-5.html)

```powershell
$env:AWS_DEFAULT_REGION = "ap-southeast-2"
$artifacts = "<artifact bucket>"
$executionRole = "<CloudFormation execution role ARN>"
$env:BEDROCK_SUPERVISOR_MODEL_ARN = "arn:aws:bedrock:ap-southeast-2:620176731280:inference-profile/apac.amazon.nova-lite-v1:0"
$env:BEDROCK_SUBAGENT_MODEL_ARN = $env:BEDROCK_SUPERVISOR_MODEL_ARN
$env:BEDROCK_EVALUATOR_MODEL_ARN = "arn:aws:bedrock:ap-southeast-2:620176731280:inference-profile/au.anthropic.claude-haiku-4-5-20251001-v1:0"
$sender = "<verified sender email>"
$recipient = "<digest recipient>"
$vpc = "<VPC ID>"
$subnets = "<subnet-a>,<subnet-b>"
$platform = "<Elastic Beanstalk Python 3.12 platform ARN>"
```

Build the bundles and deploy the knowledge, application and web stacks in order. Run each command after the previous one succeeds.

```powershell
python scripts/package.py
aws cloudformation deploy --stack-name csmind-knowledge --template-file infrastructure/knowledge.yaml --role-arn $executionRole --capabilities CAPABILITY_IAM --parameter-overrides IndexAdminArn=$executionRole
aws cloudformation package --template-file template.yaml --s3-bucket $artifacts --output-template-file .build/core.yaml
aws cloudformation deploy --stack-name csmind-core --template-file .build/core.yaml --s3-bucket $artifacts --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND --parameter-overrides SupervisorModelArn=$env:BEDROCK_SUPERVISOR_MODEL_ARN SubagentModelArn=$env:BEDROCK_SUBAGENT_MODEL_ARN EvaluatorModelArn=$env:BEDROCK_EVALUATOR_MODEL_ARN Sender=$sender Recipient=$recipient
aws cloudformation package --template-file infrastructure/web.yaml --s3-bucket $artifacts --output-template-file .build/web.yaml
aws cloudformation deploy --stack-name csmind-web --template-file .build/web.yaml --capabilities CAPABILITY_IAM --parameter-overrides PlatformArn=$platform VpcId=$vpc Subnets=$subnets
```

Connect the API Gateway VPC link to the Beanstalk environment's internal listener.

```powershell
$environment = aws cloudformation describe-stacks --stack-name csmind-web --query "Stacks[0].Outputs[?OutputKey=='EnvironmentName'].OutputValue | [0]" --output text
$lbName = aws elasticbeanstalk describe-environment-resources --environment-name $environment --query "EnvironmentResources.LoadBalancers[0].Name" --output text
$lbArn = aws elbv2 describe-load-balancers --names $lbName --query "LoadBalancers[0].LoadBalancerArn" --output text
$listener = aws elbv2 describe-listeners --load-balancer-arn $lbArn --query 'Listeners[?Port==`80`].ListenerArn | [0]' --output text
aws cloudformation deploy --stack-name csmind-gateway --template-file infrastructure/gateway.yaml --parameter-overrides ListenerArn=$listener Subnets=$subnets
```

Create a student user in the Cognito pool and complete its initial password change. Use an ID token from the deployed app client for the following requests.

```powershell
$endpoint = aws cloudformation describe-stacks --stack-name csmind-gateway --query "Stacks[0].Outputs[0].OutputValue" --output text
$headers = @{Authorization = "Bearer $env:CSMIND_ID_TOKEN"}
$job = Invoke-RestMethod -Method Post -Uri "$endpoint/jobs" -Headers $headers -ContentType application/json -Body '{"topic":"How do efficient transformers reduce attention memory?"}'
Invoke-RestMethod -Uri "$endpoint$($job.status_url)" -Headers $headers
```

Poll the status URL until it returns an answer or a terminal failure. Inspect the execution history and CloudWatch logs for a failed job. The workflow emits the standard AWS/States execution metrics. To schedule email digests, update the core stack with `DigestState=ENABLED` and set `DigestTopic`. The default cron runs daily at 08:00 UTC (13:30 India time).

For teardown, remove the gateway, web, core and knowledge stacks in that order. S3 buckets containing research data must be emptied or retained before stack deletion. The artifact bucket and network belong to the deploying account.
