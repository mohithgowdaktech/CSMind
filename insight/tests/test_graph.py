import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services import reasoning
from insight import access, graph, service, state, writer
from insight.tests import support

PLAN = {"metrics": [{"metrics": ["revenue"], "dimensions": [], "filters": {"region": ["West"], "category": ["Electronics"]},
                     "start": "2026-07-01", "end": "2026-09-30", "compare": "previous_year"}], "documents": [], "sql": [], "clarification": None}
USAGE = {"inputTokens": 10, "outputTokens": 5}


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.memory = state.LocalState(Path(tempfile.mkdtemp()) / "state.db")

    def ask(self, question="Why did West electronics fall?", replies=(), who=support.EXECUTIVE, thread="t"):
        """Run the graph with a scripted model. Returns (result, calls)."""
        calls, script = [], list(replies)

        def reason(instruction, data, limit, *, json_object=False):
            calls.append((instruction, data))
            reply = script.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return (json.dumps(reply) if isinstance(reply, dict) else reply), USAGE
        path = support.snapshot_path()
        with patch.object(reasoning, "reason", reason), patch.object(graph.time, "sleep"):
            return service.ask(question, thread, who, path, "test", self.memory, llm=bool(replies)), calls

    def test_model_plans_and_writes(self):
        good = "Revenue fell 21.3% to $63,218 [M1]."
        result, calls = self.ask(replies=[PLAN, good])
        self.assertEqual((result["status"], result["answer"], result["mode"]), ("answered", good, {"planner": "model", "writer": "model"}))
        self.assertEqual(result["tokens"], {"input": 20, "output": 10})

    def test_plan_shapes_a_real_model_sends_are_accepted(self):
        for shape in ({"sql": None}, {"sql": {}, "documents": None}, {"metrics": PLAN["metrics"][0]}):
            with self.subTest(shape):
                result, _ = self.ask(replies=[{**PLAN, **shape}, "Revenue was $63,218 [M1]."])
                self.assertEqual(result["mode"]["planner"], "model")

    def test_another_company_is_never_given_our_figures(self):
        ours = {**PLAN, "metrics": [{**PLAN["metrics"][0], "filters": {}}]}
        cases = {"planner says so": [{"metrics": [], "documents": [], "sql": [], "outside": "SAP"}],
                 "planner misses it": [ours, "SAP\u2019s Q3 2026 revenue was $1.31 million [M1]."],
                 "possessive in lower case": [ours, "Revenue for sap's third quarter was $1.31 million [M1]."]}
        for name, replies in cases.items():
            with self.subTest(name):
                result, _ = self.ask("what was sap last q3 quarter results", replies=replies)
                self.assertEqual(result["status"], "out_of_scope")
                self.assertNotIn("$", result["answer"])

    def test_rules_refuse_another_company(self):
        for question in ("What was Apple's revenue in Q3 2026?", "How did sales at Woolworths change?", "What was SAP revenue in Q3 2026?"):
            with self.subTest(question):
                self.assertEqual(self.ask(question)[0]["status"], "out_of_scope")

    def test_our_own_names_are_not_strangers(self):
        inside = {**PLAN, "outside": "Voltaic"}
        result, calls = self.ask("How did Voltaic do?", replies=[inside, PLAN, "Harbour & Pine's West Electronics revenue was $63,218 in Q3 2026 [M1]."])
        self.assertIn("in the catalogue", calls[1][1]["fix_this_error"])
        self.assertEqual((result["status"], result["mode"]["writer"]), ("answered", "model"))

    def test_status_comes_from_the_final_draft(self):
        plan = {"metrics": [], "documents": ["staff numbers in stores"], "sql": [], "clarification": None}
        with patch.object(writer, "template", return_value=writer.NO_ANSWER):
            result, _ = self.ask("How many staff?", replies=[plan, "There are 900 staff.", "There are 900 staff."])
        self.assertEqual((result["answer"], result["status"]), (writer.NO_ANSWER, "no_evidence"))

    def test_invalid_plan_is_repaired_once_with_the_error(self):
        bad = {**PLAN, "metrics": [{**PLAN["metrics"][0], "metrics": ["sales_total"]}]}
        result, calls = self.ask(replies=[bad, PLAN, "Revenue was $63,218 [M1]."])
        self.assertIn("metrics", calls[1][1]["fix_this_error"])
        self.assertEqual(result["mode"]["planner"], "model")

    def test_invented_number_is_sent_back_then_replaced(self):
        lie = "Revenue fell 48% to $12,000 [M1]."
        result, calls = self.ask(replies=[PLAN, lie, lie])
        self.assertIn("48", str(calls[2][1]["fix_these_problems"]))
        self.assertEqual(result["mode"]["writer"], "template")
        self.assertIn("$63,218", result["answer"])
        self.assertNotIn("48%", result["answer"])

    def test_provider_outage_falls_back_to_rules(self):
        result, calls = self.ask("What was revenue in Q3 2026?", replies=[reasoning.ProviderBusy()] * 6)
        self.assertEqual((len(calls), result["status"], result["mode"]), (6, "answered", {"planner": "rules", "writer": "template"}))

    def test_slow_model_cannot_exceed_the_budget(self):
        context = graph.Context(who=support.ANALYST, path=None, run_id="x", deadline=time.monotonic() + 3.3, llm=True)
        with patch.object(reasoning, "reason", lambda *a, **k: time.sleep(4)), self.assertRaisesRegex(graph.ModelUnavailable, "timed out"):
            graph.ask_model(context, "", {}, 1)

    def test_generated_sql_runs_inside_the_same_access_limits(self):
        def plan(sql):
            return {"metrics": [], "documents": [], "sql": [{"purpose": "custom", "sql": sql}], "clarification": None}
        result, _ = self.ask(replies=[plan("SELECT region, COUNT(DISTINCT store) n FROM sales GROUP BY 1"), "West has 3 stores [S1]."], who=support.WEST)
        self.assertEqual(result["evidence"][0]["data"]["rows"], [["West", 3]])
        stolen = plan("SELECT SUM(cost) FROM sales")
        result, calls = self.ask(replies=[stolen, stolen], who=support.ANALYST)
        self.assertEqual(result["evidence"][0]["status"], "failed")
        self.assertTrue(calls[1][1]["previous_plan_failed"])       # one replan, then stop
        self.assertEqual(len(calls), 2)

    def test_model_cannot_widen_access(self):
        north = {**PLAN, "metrics": [{**PLAN["metrics"][0], "filters": {"region": ["North"]}}]}
        result, _ = self.ask("revenue?", replies=[north], who=support.WEST)
        self.assertEqual(result["status"], "denied")

    def test_question_about_another_region_never_reaches_the_model(self):
        result, calls = self.ask("How is Sydney doing on revenue?", replies=["unused"], who=support.WEST)
        self.assertEqual((result["status"], calls), ("denied", []))

    def test_identity_is_not_sent_to_the_model(self):
        _, calls = self.ask(replies=[PLAN, "Revenue was $63,218 [M1]."])
        self.assertNotIn(support.EXECUTIVE.user, json.dumps(calls, default=str))

    def test_one_failed_source_leaves_a_partial_answer(self):
        with patch.object(graph.retrieval, "search", side_effect=sqlite3.OperationalError("disk I/O")) as search:
            result, _ = self.ask("Why did West electronics revenue fall in Q3 2026?")
        self.assertEqual((search.call_count, result["status"]), (6, "partial"))
        self.assertIn("did not respond", result["answer"])

    def test_second_hop_finds_the_cause_that_the_data_points_to(self):
        result, _ = self.ask("Why did West electronics revenue fall in Q3 2026?")
        hop = next(s for s in result["trace"] if s["step"] == "Investigator")
        self.assertIn("Voltaic Soundbar West", hop["task"])
        self.assertIn("customs", result["answer"])

    def test_memory_is_private_to_the_user(self):
        self.ask("What was revenue in Q3 2026 for West?")
        own, _ = self.ask("What about the North?")
        other, _ = self.ask("What about the North?", who=support.ANALYST)
        self.assertEqual(own["evidence"][0]["data"]["filters"], {"region": ["North"]})
        self.assertFalse([e for e in other["evidence"] if e["kind"] == "metric"])

    def test_unexpected_error_is_audited(self):
        with patch.object(graph, "run", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            self.ask()
        self.assertEqual(self.memory.audit()[0]["status"], "error")

    def test_no_answer_without_an_audit_record(self):
        with patch.object(self.memory, "append", side_effect=OSError), self.assertRaises(OSError):
            self.ask("What was revenue in Q3 2026?")


class VerifierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        memory = state.LocalState(Path(tempfile.mkdtemp()) / "state.db")
        cls.evidence = service.ask("Why did West electronics revenue fall in Q3 2026?", "v", support.EXECUTIVE, support.snapshot_path(), "test", memory, llm=False)["evidence"]

    def test_accepts_rounding_and_rejects_the_rest(self):
        delay = next(e["id"] for e in self.evidence if e["kind"] == "document" and "31 August" in e["data"]["text"])
        for good in ("Revenue fell 21% to $63.2K [M1].", "Revenue fell by $17,150 [M1].", f"Shipments were held until 31 August 2026 [{delay}]."):
            with self.subTest(good):
                self.assertEqual(writer.verify(good, self.evidence), [])
        for bad, reason in {"Revenue fell 35% [M1].": "35", "Revenue was $63,218.": "cites no evidence", "Revenue was $63,218 [M9].": "does not exist",
                            "Revenue rose 21.3% to $63,218 [M1].": "contains no rise", "Revenue fell 21.3% [M1]. It cost 5,000 jobs.": "5,000"}.items():
            with self.subTest(bad):
                self.assertIn(reason, " ".join(writer.verify(bad, self.evidence)))


class StateTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "state.db"
        self.state = state.LocalState(self.path)
        for n in range(3):
            self.state.append("u", {"n": n})

    def tamper(self, sql):
        with sqlite3.connect(self.path) as db:
            db.execute(sql)
        db.close()
        return self.state.verify()["u"]

    def test_chain_detects_tampering(self):
        self.assertTrue(self.state.verify()["u"])
        self.assertFalse(self.tamper("""UPDATE audit SET record='{"n": 9}' WHERE id=2"""))

    def test_chain_detects_deletion_of_middle_and_newest(self):
        self.assertFalse(self.tamper("DELETE FROM audit WHERE id=3"))

    def test_dynamo_append_retries_when_the_chain_moved(self):
        class Cancelled(Exception):
            pass

        class Table:
            exceptions = type("E", (), {"TransactionCanceledException": Cancelled})
            writes = 0

            def get_item(self, **_):
                return {"Item": {"hash": {"S": f"h{self.writes}"}, "seq": {"N": str(self.writes)}}} if self.writes else {}

            def transact_write_items(self, TransactItems):
                self.writes += 1
                self.items = TransactItems
                if self.writes == 1:
                    raise Cancelled
        table = Table()
        with patch.dict("os.environ", INSIGHT_MEMORY_TABLE="m", INSIGHT_AUDIT_TABLE="a"), patch.object(state.time, "sleep"):
            state.DynamoState(table).append("u", {"n": 1})
        self.assertEqual(table.items[0]["Put"]["Item"]["previous"]["S"], "h1")
        self.assertEqual(table.items[1]["Put"]["ExpressionAttributeValues"], {":h": {"S": "h1"}})
