"""One rate-limited Crossref attempt. Step Functions owns the wait."""
import math
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError


from app import sources
from app.services import observability
from app.services.aws import client


def retry_seconds(header):
    if not header:
        return 12
    try:
        return max(1, int(header))
    except ValueError:
        try:
            return max(1, math.ceil((parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            return 12


def handler(event, context):
    return {"scholar": check(event)}


def check(event):
    attempt = event.get("scholar", {}).get("attempt", 0) + 1
    db = client("dynamodb")
    now = int(time.time() * 1000)
    slot = dict(TableName=os.environ["SLOT_TABLE"], Key={"session_id": {"S": "crossref-global-slot"}})
    def reserve(deadline, cutoff):
        db.update_item(**slot, UpdateExpression="SET next_ms = :until",
                       ConditionExpression="attribute_not_exists(next_ms) OR next_ms <= :cutoff",
                       ExpressionAttributeValues={":until": {"N": str(deadline)}, ":cutoff": {"N": str(cutoff)}})
    def unavailable(reason, delay):
        status = "retry" if attempt < 3 and delay <= 60 else "unavailable"
        # Reasons are a small fixed set, so the failure count stays one series.
        observability.metric("CrossrefFailure", 1, "Count", {"Status": status})
        observability.log("scholar", event.get("run_id"), status=status, attempt=attempt,
                          delay=delay, failure=reason)
        return {"status": status, "provider": "Crossref", "reason": reason, "delay": delay,
                "attempt": attempt, "papers": []}
    try:
        reserve(now + 1100, now)
    except db.exceptions.ConditionalCheckFailedException:
        row = db.get_item(**slot, ConsistentRead=True).get("Item", {})
        delay = math.ceil((int(row.get("next_ms", {"N": now})["N"]) - now) / 1000)
        return unavailable("shared rate limit", max(2, delay))
    ssm = client("ssm")
    contact = ssm.get_parameter(Name=os.environ["UNPAYWALL_CONTACT_PARAMETER"], WithDecryption=True)["Parameter"]["Value"]
    try:
        papers = sources.crossref(event.get("search_query") or event["query"], contact)
    except HTTPError as exc:
        if exc.code == 429:
            delay = retry_seconds(exc.headers.get("Retry-After"))
            deadline = int(time.time()*1000) + delay*1000
            try:
                reserve(deadline, deadline)
            except db.exceptions.ConditionalCheckFailedException:
                pass
            return unavailable("Crossref HTTP 429", delay)
        return unavailable(f"Crossref HTTP {exc.code}", 61 if exc.code in (400,401,403) else 8)
    except (URLError, TimeoutError, ValueError, KeyError):
        return unavailable("Crossref response unavailable", 8)
    observability.log("scholar", event.get("run_id"), status="checked", attempt=attempt,
                      papers=len(papers))
    return {"status": "checked", "attempt": attempt, "papers": papers, "count": len(papers), "provider": "Crossref"}
