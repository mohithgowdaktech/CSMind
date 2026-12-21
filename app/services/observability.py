"""Structured logs and CloudWatch embedded metrics for CSMind.

Both helpers write a single JSON line to stdout. Lambda ships stdout to
CloudWatch Logs, and the embedded metric format is parsed from that same
stream, so one JSON record per line keeps logs and metrics consistent and
keeps both queryable with CloudWatch Logs Insights.

This module deliberately calls no AWS API and imports nothing from the rest
of the application, so it is safe to import from any Lambda archive.

Redaction is the only defence here, so callers must pass counts, identifiers
and enum-like labels - never question text, retrieved passages, model output
or credentials. Any field name in ``REDACTED`` is replaced before emission.
"""
import json
import sys
import time
from datetime import date, datetime, timezone

NAMESPACE = "CSMind/Hybrid"

# Field names whose values can carry user questions, retrieved text, model
# output or secrets. Matched case-insensitively in ``_safe``.
REDACTED = frozenset({
    "answer", "contact", "draft", "email", "feedback", "instruction", "key",
    "message", "passage", "passages", "prompt", "question", "reason",
    "secret", "summary", "text", "title", "token", "topic",
})


def _safe(fields):
    """Drop empty fields and replace any value that could carry content."""
    return {name: ("<redacted>" if name.lower() in REDACTED else value)
            for name, value in fields.items() if value is not None}


def _fallback(value):
    """Render dates as ISO-8601 so they stay comparable with the ``time`` field."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _emit(record):
    sys.stdout.write(json.dumps(record, default=_fallback, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(state, run_id=None, **fields):
    """Write one structured log line for a workflow state or API call."""
    level = fields.pop("level", "INFO")
    _emit({"level": level, "service": "csmind", "state": state,
           "time": datetime.now(timezone.utc).isoformat(), "run_id": run_id,
           **_safe(fields)})


def metric(name, value, unit="Count", dimensions=None, run_id=None, **properties):
    """Publish one CloudWatch embedded metric.

    ``dimensions`` become both CloudWatch dimensions and top-level fields, as
    the embedded metric format requires. Keep the dimension set small: every
    distinct combination is a separate billable metric time series.
    """
    if value is None:
        return
    labels = {key: str(label) for key, label in (dimensions or {}).items()
              if label is not None and key != name}
    body = dict(labels)
    if run_id is not None:
        body["run_id"] = run_id
    body.update(_safe(properties))
    body[name] = value
    body["_aws"] = {
        "Timestamp": int(time.time() * 1000),
        "CloudWatchMetrics": [{
            "Namespace": NAMESPACE,
            # The specification requires at least one dimension set, and that
            # set may be empty; [[]] is how a dimensionless metric is declared.
            "Dimensions": [sorted(labels)] if labels else [[]],
            "Metrics": [{"Name": name, "Unit": unit}],
        }],
    }
    _emit(body)
