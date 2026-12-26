import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from insight import api, auth, state
from insight.tests import support


class ApiTest(unittest.TestCase):
    def setUp(self):
        memory = state.LocalState(Path(tempfile.mkdtemp()) / "state.db")
        path = support.snapshot_path()
        for change in (patch.object(api, "active", return_value=(path, "test")), patch.object(api.state, "state", return_value=memory),
                       patch.dict("os.environ", INSIGHT_AUTH="dev", INSIGHT_PLANNER="rules")):
            change.start()
            self.addCleanup(change.stop)
        self.client = TestClient(api.app, raise_server_exceptions=False)

    def get(self, path, role="executive"):
        return self.client.get(path, headers={"x-demo-role": role})

    def ask(self, role="executive", **body):
        return self.client.post("/v1/ask", json=body, headers={"x-demo-role": role})

    def test_answer_has_evidence_and_safe_headers(self):
        response = self.ask(question="What was revenue in Q3 2026?")
        self.assertEqual((response.status_code, response.json()["status"]), (200, "answered"))
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])

    def test_input_limits(self):
        for body in (dict(question=""), dict(question="x" * 501), dict(question="hidden\u200btext"), dict(question="revenue?", regions=["North"]),
                     dict(question="revenue?", thread_id="../x")):
            with self.subTest(body):
                self.assertEqual(self.ask(**body).status_code, 422)

    def test_overview_respects_role(self):
        self.assertIn("gross_margin", self.get("/v1/overview").json()["headline"]["metrics"])
        analyst = self.get("/v1/overview", "analyst")
        self.assertNotIn("gross_margin", analyst.json()["headline"]["metrics"])
        self.assertNotIn("cost", {m["name"] for m in self.get("/v1/me", "analyst").json()["metrics"]})
        self.assertEqual(self.get("/v1/overview", "manager-west").json()["breakdown"]["dimensions"], ["store"])

    def test_audit_is_for_auditors(self):
        self.ask(question="What was revenue in Q3 2026?")
        self.assertEqual(self.get("/v1/audit").status_code, 403)
        body = self.get("/v1/audit", "auditor").json()
        self.assertEqual(body["entries"][0]["question"], "What was revenue in Q3 2026?")
        self.assertTrue(all(body["chains"].values()))

    def test_data_page_omits_rejected_records(self):
        self.assertNotIn("record", self.get("/v1/data").json()["rejected"][0])

    def test_unknown_role_and_errors(self):
        self.assertEqual(self.get("/v1/me", "root").status_code, 403)
        with patch.object(api.service, "ask", side_effect=RuntimeError("secret detail")):
            response = self.ask(question="revenue?")
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("secret", response.text)

    def test_development_sign_in_is_refused_on_lambda(self):
        with patch.dict("os.environ", AWS_LAMBDA_FUNCTION_NAME="x"):
            self.assertEqual(self.get("/v1/me").status_code, 503)
            self.assertEqual(self.get("/config").json()["auth"], "cognito")


class CognitoTest(unittest.TestCase):
    def setUp(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        keys = MagicMock()
        keys.get_signing_key_from_jwt.return_value.key = self.key.public_key()
        for change in (patch("app.jobs.key_set", return_value=keys), patch.dict("os.environ", INSIGHT_AUTH="", COGNITO_USER_POOL_ID="pool", COGNITO_CLIENT_ID="client", AWS_REGION="ap-southeast-2")):
            change.start()
            self.addCleanup(change.stop)

    def status(self, key=None, **claims):
        base = {"sub": "s", "aud": "client", "iss": "https://cognito-idp.ap-southeast-2.amazonaws.com/pool", "exp": 4102444800, "token_use": "id", "cognito:groups": ["manager-west"]}
        token = jwt.encode({**base, **claims}, key or self.key, algorithm="RS256")
        request = MagicMock(headers={"authorization": f"Bearer {token}", "x-demo-role": "executive"})
        try:
            return auth.current(request)
        except auth.HTTPException as exc:
            return exc.status_code

    def test_groups_decide_access_and_demo_header_is_ignored(self):
        who = self.status()
        self.assertEqual((who.role, who.regions, who.finance), ("manager", ("West",), False))

    def test_bad_tokens(self):
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.assertEqual([self.status(exp=1), self.status(aud="x"), self.status(iss="x"), self.status(token_use="access"), self.status(key=other), self.status(**{"cognito:groups": []})],
                         [401, 401, 401, 401, 401, 403])
