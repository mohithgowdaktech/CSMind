import os

import boto3
from botocore.config import Config


def client(service):
    return boto3.client(service, region_name=os.getenv("AWS_REGION", "ap-southeast-2"))


def invoke_supervisor(session_id, prompt):
    runtime = boto3.client("bedrock-agent-runtime", region_name=os.getenv("AWS_REGION", "ap-southeast-2"),
                           config=Config(read_timeout=240, retries={"total_max_attempts": 1}))
    response = runtime.invoke_agent(
        agentId=os.environ["BEDROCK_SUPERVISOR_AGENT_ID"],
        agentAliasId=os.environ["BEDROCK_SUPERVISOR_AGENT_ALIAS_ID"],
        sessionId=session_id, inputText=prompt)
    return b"".join(e["chunk"]["bytes"] for e in response["completion"] if "chunk" in e).decode()


def save_report(key, markdown):
    return client("s3").put_object(Bucket=os.environ["S3_REPORTS_BUCKET"], Key=key,
                                   Body=markdown.encode(), ContentType="text/markdown")


def save_session(session_id, topic):
    return client("dynamodb").put_item(TableName=os.environ["DYNAMO_SESSIONS_TABLE"],
                                       Item={"session_id": {"S": session_id}, "topic": {"S": topic}})
