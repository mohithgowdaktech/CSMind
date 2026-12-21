import hashlib
import json
import os
from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID, uuid4
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator

from app.services import guard, observability

router = APIRouter(prefix="/jobs", tags=["AWS research workflow"])
bearer = HTTPBearer()


@lru_cache
def key_set(issuer):
    import jwt
    return jwt.PyJWKClient(issuer + "/.well-known/jwks.json")


def owner(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    import jwt
    pool = os.getenv("COGNITO_USER_POOL_ID")
    audience = os.getenv("COGNITO_CLIENT_ID")
    if not pool or not audience:
        raise HTTPException(503, "Configure Cognito to use cloud research jobs")
    issuer = f"https://cognito-idp.{os.getenv('AWS_REGION', 'ap-southeast-2')}.amazonaws.com/{pool}"
    try:
        key = key_set(issuer).get_signing_key_from_jwt(credentials.credentials)
        claims = jwt.decode(credentials.credentials, key.key, algorithms=["RS256"], audience=audience,
                            issuer=issuer, options={"require": ["sub", "exp"]})
        if claims.get("token_use") != "id":
            raise HTTPException(401, "A Cognito ID token is required")
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "Invalid Cognito token") from exc
    return hashlib.sha256(claims["sub"].encode()).hexdigest()[:24]


def visible(text):
    """Reject control, zero-width and bidirectional characters in user input.

    They have no place in a research question or review note, and they are
    how text can show one thing to a person and another to the model.
    """
    if guard.INVISIBLE.search(text):
        raise ValueError("Remove hidden or control characters")
    return text


class ResearchRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=180)

    _visible = field_validator("topic")(visible)


@router.post("", status_code=202)
def submit(request: ResearchRequest, user: str = Depends(owner)):
    from app.services.aws import client
    if not any(c.isalnum() for c in request.topic):
        raise HTTPException(422, "Enter a research question")
    job = uuid4()
    client("stepfunctions").start_execution(stateMachineArn=os.environ["SFN_WORKFLOW_ARN"],
        name=f"{user}-{job}", input=json.dumps({"topic": request.topic.strip(), "channel": "workspace"}))
    # The run id is the Step Functions execution name, so logs join to the trace.
    observability.log("api_submit", f"{user}-{job}", channel="workspace",
                      topic_chars=len(request.topic))
    return {"job_id": job, "status_url": f"/jobs/{job}"}


@router.get("/{job_id}")
def result(job_id: UUID, user: str = Depends(owner), trace: bool = False):
    from app.services.aws import client
    service = client("stepfunctions")
    arn = os.environ["SFN_WORKFLOW_ARN"].replace(":stateMachine:", ":execution:")
    execution_arn = f"{arn}:{user}-{job_id}"
    try:
        execution = service.describe_execution(executionArn=execution_arn)
    except service.exceptions.ExecutionDoesNotExist as exc:
        raise HTTPException(404, "Unknown research job") from exc
    progress = {}
    if trace:
        history = service.get_paginator("get_execution_history").paginate(
            executionArn=execution_arn, includeExecutionData=False, maxResults=1000)
        steps = execution_steps(event for page in history for event in page["events"])
        progress["steps"] = steps
    if execution["status"] == "RUNNING":
        recent = steps if trace else []
        if not trace:
            history = service.get_execution_history(executionArn=execution_arn, reverseOrder=True,
                                                     maxResults=8, includeExecutionData=False)
            recent = [{"state": e["stateEnteredEventDetails"]["name"], "phase": "start"}
                      for e in reversed(history["events"]) if "stateEnteredEventDetails" in e]
        if recent and recent[-1]["state"] in {"WaitForReviewer","WaitForScholarDecision"} and recent[-1]["phase"] == "start":
            row = pending_row(user, job_id)
            if "token" in row:
                return {"status": "awaiting_review", "revision": row["revision"]["S"],
                        **json.loads(row["preview"]["S"]), **progress}
    if execution["status"] != "SUCCEEDED":
        return {"status": execution["status"], **progress}
    output = json.loads(execution["output"])
    if output.get("status") == "review_expired":
        return {"status": "review_expired", **progress}
    storage = client("s3")
    bucket = os.environ["S3_REPORTS_BUCKET"]
    report = storage.get_object(Bucket=bucket, Key=output.pop("report_key"))
    if trace and output.get("audit_key"):
        from botocore.exceptions import ClientError
        try:
            audit = json.load(storage.get_object(Bucket=bucket, Key=output["audit_key"])["Body"])
            output["papers"] = [{"title": p["title"], "id": p["id"]} for p in audit.get("papers", [])]
            output["passages"] = audit.get("passages", [])
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in {"NoSuchKey", "404"}:
                raise
    return {**output, **progress, "answer": report["Body"].read().decode()}


def execution_steps(events):
    """Collapse service events to state visits, retaining fork and join dependencies."""
    lineage = {}
    parallel_leaves = {}
    steps = []
    for event in events:
        event_id = event["id"]
        parents, scope = lineage.get(event.get("previousEventId"), ((), ()))
        entered = event.get("stateEnteredEventDetails")
        exited = event.get("stateExitedEventDetails")
        if entered:
            steps.append({"state": entered["name"], "phase": "start", "id": event_id,
                          "after": list(parents), "time": event["timestamp"].isoformat()})
            if scope:
                leaves = parallel_leaves[scope[-1]]
                leaves.difference_update(parents)
                leaves.add(event_id)
            parents = (event_id,)
            if event["type"] == "ParallelStateEntered":
                scope = (*scope, event_id)
                parallel_leaves[event_id] = set()
        elif exited:
            if event["type"] == "ParallelStateExited" and scope:
                visit = scope[-1]
                parents = tuple(sorted(parallel_leaves.pop(visit))) or (visit,)
                scope = scope[:-1]
                if scope:
                    parallel_leaves[scope[-1]].discard(visit)
                    parallel_leaves[scope[-1]].update(parents)
            else:
                visit = parents[0] if parents else None
            steps.append({"state": exited["name"], "phase": "end", "id": visit,
                          "time": event["timestamp"].isoformat()})
        lineage[event_id] = parents, scope
    return steps


def pending_row(user, job_id):
    from app.services.aws import client
    return client("dynamodb").get_item(TableName=os.environ["DYNAMO_REPORTS_TABLE"],
        Key={"report_id": {"S": f"{user}-{job_id}"}}, ConsistentRead=True).get("Item", {})


class HumanReview(BaseModel):
    action: Literal["approve", "research", "retry_source", "continue_sources"]
    feedback: str = Field(default="", max_length=1000)
    revision: str = Field(pattern="^[0-9a-f]{64}$")

    _visible = field_validator("feedback")(visible)


@router.post("/{job_id}/review", status_code=202)
def review(job_id: UUID, decision: HumanReview, user: str = Depends(owner)):
    from botocore.exceptions import ClientError
    from app.services.aws import client
    feedback = decision.feedback.strip()
    if decision.action == "research" and not feedback:
        raise HTTPException(422, "Describe what you want changed in the report.")
    row = pending_row(user, job_id)
    if row.get("revision", {}).get("S") != decision.revision or "token" not in row:
        raise HTTPException(409, "This draft is no longer awaiting your decision.")
    preview = json.loads(row.get("preview", {}).get("S", "{}"))
    if preview.get("expires_at") and datetime.now(timezone.utc) >= datetime.fromisoformat(preview["expires_at"]):
        raise HTTPException(409, "The one-hour review window has expired.")
    source_review = preview.get("kind") == "source"
    if source_review != (decision.action in {"retry_source", "continue_sources"}):
        raise HTTPException(409, "The decision does not match this review.")
    try:
        client("stepfunctions").send_task_success(taskToken=row["token"]["S"],
            output=json.dumps({"action": decision.action, "feedback": feedback, "revision": decision.revision}))
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {"TaskTimedOut", "InvalidToken", "TaskDoesNotExist"}:
            raise HTTPException(409, "This decision has expired or was already submitted.") from exc
        raise
    observability.log("api_review", f"{user}-{job_id}", action=decision.action,
                      source_review=source_review, feedback_chars=len(feedback))
    return {"status": "RUNNING"}
