"""Exercise the shipped routing definition and Lambda tasks without an AWS account."""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from lambdas import workflow

STATES = json.loads((Path(__file__).resolve().parents[1] /
                     "stepfunctions/research_workflow.json").read_text())["States"]


def next_after_score(event):
    decision = STATES["ScoreDecision"]
    for rule in decision["Choices"]:
        value = event
        for key in rule["Variable"][2:].split("."):
            value = value[key]
        if "NumericGreaterThanEquals" in rule and value >= rule["NumericGreaterThanEquals"]:
            return rule["Next"]
        if "NumericEquals" in rule and value == rule["NumericEquals"]:
            return rule["Next"]
    return decision["Default"]


class ResearchWorkflow(unittest.TestCase):
    def simulate(self, scores, channel):
        stored = {}
        aws = MagicMock()
        source = {"id": "https://arxiv.org/abs/1234.56789", "title": "Fixture", "summary": "Sparse attention."}
        new = {**source, "id": "https://example.org/second", "summary": "Additional context."}
        reviews = [{"score": n, "query": "attention memory", "reason": "Fixture review"} for n in scores]
        aws.converse.side_effect = [{"output": {"message": {"content": [{"text": json.dumps(r)}]}}}
                                    for r in reviews]
        aws.retrieve.return_value = {"retrievalResults": []}
        env = {"BEDROCK_KB_ID": "kb", "DYNAMO_PAPERS_TABLE": "papers", "EVALUATOR_MODEL_ID": "model",
               "DYNAMO_REPORTS_TABLE": "reports", "SES_SENDER_EMAIL": "sender", "DIGEST_RECIPIENT": "recipient"}
        with (patch.dict(os.environ, env), patch.object(workflow, "client", return_value=aws),
              patch.object(workflow, "put", side_effect=lambda bucket, key, body: stored.update({key: body})),
              patch.object(workflow, "get", side_effect=stored.__getitem__),
              patch.object(workflow, "save_session"), patch.object(workflow.sources, "search", return_value=[source]),
              patch.object(workflow.sources, "paper_repositories", return_value=[]),
              patch.object(workflow, "save_report", side_effect=lambda key, text: stored.update({key: text})),
              patch.object(workflow, "invoke_supervisor", return_value="See " + source["id"]) as supervisor,
              patch.object(workflow.sources, "live", return_value=([new], [])) as expand):
            event = workflow.ingest({"run_id": "demo", "topic": "attention", "channel": channel}, None)
            for _ in range(2):
                event = workflow.evaluate(workflow.generate(event, None), None)
                route = next_after_score(event)
                if route == "Notify":
                    break
                state = STATES[route]
                event[state["ResultPath"][2:]] = state["Result"]
                if state["Next"] == "Notify":
                    break
                self.assertEqual(state["Next"], "RunSupervisor")
            result = workflow.notify(event, None)
            self.assertEqual(supervisor.call_count, len(scores))
            self.assertEqual(expand.call_count, len(scores) - 1)
            if len(scores) == 2:
                self.assertIn(new["summary"], supervisor.call_args.args[1])
            self.assertEqual(aws.send_email.call_count, int(channel == "digest"))
            return result

    def test_boundary_delivers_immediately(self):
        self.assertEqual(self.simulate([0.7], "api")["status"], "ready")

    def test_recovered_answer_delivers(self):
        self.assertEqual(self.simulate([0.69, 0.85], "digest")["status"], "ready")

    def test_second_low_score_flags_review(self):
        self.assertEqual(self.simulate([0.4, 0.69], "api")["status"], "review_required")

    def test_poll_sync_until_current_job_completes(self):
        aws = MagicMock()
        aws.start_ingestion_job.return_value = {"ingestionJob": {"status": "STARTING", "ingestionJobId": "job"}}
        aws.get_ingestion_job.return_value = {"ingestionJob": {"status": "COMPLETE", "ingestionJobId": "job"}}
        with patch.dict(os.environ, BEDROCK_KB_ID="kb", DATA_SOURCE_ID="ds"), patch.object(workflow, "client", return_value=aws):
            state = workflow.sync({"run_id": "demo"}, None)
            self.assertEqual(workflow.sync(state, None)["sync_status"], "COMPLETE")
            aws.start_ingestion_job.assert_called_once()
            aws.get_ingestion_job.assert_called_once_with(knowledgeBaseId="kb", dataSourceId="ds", ingestionJobId="job")
