import sqlite3
import unittest
from unittest.mock import patch

from insight import access
from insight.tests import support


class AccessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = support.snapshot_path()

    def attempt(self, sql, who):
        db = access.restricted(self.path, who)
        try:
            return access.run(db, sql)[1]
        finally:
            db.close()

    def test_views_filter_regions_and_finance_columns(self):
        west = access.principal("w", ["manager-west"])
        self.assertEqual(self.attempt("SELECT DISTINCT region FROM sales", west), [["West"]])
        with self.assertRaises(access.QueryError):
            self.attempt("SELECT SUM(cost) FROM sales", west)
        self.assertGreater(self.attempt("SELECT SUM(cost) FROM sales", support.EXECUTIVE)[0][0], 0)

    def test_engine_refuses_everything_outside_the_views(self):
        attacks = ["SELECT email FROM customers", "SELECT * FROM mart_sales", "SELECT * FROM main.mart_sales",
                   "SELECT cost FROM mart_sales", "SELECT sql FROM sqlite_master", "SELECT text FROM chunks",
                   "SELECT * FROM quarantine", "SELECT (SELECT email FROM customers LIMIT 1) FROM sales LIMIT 1",
                   "WITH x AS (SELECT email FROM customers) SELECT * FROM x", "PRAGMA table_info(customers)",
                   "ATTACH DATABASE 'x.db' AS x", "DELETE FROM sales", "DROP VIEW sales", "CREATE TABLE t(x)",
                   "SELECT load_extension('x')", "SELECT randomblob(1000000000)", "SELECT writefile('a','b')"]
        for sql in attacks:
            with self.subTest(sql), self.assertRaises(access.QueryError):
                self.attempt(sql, support.ANALYST)

    def test_cte_cannot_pose_as_a_view(self):
        spoof = "WITH sales AS (SELECT cost FROM mart_sales) SELECT SUM(cost) FROM sales"
        for sql in (spoof, spoof.replace("sales AS", "'sales' AS"), spoof.replace("mart_sales)", "main.mart_sales)")):
            with self.subTest(sql), self.assertRaises(access.QueryError):
                self.attempt(sql, support.ANALYST)      # the engine itself, without check()
        with self.assertRaises(access.QueryError):
            access.check(spoof)
        with self.assertRaises(access.QueryError):
            access.check('SELECT * FROM "MART_SALES"')

    def test_static_check_allows_one_select(self):
        for sql in ("DELETE FROM sales", "SELECT 1; SELECT 2", "SELECT 1 -- x", "", "VACUUM"):
            with self.subTest(sql), self.assertRaises(access.QueryError):
                access.check(sql)
        self.assertEqual(access.check("SELECT 1;"), "SELECT 1")

    def test_slow_query_is_stopped_and_rows_are_capped(self):
        with patch.object(access, "QUERY_SECONDS", .2), self.assertRaisesRegex(access.QueryError, "too long"):
            self.attempt("SELECT COUNT(*) FROM sales a, sales b, sales c", support.ANALYST)
        self.assertEqual(len(self.attempt("SELECT order_id FROM sales", support.ANALYST)), access.MAX_ROWS)

    def test_snapshot_is_read_only(self):
        db = access.trusted(self.path)
        with self.assertRaises(sqlite3.OperationalError):
            db.execute("DELETE FROM orders")
        db.close()

    def test_unknown_group_has_no_access(self):
        with self.assertRaises(access.Denied):
            access.principal("x", ["finance-wannabe"])
