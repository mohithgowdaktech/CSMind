"""One snapshot, built once per test process from generated data."""
import atexit
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path

from insight import access, ingest, snapshot, synthetic

EXECUTIVE = access.principal("test-exec", ["executive"])
ANALYST = access.principal("test-analyst", ["analyst"])
WEST = access.principal("test-west", ["manager-west"])


@lru_cache
def root():
    path = Path(tempfile.mkdtemp(prefix="insight-test-"))
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    synthetic.generate(path / "landing")
    ingest.ingest(snapshot.LocalStore(path))
    return path


def store():
    return snapshot.LocalStore(root())


def snapshot_path():
    return store().path(store().current()[0])

