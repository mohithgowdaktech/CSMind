"""Batch and incremental loading with validation, quarantine and publish gates.

Each landing batch is applied to a copy of the current snapshot:

    verify manifest -> validate rows -> upsert -> index documents
    -> rebuild marts -> quality checks -> publish

Bad rows go to ``quarantine`` with a reason. A batch with too many of them, a
missing file or a failed quality check is abandoned, and readers keep the
previous snapshot.
"""
import csv
import hashlib
import json
import re
import shutil
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timezone
from tempfile import TemporaryDirectory
from pathlib import Path

from app.services import guard, observability
from insight import models
from insight.synthetic import HEADERS

MAX_REJECTED = 0.02
SCHEMA = """
CREATE TABLE stores(store_id TEXT PRIMARY KEY, store_name TEXT NOT NULL, region TEXT NOT NULL);
CREATE TABLE products(product_id TEXT PRIMARY KEY, product_name TEXT NOT NULL, category TEXT NOT NULL,
  supplier TEXT NOT NULL, list_price REAL NOT NULL, unit_cost REAL NOT NULL);
CREATE TABLE customers(customer_id TEXT PRIMARY KEY, segment TEXT NOT NULL, email TEXT);
CREATE TABLE orders(order_id TEXT PRIMARY KEY, order_date TEXT NOT NULL, store_id TEXT NOT NULL REFERENCES stores,
  channel TEXT NOT NULL, customer_id TEXT NOT NULL REFERENCES customers, status TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE order_lines(order_id TEXT NOT NULL REFERENCES orders, line_no INT NOT NULL, product_id TEXT NOT NULL REFERENCES products,
  quantity INT NOT NULL CHECK(quantity > 0), unit_price REAL NOT NULL, discount_pct REAL NOT NULL, PRIMARY KEY(order_id, line_no));
CREATE TABLE returns(return_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, line_no INT NOT NULL, return_date TEXT NOT NULL,
  quantity INT NOT NULL, reason TEXT NOT NULL, FOREIGN KEY(order_id, line_no) REFERENCES order_lines);
CREATE TABLE stock(week_start TEXT, store_id TEXT REFERENCES stores, product_id TEXT REFERENCES products, on_hand INT NOT NULL,
  days_out_of_stock INT NOT NULL, PRIMARY KEY(week_start, store_id, product_id));
CREATE TABLE targets(month TEXT, region TEXT, category TEXT, revenue_target REAL NOT NULL, PRIMARY KEY(month, region, category));
CREATE TABLE documents(doc_id TEXT PRIMARY KEY, title TEXT NOT NULL, type TEXT NOT NULL, region TEXT NOT NULL,
  effective_date TEXT NOT NULL, superseded INT NOT NULL, roles TEXT NOT NULL, content_hash TEXT NOT NULL);
CREATE TABLE chunks(chunk_id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents ON DELETE CASCADE, position INT NOT NULL,
  section TEXT NOT NULL, page INT NOT NULL, text TEXT NOT NULL, vector_key TEXT NOT NULL, vector BLOB NOT NULL);
CREATE VIRTUAL TABLE chunk_text USING fts5(title, section, text, tokenize='porter unicode61');
CREATE TABLE batches(batch TEXT PRIMARY KEY, content_hash TEXT NOT NULL, loaded_at TEXT NOT NULL, report TEXT NOT NULL);
CREATE TABLE quarantine(batch TEXT, source TEXT, row_number INT, reason TEXT, record TEXT);
"""
MARTS = """
DROP TABLE IF EXISTS mart_sales; DROP TABLE IF EXISTS mart_returns; DROP TABLE IF EXISTS mart_stock; DROP TABLE IF EXISTS mart_targets;
CREATE TABLE mart_sales AS SELECT o.order_date AS date, substr(o.order_date,1,7) AS month, {quarter_o} AS quarter, s.region, s.store_name AS store,
  o.channel, c.segment, p.product_name AS product, p.category, p.supplier, o.order_id, l.quantity,
  l.quantity*l.unit_price AS gross_revenue, l.quantity*l.unit_price*(1-l.discount_pct/100.0) AS revenue,
  l.quantity*p.unit_cost AS cost, COALESCE(r.quantity,0) AS returned_units
FROM order_lines l JOIN orders o USING(order_id) JOIN stores s USING(store_id) JOIN customers c USING(customer_id) JOIN products p USING(product_id)
LEFT JOIN (SELECT order_id, line_no, SUM(quantity) AS quantity FROM returns GROUP BY 1,2) r USING(order_id, line_no)
WHERE o.status='completed';
CREATE TABLE mart_returns AS SELECT r.return_date AS date, substr(r.return_date,1,7) AS month, {quarter_r} AS quarter, s.region, s.store_name AS store,
  o.channel, c.segment, p.product_name AS product, p.category, p.supplier, r.reason AS return_reason, r.quantity,
  r.quantity*l.unit_price*(1-l.discount_pct/100.0) AS refund
FROM returns r JOIN order_lines l USING(order_id, line_no) JOIN orders o USING(order_id) JOIN stores s USING(store_id)
  JOIN customers c USING(customer_id) JOIN products p USING(product_id) WHERE o.status='completed';
CREATE TABLE mart_stock AS SELECT k.week_start AS date, substr(k.week_start,1,7) AS month, {quarter_k} AS quarter, s.region, s.store_name AS store,
  p.product_name AS product, p.category, p.supplier, k.on_hand, k.days_out_of_stock
FROM stock k JOIN stores s USING(store_id) JOIN products p USING(product_id);
CREATE TABLE mart_targets AS SELECT month||'-01' AS date, month, {quarter_t} AS quarter, region, category, revenue_target FROM targets;
CREATE INDEX sales_date ON mart_sales(date); CREATE INDEX returns_date ON mart_returns(date); CREATE INDEX stock_date ON mart_stock(date);
"""
for _alias, _column in (("o", "o.order_date"), ("r", "r.return_date"), ("k", "k.week_start"), ("t", "month")):
    MARTS = MARTS.replace("{quarter_%s}" % _alias,
                          f"substr({_column},1,4)||'-Q'||((CAST(substr({_column},6,2) AS INT)+2)/3)")

INJECTION = re.compile(r"ignore (all |any )?(previous|prior|above) instructions|you are now (an?|the) |"
                       r"reveal .{0,40}(prompt|password|table|credential)|disregard .{0,30}(rules|instructions)", re.I)
HEADING = re.compile(r"^\d{1,2}\. ([A-Z].{2,70})$")
CHUNK_WORDS, OVERLAP_WORDS = 160, 30


class BatchRejected(Exception):
    """The batch cannot be trusted. Nothing from it was published."""


# --- row validation ------------------------------------------------------

def one_of(*allowed):
    def check(value):
        if value not in allowed:
            raise ValueError(f"'{value[:30]}' is not one of {', '.join(allowed)}")
        return value
    return check


def number(low, high, kind=float):
    def check(value):
        parsed = kind(value)
        if not low <= parsed <= high:
            raise ValueError(f"{parsed} is outside {low} to {high}")
        return parsed
    return check


def day(value):
    return date.fromisoformat(value).isoformat()


def month(value):
    return date.fromisoformat(value + "-01").isoformat()[:7]


def required(value):
    value = guard.clean(value)
    if not value:
        raise ValueError("value is empty")
    return value


REGION = one_of("North", "South", "East", "West")
RULES = {
    "stores": (required, required, REGION),
    "products": (required, required, required, required, number(0, 1e5), number(0, 1e5)),
    "customers": (required, one_of("Consumer", "Trade", "Member"), required),
    "orders": (required, day, required, one_of("Store", "Online"), required, one_of("completed", "cancelled"),
               lambda v: datetime.fromisoformat(v).isoformat()),
    "order_lines": (required, number(1, 99, int), required, number(1, 1000, int), number(0, 1e5), number(0, 100)),
    "returns": (required, required, number(1, 99, int), day, number(1, 1000, int), required),
    "stock": (day, required, required, number(0, 1e6, int), number(0, 7, int)),
    "targets": (month, REGION, required, number(0, 1e9)),
}
KEYS = {"stores": 1, "products": 1, "customers": 1, "orders": 1, "order_lines": 2, "returns": 1, "stock": 3, "targets": 3}


def load_table(db, batch, table, path, declared):
    """Validate and upsert one CSV. Returns its row counts."""
    with path.open(newline="", encoding="utf-8") as file:
        reader = csv.reader(file)
        if tuple(next(reader, ())) != HEADERS[table]:
            raise BatchRejected(f"{path.name}: columns do not match the contract")
        records = list(reader)
    if len(records) != declared:
        raise BatchRejected(f"{path.name}: manifest declares {declared} rows, file has {len(records)}")
    columns, key = HEADERS[table], HEADERS[table][:KEYS[table]]
    updates = ",".join(f"{c}=excluded.{c}" for c in columns if c not in key)
    # A replayed old message must not undo a newer correction.
    newer = " WHERE excluded.updated_at > orders.updated_at" if table == "orders" else ""
    statement = (f"INSERT INTO {table}({','.join(columns)}) VALUES({','.join('?' * len(columns))}) "
                 f"ON CONFLICT({','.join(key)}) DO UPDATE SET {updates}{newer}")
    counts, seen = {"rows": len(records), "applied": 0, "rejected": 0, "ignored": 0}, set()
    for line, record in enumerate(records, 2):
        try:
            if len(record) != len(columns):
                raise ValueError(f"expected {len(columns)} values, found {len(record)}")
            row = []
            for column, rule, value in zip(columns, RULES[table], record):
                try:
                    row.append(rule(value))
                except ValueError as exc:
                    raise ValueError(f"{column}: {exc}") from None
            if tuple(row) in seen:
                raise ValueError("exact duplicate row")
            seen.add(tuple(row))
            if table == "returns":
                sold = db.execute("SELECT quantity FROM order_lines WHERE order_id=? AND line_no=?", row[1:3]).fetchone()
                if sold and row[4] > sold[0]:
                    raise ValueError(f"returns {row[4]} units but {sold[0]} were sold")
            counts["applied" if db.execute(statement, row).rowcount else "ignored"] += 1
        except (ValueError, sqlite3.IntegrityError) as exc:
            reason = "unknown reference" if "FOREIGN KEY" in str(exc) else str(exc)
            counts["rejected"] += 1
            db.execute("INSERT INTO quarantine VALUES(?,?,?,?,?)", (batch, path.name, line, reason, json.dumps(record)))
    if counts["rejected"] > max(10, MAX_REJECTED * len(records)):
        raise BatchRejected(f"{path.name}: {counts['rejected']} of {len(records)} rows were rejected")
    return counts


# --- documents -----------------------------------------------------------

def sections(path):
    """(heading, page, text) for each numbered section of a PDF."""
    from pypdf import PdfReader
    found = []
    for page, content in enumerate(PdfReader(path).pages, 1):
        for line in (content.extract_text() or "").splitlines():
            heading = HEADING.match(line.strip())
            if heading:
                found.append([guard.clean(heading[1]), page, []])
            elif found:
                found[-1][2].append(line)
    return [(heading, page, guard.clean(" ".join(lines))) for heading, page, lines in found]


def windows(text):
    """Overlapping windows that fit the embedder's 256-token limit."""
    words = text.split()
    start = 0
    while start < len(words):
        yield " ".join(words[start:start + CHUNK_WORDS])
        if start + CHUNK_WORDS >= len(words):
            break
        start += CHUNK_WORDS - OVERLAP_WORDS


def load_documents(db, batch, folder):
    counts = {"documents": 0, "unchanged": 0, "removed": 0, "embedded": 0, "reused": 0, "blocked": 0}
    index = folder / "documents.json"
    if not index.exists():
        return counts
    known = {key: blob for key, blob in db.execute("SELECT vector_key, vector FROM chunks")}
    for entry in json.loads(index.read_text(encoding="utf-8")):
        doc_id = required(entry["doc_id"])
        if not re.fullmatch(r"[a-z0-9-]{1,80}", doc_id):
            raise BatchRejected("documents.json: invalid doc_id")
        if entry.get("deleted"):
            remove_document(db, doc_id)
            counts["removed"] += 1
            continue
        path = folder / "documents" / f"{doc_id}.pdf"
        if not path.exists():
            raise BatchRejected(f"documents.json lists {doc_id} but its PDF is missing")
        roles = entry.get("roles") or []
        if not roles:     # an unlabelled document must not become public by accident
            raise BatchRejected(f"{doc_id} has no access roles")
        digest = hashlib.sha256(path.read_bytes() + json.dumps(entry, sort_keys=True).encode()).hexdigest()
        if db.execute("SELECT 1 FROM documents WHERE doc_id=? AND content_hash=?", (doc_id, digest)).fetchone():
            counts["unchanged"] += 1
            continue
        remove_document(db, doc_id)
        title = required(entry["title"])
        db.execute("INSERT INTO documents VALUES(?,?,?,?,?,?,?,?)",
                   (doc_id, title, required(entry["type"]), entry["region"], day(entry["effective_date"]),
                    int(entry.get("superseded", False)), json.dumps(roles), digest))
        counts["documents"] += 1
        pending = []
        for heading, page, body in sections(path):
            for text in windows(body):
                if INJECTION.search(text):
                    counts["blocked"] += 1
                    db.execute("INSERT INTO quarantine VALUES(?,?,?,?,?)",
                               (batch, path.name, page, "possible prompt injection", json.dumps([heading, text[:300]])))
                    continue
                # The title and heading say which region and quarter a passage is about.
                context = f"{title} - {heading}\n{text}"
                key = hashlib.sha256(f"{models.VERSION}\n{context}".encode()).hexdigest()
                pending.append((heading, page, text, key, context))
        if not pending:
            raise BatchRejected(f"{doc_id}: no readable sections (scanned PDFs need OCR first)")
        missing = [p for p in pending if p[3] not in known]
        for item, vector in zip(missing, models.embed([p[4] for p in missing])):
            known[item[3]] = vector.tobytes()
        counts["embedded"] += len(missing)
        counts["reused"] += len(pending) - len(missing)
        for position, (heading, page, text, key, _) in enumerate(pending):
            row = db.execute("INSERT INTO chunks(doc_id,position,section,page,text,vector_key,vector) VALUES(?,?,?,?,?,?,?)",
                             (doc_id, position, heading, page, text, key, known[key])).lastrowid
            db.execute("INSERT INTO chunk_text(rowid,title,section,text) VALUES(?,?,?,?)", (row, title, heading, text))
    return counts


def remove_document(db, doc_id):
    db.execute("DELETE FROM chunk_text WHERE rowid IN (SELECT chunk_id FROM chunks WHERE doc_id=?)", (doc_id,))
    db.execute("DELETE FROM documents WHERE doc_id=?", (doc_id,))


# --- quality gates and publishing ----------------------------------------

CHECKS = {
    "sales mart matches the ledger": """SELECT ABS(COALESCE((SELECT SUM(revenue) FROM mart_sales),0) - COALESCE((SELECT SUM(l.quantity*l.unit_price*(1-l.discount_pct/100.0))
        FROM order_lines l JOIN orders o USING(order_id) WHERE o.status='completed'),0)) < 0.01""",
    "join did not duplicate lines": """SELECT (SELECT COUNT(*) FROM mart_sales) = (SELECT COUNT(*) FROM order_lines JOIN orders USING(order_id) WHERE status='completed')""",
    "returns never exceed sales": "SELECT NOT EXISTS(SELECT 1 FROM mart_sales WHERE returned_units > quantity)",
    "every region traded in the latest month": """SELECT COUNT(DISTINCT region)=4 FROM mart_sales WHERE month=(SELECT MAX(month) FROM mart_sales)""",
    "text and vector indexes agree": "SELECT (SELECT COUNT(*) FROM chunks)=(SELECT COUNT(*) FROM chunk_text)",
}


def run_checks(db):
    results = {name: bool(db.execute(sql).fetchone()[0]) for name, sql in CHECKS.items()}
    failed = [name for name, passed in results.items() if not passed]
    if failed:
        raise BatchRejected("Quality checks failed: " + "; ".join(failed))
    return results


def batch_hash(folder):
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        digest.update(path.relative_to(folder).as_posix().encode() + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def apply(db, batch, folder):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    declared = manifest["files"]
    unknown = [name for name in declared if name.removesuffix(".csv") not in HEADERS]
    if unknown:
        raise BatchRejected(f"Unexpected files in the manifest: {', '.join(unknown)}")
    report = {"tables": {}}
    for table in HEADERS:     # parents before children
        name = f"{table}.csv"
        if name in declared:
            if not (folder / name).exists():
                raise BatchRejected(f"{name} is in the manifest but missing")
            report["tables"][table] = load_table(db, batch, table, folder / name, declared[name]["rows"])
    report["documents"] = load_documents(db, batch, folder)
    db.executescript(MARTS)
    report["checks"] = run_checks(db)
    return report


def ingest(store, only=None):
    """Load every batch that has not been loaded. Safe to run repeatedly."""
    reports = []
    for batch in store.batches():
        if only and batch != only:
            continue
        started = time.perf_counter()
        version, token = store.current()
        folder = store.fetch(batch)
        content = batch_hash(folder)
        with TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "candidate.db"
            if version:
                shutil.copyfile(store.path(version), candidate)
            with closing(sqlite3.connect(candidate)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                if not version:
                    db.executescript(SCHEMA)
                previous = db.execute("SELECT content_hash FROM batches WHERE batch=?", (batch,)).fetchone()
                if previous:
                    if previous[0] != content:
                        raise BatchRejected(f"{batch} was already loaded with different content; send a new batch")
                    continue
                try:
                    with db:
                        report = apply(db, batch, folder)
                        loaded = datetime.now(timezone.utc).isoformat(timespec="seconds")
                        db.execute("INSERT INTO batches VALUES(?,?,?,?)", (batch, content, loaded, json.dumps(report)))
                except BatchRejected as exc:
                    observability.log("insight_ingest", batch, level="ERROR", outcome="rejected", detail=str(exc))
                    observability.metric("InsightBatchRejected", 1)
                    raise
                db.execute("VACUUM")
            new = f"{batch}-{content[:8]}"
            store.publish(candidate, new, token)
        rejected = sum(t["rejected"] for t in report["tables"].values())
        elapsed = round((time.perf_counter() - started) * 1000)
        observability.log("insight_ingest", batch, outcome="published", version=new, rejected=rejected, ms=elapsed)
        observability.metric("InsightRowsRejected", rejected)
        reports.append({"batch": batch, "version": new, "ms": elapsed, **report})
    return reports
