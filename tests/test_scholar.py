import os
import unittest
from email.message import Message
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from app.services.fulltext import safe_pdf
from lambdas import scholar


class ScholarCheck(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.db.exceptions.ConditionalCheckFailedException = type("SlotBusy", (Exception,), {})
        self.ssm = MagicMock()
        self.ssm.get_parameter.return_value = {"Parameter": {"Value": "test-only"}}
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, SLOT_TABLE="sessions", SCHOLAR_KEY_PARAMETER="/test").start()
        patch.object(scholar, "client", side_effect={"dynamodb":self.db, "ssm":self.ssm}.__getitem__).start()

    def test_no_matches_is_completed_check(self):
        with patch.object(scholar.sources, "semantic", return_value=[]) as search:
            response = scholar.handler({"query":"facial recognition"}, None)["scholar"]
        search.assert_called_once_with("facial recognition", "test-only")
        self.assertEqual((response["status"], response["count"]), ("checked", 0))

    def test_throttle_returns_wait_then_requires_decision(self):
        headers = Message()
        headers["Retry-After"] = "7"
        with patch.object(scholar.sources, "semantic", side_effect=HTTPError("",429,"limit",headers,None)):
            first = scholar.check({"query":"attention"})
            last = scholar.check({"query":"attention", "scholar":{"attempt":2}})
        self.assertEqual((first["status"], first["delay"]), ("retry", 7))
        self.assertEqual(last["status"], "unavailable")
        self.assertEqual(self.db.update_item.call_count, 4)

    def test_pdf_host_restriction(self):
        self.assertTrue(safe_pdf("https://arxiv.org/pdf/2307.14637"))
        self.assertFalse(safe_pdf("https://arxiv.org.example.org/paper.pdf"))
