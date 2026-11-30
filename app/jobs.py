import hashlib
import json
import os
from functools import lru_cache
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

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


class ResearchRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=180)


@router.post("", status_code=202)
def submit(request: ResearchRequest, user: str = Depends(owner)):
    from app.services.aws import client
    if not any(c.isalnum() for c in request.topic):
        raise HTTPException(422, "Enter a research question")
    job = uuid4()
    client("stepfunctions").start_execution(stateMachineArn=os.environ["SFN_WORKFLOW_ARN"],
        name=f"{user}-{job}", input=json.dumps({"topic": request.topic.strip(), "channel": "api"}))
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
        steps = []
        for page in history:
            for event in page["events"]:
                for field, phase in (("stateEnteredEventDetails", "start"), ("stateExitedEventDetails", "end")):
                    if field in event:
                        steps.append({"state": event[field]["name"], "phase": phase,
                                      "time": event["timestamp"].isoformat()})
        progress["steps"] = steps
    if execution["status"] != "SUCCEEDED":
        return {"status": execution["status"], **progress}
    output = json.loads(execution["output"])
    report = client("s3").get_object(Bucket=os.environ["S3_REPORTS_BUCKET"], Key=output.pop("report_key"))
    return {**output, **progress, "answer": report["Body"].read().decode()}
