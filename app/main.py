import sqlite3
import os
import json
import time
from contextlib import closing
from urllib.error import URLError
from xml.etree.ElementTree import ParseError

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pathlib import Path
from app import research
from app.jobs import router

app = FastAPI(title="CSMind", description="Search CS abstracts and inspect each retrieval decision.")
app.include_router(router)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def workspace():
    page = (Path(__file__).parent / "workspace.html").read_text(encoding="utf-8")
    config = {"clientId": os.getenv("COGNITO_CLIENT_ID", ""), "region": os.getenv("AWS_REGION", "ap-southeast-2")}
    return page.replace("/* deployment */ {}", json.dumps(config).replace("<", "\\u003c"))


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/research")
def investigate(topic: str = Query(min_length=1, max_length=180)):
    if os.getenv("SFN_WORKFLOW_ARN"):
        raise HTTPException(404, "Use /jobs for cloud research")
    key = " ".join(topic.casefold().split())
    if not any(c.isalnum() for c in key):
        raise HTTPException(422, "Enter a research topic")
    with closing(sqlite3.connect("csmind.sqlite3")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS topics (topic TEXT PRIMARY KEY, updated REAL, result TEXT)")
        cached = db.execute("SELECT updated, result FROM topics WHERE topic=?", (key,)).fetchone()
        route = research.classify({"known_topic": bool(cached)})
        if cached and time.time() - cached[0] < 604800:
            return {**json.loads(cached[1]), "decisions": [route, "reuse_cached_evidence"]}
        decisions = [route, "search_arxiv"]
        try:
            result = research.quality_gate(research.search(key))
            if not result["sufficient"]:
                decisions.append("expand_search")
                time.sleep(3)
                result = research.quality_gate(result["papers"] + research.search(key, broaden=True))
        except (URLError, TimeoutError, ParseError, ValueError) as exc:
            raise HTTPException(503, "arXiv retrieval failed. Retry later.") from exc
        decisions.append("return_evidence" if result["sufficient"] else "flag_sparse_evidence")
        answer = {**result, "topic": topic, "decisions": decisions}
        if result["sufficient"]:
            with db:
                db.execute("INSERT OR REPLACE INTO topics VALUES (?, ?, ?)", (key, time.time(), json.dumps(answer)))
        return answer
