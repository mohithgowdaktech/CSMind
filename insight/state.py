"""Conversation memory and the audit trail, on SQLite locally and DynamoDB in AWS.

Audit records are hash-chained per user: each one stores the hash of the one
before it, so an edit, a deletion or a reorder in the middle breaks the chain.
Removing the newest records is caught by comparing against the chain head.
"""
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone

from insight import config

MEMORY_TURNS = 5
MEMORY_DAYS = 30
GENESIS = "0" * 64


def seal(record, previous):
    body = json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256((previous + body).encode()).hexdigest()


def intact(entries, head):
    """True when (record, previous, hash) entries form one unbroken chain."""
    expected = GENESIS
    for record, previous, digest in entries:
        if previous != expected or seal(record, previous) != digest:
            return False
        expected = digest
    return expected == (head or GENESIS)


class LocalState:
    def __init__(self, path=None):
        self.path = path or config.var_dir() / "state.db"
        with closing(self.open()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS memory(id INTEGER PRIMARY KEY, user TEXT, thread TEXT, turn TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, user TEXT, at TEXT, record TEXT, previous TEXT, hash TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS audit_head(user TEXT PRIMARY KEY, hash TEXT)")

    def open(self):
        return sqlite3.connect(self.path, timeout=10)

    def recall(self, user, thread):
        with closing(self.open()) as db:
            rows = db.execute("SELECT turn FROM memory WHERE user=? AND thread=? ORDER BY id DESC LIMIT ?", (user, thread, MEMORY_TURNS))
            return [json.loads(r[0]) for r in rows][::-1]

    def remember(self, user, thread, turn):
        with closing(self.open()) as db, db:
            db.execute("INSERT INTO memory(user,thread,turn) VALUES(?,?,?)", (user, thread, json.dumps(turn, default=str)))

    def append(self, user, record):
        with closing(self.open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            head = db.execute("SELECT hash FROM audit_head WHERE user=?", (user,)).fetchone()
            previous = head[0] if head else GENESIS
            record = json.loads(json.dumps(record, default=str))
            digest = seal(record, previous)
            db.execute("INSERT INTO audit(user,at,record,previous,hash) VALUES(?,?,?,?,?)",
                       (user, now(), json.dumps(record), previous, digest))
            db.execute("INSERT INTO audit_head VALUES(?,?) ON CONFLICT(user) DO UPDATE SET hash=excluded.hash", (user, digest))

    def audit(self, limit=50):
        with closing(self.open()) as db:
            rows = db.execute("SELECT user, at, record FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"user": u, "at": at, **json.loads(r)} for u, at, r in rows]

    def verify(self):
        with closing(self.open()) as db:
            heads = dict(db.execute("SELECT user, hash FROM audit_head"))
            users = {r[0] for r in db.execute("SELECT DISTINCT user FROM audit")} | set(heads)
            return {u: intact([(json.loads(r), p, h) for r, p, h in db.execute(
                "SELECT record, previous, hash FROM audit WHERE user=? ORDER BY id", (u,))], heads.get(u)) for u in sorted(users)}


class DynamoState:
    """One table for memory (with a TTL) and one append-only table for audit."""

    def __init__(self, service=None):
        from app.services.aws import client
        self.db = service or client("dynamodb")
        self.memory, self.trail = os.environ["INSIGHT_MEMORY_TABLE"], os.environ["INSIGHT_AUDIT_TABLE"]

    def recall(self, user, thread):
        found = self.db.query(TableName=self.memory, KeyConditionExpression="pk=:p", ScanIndexForward=False, Limit=MEMORY_TURNS,
                              ExpressionAttributeValues={":p": {"S": f"{user}#{thread}"}})["Items"]
        return [json.loads(i["turn"]["S"]) for i in found][::-1]

    def remember(self, user, thread, turn):
        self.db.put_item(TableName=self.memory, Item={
            "pk": {"S": f"{user}#{thread}"}, "sk": {"S": now()}, "turn": {"S": json.dumps(turn, default=str)},
            "expires": {"N": str(int(time.time()) + MEMORY_DAYS * 86400)}})

    def append(self, user, record, attempts=5):
        record = json.loads(json.dumps(record, default=str))
        for attempt in range(attempts):
            head = self.db.get_item(TableName=self.trail, Key={"pk": {"S": user}, "sk": {"S": "HEAD"}}, ConsistentRead=True).get("Item")
            previous = head["hash"]["S"] if head else GENESIS
            sequence = int(head["seq"]["N"]) + 1 if head else 1
            digest = seal(record, previous)
            entry = {"pk": {"S": user}, "sk": {"S": f"E#{sequence:012d}"}, "day": {"S": now()[:10]}, "at": {"S": now()},
                     "record": {"S": json.dumps(record)}, "previous": {"S": previous}, "hash": {"S": digest}}
            update = {"pk": {"S": user}, "sk": {"S": "HEAD"}, "hash": {"S": digest}, "seq": {"N": str(sequence)}}
            guard = ({"ConditionExpression": "#h=:h", "ExpressionAttributeNames": {"#h": "hash"},
                      "ExpressionAttributeValues": {":h": {"S": previous}}} if head else {"ConditionExpression": "attribute_not_exists(pk)"})
            try:
                self.db.transact_write_items(TransactItems=[
                    {"Put": {"TableName": self.trail, "Item": entry, "ConditionExpression": "attribute_not_exists(pk)"}},
                    {"Put": {"TableName": self.trail, "Item": update, **guard}}])
                return
            except self.db.exceptions.TransactionCanceledException:
                time.sleep(.05 * 2 ** attempt)      # another request extended the chain first
        raise RuntimeError("The audit record could not be written")

    def audit(self, limit=50):
        items, day = [], datetime.now(timezone.utc).date().isoformat()
        response = self.db.query(TableName=self.trail, IndexName="by-day", KeyConditionExpression="#d=:d", ScanIndexForward=False,
                                 Limit=limit, ExpressionAttributeNames={"#d": "day"}, ExpressionAttributeValues={":d": {"S": day}})
        items += response["Items"]
        return [{"user": i["pk"]["S"], "at": i["at"]["S"], **json.loads(i["record"]["S"])} for i in items]

    def verify(self):
        chains, heads = {}, {}
        for page in self.db.get_paginator("scan").paginate(TableName=self.trail, ConsistentRead=True):
            for item in page["Items"]:
                user = item["pk"]["S"]
                if item["sk"]["S"] == "HEAD":
                    heads[user] = item["hash"]["S"]
                else:
                    chains.setdefault(user, []).append((item["sk"]["S"], json.loads(item["record"]["S"]), item["previous"]["S"], item["hash"]["S"]))
        return {u: intact([e[1:] for e in sorted(chains.get(u, []), key=lambda e: e[0])], heads.get(u)) for u in sorted({*chains, *heads})}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def state():
    return DynamoState() if os.getenv("INSIGHT_AUDIT_TABLE") else LocalState()
