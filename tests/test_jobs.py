import json
import os
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import UUID

from fastapi import HTTPException

from app import jobs


class CloudJobs(unittest.TestCase):
    def test_review_callback_is_scoped_and_preserves_feedback(self):
        aws = MagicMock()
        revision = "a" * 64
        aws.get_item.return_value = {"Item": {"revision": {"S": revision}, "token": {"S": "task"}}}
        with patch.dict(os.environ, DYNAMO_REPORTS_TABLE="reports"), patch("app.services.aws.client", return_value=aws):
            for action in ("approve", "research"):
                jobs.review(UUID(int=1), jobs.HumanReview(action=action, revision=revision,
                            feedback="Check the baseline"), "student")
                args = aws.send_task_success.call_args.kwargs
                self.assertEqual(json.loads(args["output"])["action"], action)
                self.assertEqual(json.loads(args["output"])["feedback"], "Check the baseline")
                self.assertEqual(aws.get_item.call_args.kwargs["Key"]["report_id"]["S"], f"student-{UUID(int=1)}")
            with self.assertRaises(HTTPException):
                jobs.review(UUID(int=1), jobs.HumanReview(action="approve", revision="b"*64), "student")
            self.assertEqual(aws.send_task_success.call_count, 2)

    def test_trace_uses_callers_execution_and_strips_state_data(self):
        from datetime import datetime, timezone
        aws = MagicMock()
        job = UUID(int=1)
        arn = "arn:aws:states:ap-southeast-2:123456789012:stateMachine:research"
        aws.describe_execution.return_value = {"status": "RUNNING"}
        paginator = aws.get_paginator.return_value
        paginator.paginate.return_value = [{"events": [{"timestamp": datetime.now(timezone.utc),
            "stateEnteredEventDetails": {"name": "LiveSearch", "input": "private"}}]}]
        with patch.dict(os.environ, SFN_WORKFLOW_ARN=arn), patch("app.services.aws.client", return_value=aws):
            result = jobs.result(job, "student", trace=True)
        paginator.paginate.assert_called_once_with(executionArn=arn.replace(":stateMachine:", ":execution:") +
            f":student-{job}", includeExecutionData=False, maxResults=1000)
        step, = result["steps"]
        self.assertEqual((step["state"], step["phase"]), ("LiveSearch", "start"))
        self.assertEqual(set(step), {"state", "phase", "time"})

    def test_submit_and_read_use_caller_scoped_execution(self):
        aws = MagicMock()
        service = "arn:aws:states:ap-southeast-2:123456789012:stateMachine:csmind"
        with patch.dict(os.environ, SFN_WORKFLOW_ARN=service, S3_REPORTS_BUCKET="reports"), patch("app.services.aws.client", return_value=aws):
            response = jobs.submit(jobs.ResearchRequest(topic="graphs"), "student-one")
            job = response["job_id"]
            self.assertIsInstance(job, UUID)
            args = aws.start_execution.call_args.kwargs
            self.assertEqual(args["name"], "student-one-" + str(job))
            self.assertEqual(json.loads(args["input"]), {"topic": "graphs", "channel": "workspace"})
            aws.describe_execution.return_value = {"status": "RUNNING"}
            self.assertEqual(jobs.result(job, "student-two"), {"status": "RUNNING"})
            self.assertTrue(aws.describe_execution.call_args.kwargs["executionArn"].endswith(":student-two-" + str(job)))
            aws.get_object.assert_not_called()
            aws.describe_execution.return_value = {"status": "SUCCEEDED",
                "output": json.dumps({"status": "ready", "report_key": "runs/result.md"})}
            aws.get_object.return_value = {"Body": BytesIO(b"Cited answer")}
            self.assertEqual(jobs.result(job, "student-one"), {"status": "ready", "answer": "Cited answer"})
            aws.get_object.assert_called_once_with(Bucket="reports", Key="runs/result.md")

    def test_cognito_is_required_on_cloud_routes(self):
        import jwt
        from fastapi.security import HTTPAuthorizationCredentials
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid")
        with patch.dict(os.environ, COGNITO_USER_POOL_ID="pool", COGNITO_CLIENT_ID="client"), patch("app.jobs.key_set") as keys:
            keys.return_value.get_signing_key_from_jwt.side_effect = jwt.InvalidTokenError()
            with self.assertRaises(HTTPException) as error:
                jobs.owner(credentials)
            self.assertEqual(error.exception.status_code, 401)
