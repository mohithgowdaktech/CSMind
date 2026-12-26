"""HTTP API and static workspace for the retail intelligence platform."""
import json
import os
import threading
import time
from contextlib import closing

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.jobs import visible
from app.services import observability
from insight import access, auth, config, semantic, service, snapshot, state

app = FastAPI(title="CSMind Insight", description="Questions over retail sales data and business documents, with evidence.")
WEB = config.HERE / "web" / "dist"
POINTER_SECONDS = 60
_current, _lock = {}, threading.Lock()


def active():
    """(path, version) of the published snapshot. The pointer is re-read each minute."""
    with _lock:
        if not _current or time.monotonic() - _current["read"] > POINTER_SECONDS:
            store = snapshot.store()
            version, _ = store.current()
            if version is None:
                raise HTTPException(503, "No data has been loaded yet")
            if version != _current.get("version"):
                _current.update(version=version, path=store.path(version))
            _current["read"] = time.monotonic()
        return _current["path"], _current["version"]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=3, max_length=500)
    thread_id: str = Field(default="default", pattern=r"^[A-Za-z0-9-]{1,64}$")

    _visible = field_validator("question")(visible)


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    region = os.getenv("AWS_REGION", "ap-southeast-2")
    response.headers.update({
        "Content-Security-Policy": f"default-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self' https://cognito-idp.{region}.amazonaws.com; frame-ancestors 'none'; base-uri 'none'",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})
    if request.url.path.startswith("/v1"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(Exception)
async def unexpected(request: Request, exc: Exception):
    observability.log("insight_api", level="ERROR", error=type(exc).__name__, path=request.url.path)
    return JSONResponse({"detail": "Something went wrong. The error has been logged."}, 500)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    return {"status": "ok", "snapshot": active()[1]}


@app.get("/config")
def public_config():
    return {"auth": "dev" if os.getenv("INSIGHT_AUTH") == "dev" and not config.on_lambda() else "cognito",
            "clientId": os.getenv("COGNITO_CLIENT_ID", ""), "region": os.getenv("AWS_REGION", "ap-southeast-2")}


@app.post("/v1/ask")
def ask(body: Question, who: access.Principal = Depends(auth.current)):
    path, version = active()
    return service.ask(body.question.strip(), body.thread_id, who, path, version, state.state())


@app.get("/v1/me")
def me(who: access.Principal = Depends(auth.current)):
    path, version = active()
    known = semantic.catalogue(path, who)
    return {"role": who.role, "scope": who.scope, "finance": who.finance, "audit": who.audit, "snapshot": version,
            "coverage": [known["first"], known["last"]], "llm": config.llm_configured(),
            "metrics": [{"name": n, "label": semantic.metric(n).label, "meaning": semantic.metric(n).meaning}
                        for n in semantic.NAMES if who.finance or not semantic.metric(n).finance]}


@app.get("/v1/overview")
def overview(who: access.Principal = Depends(auth.current)):
    """Headline figures for the last three months, through the same access path as questions."""
    path, version = active()
    known = semantic.catalogue(path, who)
    last = known["last"]
    start = semantic.add_months(last.replace(day=1), -2)
    names = ["revenue", "gross_margin" if who.finance else "average_order_value", "return_rate"]
    common = dict(start=start, end=last)
    with closing(access.restricted(path, who)) as db:
        def query(**fields):
            return semantic.execute(db, semantic.MetricQuery(**{**common, **fields}), who, known)
        return {"snapshot": version, "headline": query(metrics=names, compare="previous_year"),
                "stock": query(metrics=["out_of_stock_rate"], compare="previous_year"),
                "trend": query(metrics=["revenue", "revenue_target"], dimensions=["month"], limit=24,
                               start=max(known["first"], semantic.add_months(last.replace(day=1), -12)), end=last),
                "breakdown": query(metrics=["revenue"], dimensions=["region" if len(who.regions) > 1 else "store"], compare="previous_year"),
                "units": {n: semantic.metric(n).unit for n in semantic.NAMES}, "labels": {n: semantic.metric(n).label for n in semantic.NAMES}}


@app.get("/v1/data")
def data_status(who: access.Principal = Depends(auth.current)):
    """What was loaded and what was rejected. Reasons only: rejected rows can hold personal data."""
    path, version = active()
    with closing(access.trusted(path)) as db:
        batches = [{"batch": b, "loaded_at": at, **json.loads(r)} for b, at, r in db.execute("SELECT batch, loaded_at, report FROM batches ORDER BY batch DESC")]
        rejected = [dict(zip(("batch", "source", "row", "reason"), r)) for r in db.execute(
            "SELECT batch, source, row_number, reason FROM quarantine ORDER BY batch DESC, source, row_number LIMIT 100")]
    return {"snapshot": version, "batches": batches, "rejected": rejected}


@app.get("/v1/audit")
def audit(who: access.Principal = Depends(auth.current)):
    if not who.audit:
        raise HTTPException(403, "The audit trail is limited to auditors")
    trail = state.state()
    return {"entries": trail.audit(50), "chains": trail.verify()}


if WEB.exists():
    app.mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets")


@app.get("/", include_in_schema=False)
def workspace():
    if not (WEB / "index.html").exists():
        raise HTTPException(503, "Build the interface first: npm run build in insight/web")
    return FileResponse(WEB / "index.html")
