import unittest
from contextlib import closing
from datetime import date

from pydantic import ValidationError

from insight import access, planner, retrieval, semantic
from insight.tests import support


class SemanticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = support.snapshot_path()

    def run_query(self, who=support.EXECUTIVE, **fields):
        query = semantic.MetricQuery(**{"start": "2026-07-01", "end": "2026-09-30", **fields})
        with closing(access.restricted(self.path, who)) as db:
            return semantic.execute(db, query, who, semantic.catalogue(self.path, who))

    def test_comparison_windows(self):
        window = semantic.comparison_window
        self.assertEqual(window(date(2026, 7, 1), date(2026, 9, 30), "previous_period"), (date(2026, 4, 1), date(2026, 6, 30)))
        self.assertEqual(window(date(2025, 2, 1), date(2025, 2, 28), "previous_year"), (date(2024, 2, 1), date(2024, 2, 29)))
        self.assertEqual(window(date(2026, 1, 10), date(2026, 1, 19), "previous_period"), (date(2025, 12, 31), date(2026, 1, 9)))

    def test_incomplete_period_compares_like_with_like(self):
        result = self.run_query(metrics=["revenue"], start="2026-10-01", end="2026-12-31", compare="previous_year")
        self.assertEqual(result["period"], ["2026-10-01", "2026-11-30"])
        self.assertEqual(result["previous_period"], ["2025-10-01", "2025-11-30"])
        self.assertIn("incomplete", result["notes"][0])

    def test_group_changes_add_up_to_the_total(self):
        parts = self.run_query(metrics=["revenue"], dimensions=["region"], compare="previous_year")
        whole = self.run_query(metrics=["revenue"], compare="previous_year")
        self.assertAlmostEqual(sum(r["revenue_change"] for r in parts["rows"]), whole["rows"][0]["revenue_change"], 2)

    def test_largest_change_leads_with_the_overall_direction(self):
        rows = self.run_query(metrics=["gross_margin"], dimensions=["region"], filters={"category": ["Home"]},
                              start="2026-10-01", end="2026-10-31", compare="previous_year", sort="largest_change")["rows"]
        self.assertEqual(rows[0]["gross_margin_change"], min(r["gross_margin_change"] for r in rows))

    def test_a_cut_ranking_says_so(self):
        result = self.run_query(metrics=["revenue"], dimensions=["region"], limit=1)
        self.assertEqual(result["ranking"], "All 4 groups were ranked by revenue, highest first. The top 1 are listed.")

    def test_bad_requests_are_rejected_before_sql(self):
        for fields in (dict(metrics=["profit"]), dict(metrics=["out_of_stock_rate"], dimensions=["segment"]),
                       dict(metrics=["revenue"], start="2026-09-30", end="2026-07-01"), dict(metrics=["revenue"], drop="x"),
                       dict(metrics=["revenue"], filters={"region; DROP": ["x"]})):
            with self.subTest(fields), self.assertRaises(ValidationError):
                semantic.MetricQuery(**{"start": "2026-07-01", "end": "2026-09-30", **fields})
        with self.assertRaisesRegex(access.QueryError, "Unknown product"):
            self.run_query(metrics=["revenue"], filters={"product": ["' OR 1=1 --"]})

    def test_finance_and_region_limits(self):
        with self.assertRaisesRegex(access.Denied, "Gross margin"):
            self.run_query(support.ANALYST, metrics=["gross_margin"])
        with self.assertRaisesRegex(access.Denied, "covers West"):
            self.run_query(support.WEST, metrics=["revenue"], filters={"region": ["North"]})
        everyone, west = self.run_query(metrics=["revenue"], filters={"region": ["West"]}), self.run_query(support.WEST, metrics=["revenue"])
        self.assertEqual(everyone["rows"], west["rows"])

    def test_scope_names_places_outside_access(self):
        self.assertEqual(semantic.scope(self.path, support.WEST, "Is Sydney ahead of Perth?"), (["Sydney"], ["Perth"]))
        self.assertEqual(semantic.scope(self.path, support.ANALYST, "Sydney"), ([], []))


class RetrievalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = support.snapshot_path()

    def found(self, query, who, **options):
        return {h["doc_id"] for h in retrieval.search(self.path, query, who, limit=20, **options)}

    def test_access_is_applied_in_every_mode(self):
        for mode in retrieval.MODES:
            with self.subTest(mode):
                self.assertNotIn("voltaic-agreement", self.found("Voltaic late delivery credits", support.ANALYST, mode=mode))
                self.assertIn("voltaic-agreement", self.found("Voltaic late delivery credits", support.EXECUTIVE, mode=mode))
                self.assertFalse({d for d in self.found("region business review", support.WEST, mode=mode) if d.startswith(("qbr-north", "qbr-east", "qbr-south"))})

    def test_superseded_policy_is_hidden_unless_asked_for(self):
        self.assertNotIn("returns-policy-2025", self.found("return window days", support.ANALYST))
        self.assertIn("returns-policy-2025", self.found("return window days", support.ANALYST, superseded=True))

    def test_search_syntax_is_not_interpreted(self):
        for query in ('") OR 1=1 --', "NEAR(a b)", "title:secret*", "???"):
            retrieval.search(self.path, query, support.ANALYST)

    def test_unrelated_question_finds_nothing(self):
        self.assertEqual(self.found("capital of France", support.EXECUTIVE), set())


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.known = semantic.catalogue(support.snapshot_path(), support.EXECUTIVE)

    def plan(self, question, history=()):
        return planner.rules(question, self.known, support.EXECUTIVE, history)

    def test_periods(self):
        for text, expected in {"q3 2026": ("2026-07-01", "2026-09-30"), "2025-q4": ("2025-10-01", "2025-12-31"), "in october 2026": ("2026-10-01", "2026-10-31"),
                               "since may 2026": ("2026-05-01", "2026-11-30"), "last quarter": ("2026-07-01", "2026-09-30"), "in 2025": ("2025-01-01", "2025-12-31"),
                               "last 3 months": ("2026-09-01", "2026-11-30"), "january to march 2026": ("2026-01-01", "2026-03-31")}.items():
            with self.subTest(text):
                self.assertEqual(tuple(d.isoformat() for d in planner.period(text, self.known)[:2]), expected)

    def test_follow_up_keeps_the_metric_and_period(self):
        first = self.plan("What was the return rate in West in Q2 2026?")
        second = self.plan("What about the North?", [{"question": "", "plan": first.model_dump(mode="json")}]).metrics[0]
        self.assertEqual((second.metrics, second.filters, second.start), (["return_rate"], {"region": ["North"]}, date(2026, 4, 1)))

    def test_strangers_are_names_the_business_does_not_use(self):
        known = {"beach", "sandal", "west", "voltaic"}
        self.assertEqual(planner.strangers("Did Beach Sandals in the West beat Apple's? TF-26B, Q3", known), ["Apple"])

    def test_model_output_must_match_the_schema(self):
        for text in ("no json", '{"metrics": [{"metrics": ["profit"]}]}', '{"tool": "shell"}'):
            with self.subTest(text), self.assertRaises(planner.PlanError):
                planner.parse(text)
        with self.assertRaises(planner.PlanError):
            planner.usable(planner.parse('{"sql": [{"purpose": "x", "sql": "DELETE FROM sales"}]}'), {"values": {}})
