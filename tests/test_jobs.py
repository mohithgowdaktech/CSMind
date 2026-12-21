import json
import os
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import UUID

from fastapi import HTTPException

from app import jobs


class CloudJobs(unittest.TestCase):
    def test_expired_review_has_no_report_to_load(self):
        service = MagicMock()
        service.describe_execution.return_value = {"status": "SUCCEEDED", "output": '{"status":"review_expired"}'}
        with patch.dict(os.environ, SFN_WORKFLOW_ARN="workflow"), patch("app.services.aws.client", return_value=service):
            self.assertEqual(jobs.result(UUID(int=1), "user"), {"status":"review_expired"})
        service.get_object.assert_not_called()

    def test_late_approval_cannot_resume_a_task_during_timeout_cleanup(self):
        revision = "d" * 64
        row = {"revision": {"S": revision}, "token": {"S": "pending"},
               "preview": {"S": '{"kind":"report","expires_at":"2000-01-01T00:00:00+00:00"}'}}
        with patch.object(jobs, "pending_row", return_value=row), patch("app.services.aws.client") as client:
            with self.assertRaises(HTTPException) as error:
                jobs.review(UUID(int=1), jobs.HumanReview(action="approve", revision=revision), "user")
        self.assertEqual(error.exception.status_code, 409)
        client.assert_not_called()

    def test_completed_workspace_job_exposes_passages_without_private_audit_fields(self):
        aws = MagicMock()
        output = {"status": "ready", "report_key": "runs/test/report.md", "audit_key": "runs/test/evidence.json"}
        aws.describe_execution.return_value = {"status":"SUCCEEDED", "output":json.dumps(output)}
        paper = {"title":"HTNet", "id":"https://arxiv.org/abs/2307.14637"}
        passage = {"url":paper["id"], "location":"Section 3", "text":"Passage text"}
        audit = {"papers":[{**paper, "summary":"abstract"}], "passages":[passage], "internal":"private"}
        aws.get_object.side_effect = [{"Body":BytesIO(b"Answer")}, {"Body":BytesIO(json.dumps(audit).encode())}]
        with patch.dict(os.environ, SFN_WORKFLOW_ARN="workflow", S3_REPORTS_BUCKET="reports"), patch("app.services.aws.client", return_value=aws):
            result = jobs.result(UUID(int=1), "student", trace=True)
        self.assertEqual(result["papers"], [paper])
        self.assertEqual(result["passages"], [passage])
        self.assertNotIn("internal", result)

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
        paginator.paginate.return_value = [{"events": [{"id": 2, "previousEventId": 0,
            "type": "TaskStateEntered", "timestamp": datetime.now(timezone.utc),
            "stateEnteredEventDetails": {"name": "LiveSearch", "input": "private"}}]}]
        with patch.dict(os.environ, SFN_WORKFLOW_ARN=arn), patch("app.services.aws.client", return_value=aws):
            result = jobs.result(job, "student", trace=True)
        paginator.paginate.assert_called_once_with(executionArn=arn.replace(":stateMachine:", ":execution:") +
            f":student-{job}", includeExecutionData=False, maxResults=1000)
        step, = result["steps"]
        self.assertEqual((step["state"], step["phase"]), ("LiveSearch", "start"))
        self.assertEqual(set(step), {"state", "phase", "time", "id", "after"})

    def test_execution_graph_preserves_parallel_join_and_separate_visits(self):
        from datetime import datetime, timezone
        events = []
        for event_id, previous, kind, name in [
            (2, 0, "ParallelStateEntered", "Sources"), (3, 2, "ParallelStateStarted", None),
            (4, 3, "TaskStateEntered", "Search"), (5, 3, "TaskStateEntered", "Check"),
            (6, 4, "TaskStateExited", "Search"), (7, 5, "TaskStateExited", "Check"),
            (8, 7, "ParallelStateExited", "Sources"), (9, 8, "PassStateEntered", "Merge"),
            (10, 9, "PassStateExited", "Merge"), (11, 10, "TaskStateEntered", "Search"),
        ]:
            event = {"id": event_id, "previousEventId": previous, "type": kind,
                     "timestamp": datetime.now(timezone.utc)}
            if name:
                field = "stateEnteredEventDetails" if kind.endswith("Entered") else "stateExitedEventDetails"
                event[field] = {"name": name}
            events.append(event)
        steps = jobs.execution_steps(events)
        self.assertEqual([(s["id"], s["after"]) for s in steps if s["phase"] == "start"],
                         [(2, []), (4, [2]), (5, [2]), (9, [4, 5]), (11, [9])])
        self.assertEqual([s["id"] for s in steps if s["phase"] == "end"], [4, 5, 2, 9])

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

    def test_hidden_characters_are_rejected_in_user_input(self):
        from pydantic import ValidationError
        for topic in ("graphs\u202e", "gra\u200bphs", "graphs\u0000"):
            with self.assertRaises(ValidationError):
                jobs.ResearchRequest(topic=topic)
        with self.assertRaises(ValidationError):
            jobs.HumanReview(action="research", feedback="add\u2066 more", revision="a" * 64)
        self.assertEqual(jobs.HumanReview(action="research", feedback="Line one\nLine two",
                                          revision="a" * 64).feedback, "Line one\nLine two")
        self.assertEqual(jobs.ResearchRequest(topic="Graph neural networks?").topic, "Graph neural networks?")

    def test_cognito_is_required_on_cloud_routes(self):
        import jwt
        from fastapi.security import HTTPAuthorizationCredentials
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid")
        with patch.dict(os.environ, COGNITO_USER_POOL_ID="pool", COGNITO_CLIENT_ID="client"), patch("app.jobs.key_set") as keys:
            keys.return_value.get_signing_key_from_jwt.side_effect = jwt.InvalidTokenError()
            with self.assertRaises(HTTPException) as error:
                jobs.owner(credentials)
            self.assertEqual(error.exception.status_code, 401)
