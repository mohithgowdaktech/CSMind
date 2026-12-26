"""AWS Lambda entry points."""
from mangum import Mangum

from insight import ingest, snapshot
from insight.api import app

api = Mangum(app, lifespan="off")


def load(event, context):
    """Runs when a batch manifest lands in S3, and on a daily schedule as a safety net.

    Two overlapping runs cannot lose data: the second one fails its conditional
    pointer write, raises Conflict and is retried on top of the first.
    """
    reports = ingest.ingest(snapshot.store())
    return [{"batch": r["batch"], "version": r["version"]} for r in reports]
