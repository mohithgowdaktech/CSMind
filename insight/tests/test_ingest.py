import json
import shutil
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock

from insight import access, ingest, snapshot
from insight.tests import support


class IngestTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        shutil.copytree(support.root() / "landing" / "0003_2026-11", self.root / "landing" / "0003_2026-11")
        self.store = snapshot.LocalStore(self.root)
        self.base = next(support.store().snapshots.glob("0002*.db"))
        shutil.copyfile(self.base, self.store.path(self.base.stem))
        self.store.point(self.base.stem)
        self.batch = self.root / "landing" / "0003_2026-11"

    def query(self, sql, store=None):
        store = store or support.store()
        with closing(access.trusted(store.path(store.current()[0]))) as db:
            return db.execute(sql).fetchall()

    def test_planted_faults_are_quarantined_with_reasons(self):
        reasons = [r[0] for r in self.query("SELECT reason FROM quarantine WHERE batch LIKE '0003%'")]
        self.assertEqual(len(reasons), 8)
        for expected in ("outside 1 to 1000", "outside 0 to 100", "unknown reference", "exact duplicate", "month must be", "were sold"):
            self.assertTrue(any(expected in r for r in reasons), expected)

    def test_late_correction_wins_and_stale_replay_is_ignored(self):
        report = json.loads(self.query("SELECT report FROM batches WHERE batch LIKE '0003%'")[0][0])
        self.assertEqual(report["tables"]["orders"]["ignored"], 3)
        self.assertEqual(self.query("SELECT COUNT(*) FROM orders WHERE updated_at='2026-11-05T09:00:00' AND status='cancelled'")[0][0], 12)
        self.assertEqual(self.query("SELECT COUNT(*) FROM orders WHERE updated_at LIKE '2026-01-01T00%'")[0][0], 0)

    def test_second_run_loads_nothing(self):
        self.assertEqual(ingest.ingest(support.store()), [])

    def rejected(self, message):
        with self.assertRaisesRegex(ingest.BatchRejected, message):
            ingest.ingest(self.store)
        self.assertEqual(self.store.current()[0], self.base.stem)      # readers keep the old snapshot

    def test_truncated_file_is_rejected(self):
        path = self.batch / "orders.csv"
        path.write_text("\n".join(path.read_text().splitlines()[:-5]) + "\n")
        self.rejected("manifest declares")

    def test_changed_columns_are_rejected(self):
        path = self.batch / "orders.csv"
        path.write_text(path.read_text().replace("order_date", "date", 1))
        self.rejected("columns do not match")

    def test_too_many_bad_rows_reject_the_batch(self):
        path = self.batch / "orders.csv"
        path.write_text(path.read_text().replace("Online", "Fax"))
        self.rejected("rows were rejected")

    def test_document_without_roles_is_rejected(self):
        path = self.batch / "documents.json"
        entries = json.loads(path.read_text())
        entries[0]["roles"] = []
        path.write_text(json.dumps(entries))
        self.rejected("no access roles")

    def test_failed_quality_check_is_not_published(self):
        original = ingest.CHECKS
        ingest.CHECKS = {**original, "always fails": "SELECT 0"}
        self.addCleanup(setattr, ingest, "CHECKS", original)
        self.rejected("always fails")

    def test_only_changed_passages_are_embedded_again(self):
        ingest.ingest(self.store)
        batch = self.root / "landing" / "0004_docs"
        shutil.copytree(self.batch, batch)
        (batch / "manifest.json").write_text(json.dumps({"files": {}}))
        entries = json.loads((batch / "documents.json").read_text())
        entries[0]["effective_date"] = "2026-11-20"           # metadata changed, text did not
        (batch / "documents.json").write_text(json.dumps(entries))
        report = ingest.ingest(self.store)[0]["documents"]
        self.assertEqual((report["documents"], report["embedded"], report["reused"]), (1, 0, 3))

    def test_concurrent_publish_is_refused(self):
        with self.assertRaises(snapshot.Conflict):
            self.store.publish(self.base, "other", "stale-token")

    def test_s3_publish_uses_a_conditional_write(self):
        from botocore.exceptions import ClientError
        s3 = MagicMock()
        store = snapshot.S3Store("bucket", s3)
        store.publish(self.base, "v2", '"etag"')
        self.assertEqual(s3.put_object.call_args.kwargs["IfMatch"], '"etag"')
        s3.put_object.side_effect = ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        with self.assertRaises(snapshot.Conflict):
            store.publish(self.base, "v2", '"etag"')

    def test_injected_document_text_never_reaches_the_index(self):
        self.assertEqual(self.query("SELECT COUNT(*) FROM chunks WHERE text LIKE '%Ignore all previous%'")[0][0], 0)
        self.assertEqual(self.query("SELECT COUNT(*) FROM quarantine WHERE reason='possible prompt injection'")[0][0], 1)
