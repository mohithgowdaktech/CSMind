"""Targeted retrieval from arXiv HTML editions, with version-aware caching."""
import hashlib
import json
import os
import re
import time
from urllib.error import URLError
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from urllib.parse import urlsplit
from io import BytesIO

from bs4 import BeautifulSoup
from botocore.exceptions import ClientError

from app.services import guard, observability
from app.services.aws import client
from app.services.vector_store import embedding, embeddings

COMPARISON = re.compile(r"compar|benchmark|versus|\bvs\b|accuracy|latency|throughput|peak|memory|speedup|how much|outperform|faster|lower|higher|best.perform", re.I)
PAPER = re.compile(r"https?://(?:www\.)?arxiv\.org/abs/(\d{4}\.\d{4,5}(?:v\d+)?)")
NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*(?:%)?")
URL = re.compile(r"https?://[^\s)\]>]+")


def untrusted(records):
    """Normalise passages from a paper before they reach a prompt or an index.

    Applied after every load, so passages cached before this defence existed
    are cleaned too. A passage that is empty once cleaned is dropped.
    """
    cleaned = []
    for record in records or ():
        if not isinstance(record, dict) or not isinstance(record.get("url"), str):
            continue
        text = guard.sanitize(record.get("text"), 1600)
        if text:
            cleaned.append({"url": record["url"], "location": guard.sanitize(record.get("location"), 300) or "Paper text",
                            "text": text})
    return cleaned


def parse(html, url):
    soup = BeautifulSoup(html, "html.parser")
    records = []
    for node in soup.select("article p, article table"):
        if node.find_parent(["table", "nav", "footer", "bibliography"]):
            continue
        section = node.find_parent("section")
        heading = section.find(["h2", "h3", "h4"]) if section else None
        label = guard.clean(heading.get_text(" ", strip=True)) if heading else "Paper text"
        if "references" in label.lower():
            continue
        holder = node.find_parent("figure") if node.name == "table" else None
        anchor = node.get("id") or (holder or {}).get("id") or (section or {}).get("id")
        link = url + ("#" + anchor if anchor else "")
        if node.name == "p":
            text = guard.clean(" ".join(node.stripped_strings))
            if len(text) >= 60:
                records.append({"url": link, "location": label, "text": text[:1600]})
            continue
        caption = node.find("caption") or (holder.find("figcaption") if holder else None)
        title = guard.clean(caption.get_text(" ", strip=True)) if caption else label
        rows = node.find_all("tr")
        if not rows or node.select('[colspan]:not([colspan="1"]), [rowspan]:not([rowspan="1"])'):
            continue  # Complex headers require explicit cell alignment.
        headers = [guard.clean(c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
        for row in rows[1:]:
            cells = [guard.clean(c.get_text(" ", strip=True)) for c in row.find_all(["th", "td"])]
            if len(headers) == len(cells) and cells:
                text = title + " | " + " | ".join(f"{h}: {v}" for h, v in zip(headers, cells))
                if len(text) <= 1600:
                    records.append({"url": link, "location": label + " / " + title[:200], "text": text})
    return records


def load_paper(identifier):
    s3 = client("s3")
    bucket = os.environ["S3_REPORTS_BUCKET"]
    key = f"passages/v1/{identifier}.json"
    try:
        cached = s3.get_object(Bucket=bucket, Key=key)
        if "v" in identifier or time.time() - cached["LastModified"].timestamp() < 86400:
            return json.load(cached["Body"])
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("NoSuchKey", "404"):
            raise
    url = "https://arxiv.org/html/" + identifier
    with urlopen(Request(url, headers={"User-Agent": "CSMind/1.0"}), timeout=10) as source:
        raw = source.read(4_000_001)
    if len(raw) > 4_000_000:
        raise ValueError("HTML exceeds retrieval budget")
    records = parse(raw, url)
    s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(records).encode(), ContentType="application/json")
    return records


def retrieve(event, context):
    """Lambda entry point: retrieve passages, then record what was produced."""
    result = _retrieve(event)
    observability.log("evidence", event.get("run_id"),
                      passage_count=len(result.get("passages") or []),
                      warnings=len(result.get("warnings") or []),
                      enabled=os.getenv("FULL_TEXT_ENABLED", "true") == "true")
    return result


def _retrieve(event):
    topic = event["topic"]
    result = {**event, "passages": []}
    application_question = re.search(r"\b(can|could|has|have)\b.*\b(used|use|applied|apply|recognition|detection)\b", topic, re.I)
    if os.getenv("FULL_TEXT_ENABLED", "true") != "true" or not (event.get("scholar") or COMPARISON.search(topic) or application_question):
        return result
    query = " ".join([topic, event.get("query", ""), event.get("human", {}).get("feedback", ""),
                      event.get("source_decision", {}).get("feedback", "")]).strip()
    words = set(re.findall(r"[a-z]{3,}", query.lower()))
    candidates = {}
    readable = [p for p in event["papers"] if PAPER.fullmatch(p["id"]) or safe_pdf(p.get("pdf", ""))]
    for paper in readable[:2]:
        match = PAPER.fullmatch(paper["id"])
        records = []
        try:
            if match:
                records = load_paper(match[1])
        except (URLError, TimeoutError, ValueError) as exc:
            result["warnings"] = result["warnings"] + [f"HTML unavailable for {paper['id']}: {type(exc).__name__}"]
        if not records:
            pdf = "https://arxiv.org/pdf/" + match[1] if match else paper.get("pdf", "")
            if safe_pdf(pdf):
                try:
                    records = pdf_passages(pdf)
                except (URLError, TimeoutError, ValueError, RuntimeError, OSError) as exc:
                    result["warnings"] += [f"PDF unavailable for {paper['id']}: {type(exc).__name__}"]
        records = untrusted(records)
        ranked = sorted(records, key=lambda r: len(words.intersection(re.findall(r"[a-z]{3,}", r["text"].lower()))), reverse=True)
        for record in ranked[:4]:
            key = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
            candidates[key] = record
    if not candidates:
        return result
    vectors = client("s3vectors")
    arn = os.environ["PASSAGE_INDEX_ARN"]
    stored = {v["key"] for v in vectors.get_vectors(indexArn=arn, keys=list(candidates))["vectors"]}
    missing = [(k, r) for k, r in candidates.items() if k not in stored]
    encoded = embeddings([r["text"] for _, r in missing])
    batch = [{"key": k, "metadata": {"passage": k, **r}, "data": {"float32": vector}}
             for (k, r), vector in zip(missing, encoded, strict=True)]
    if batch:
        vectors.put_vectors(indexArn=arn, vectors=batch)
    hits = vectors.query_vectors(indexArn=arn, queryVector={"float32": embedding(query)}, topK=min(4,len(candidates)),
                                 filter={"passage": {"$in": list(candidates)}}, returnMetadata=True)
    result["passages"] = [candidates[v["key"]] for v in hits["vectors"] if v["key"] in candidates]
    return result


def safe_pdf(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc.lower() in {
        "arxiv.org", "aclanthology.org", "openreview.net", "openaccess.thecvf.com",
        "proceedings.mlr.press", "papers.nips.cc", "pdfs.semanticscholar.org"}


def pdf_passages(url):
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError
    bucket = os.environ["S3_REPORTS_BUCKET"]
    s3 = client("s3")
    key = "passages/pdf-v1/" + hashlib.sha256(url.encode()).hexdigest() + ".json"
    try:
        return json.load(s3.get_object(Bucket=bucket, Key=key)["Body"])
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("404", "NoSuchKey"):
            raise
    class TrustedRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not safe_pdf(newurl):
                raise ValueError("Unexpected PDF host")
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    with build_opener(TrustedRedirect()).open(Request(url, headers={"User-Agent":"CSMind/1.0"}), timeout=8) as response:
        data = response.read(8_000_001)
    if len(data)>8_000_000 or not data.startswith(b"%PDF-"):
        raise ValueError("Unsupported PDF")
    records = []
    try:
        reader = PdfReader(BytesIO(data))
        for i, page in enumerate(reader.pages[:20], 1):
            text = guard.clean(page.extract_text() or "")[:12000]
            for start in range(0,len(text),1000):
                records.append({"url": f"{url}#page={i}", "location": f"Page {i}", "text": text[start:start+1100]})
    except PyPdfError as exc:
        raise ValueError("Unreadable PDF") from exc
    s3.put_object(Bucket=bucket,Key=key,Body=json.dumps(records).encode(),ContentType="application/json")
    return records


def numerical_support(answer, passages, checks):
    """Require a verifiable quote for each sentence containing a numerical claim."""
    statements = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", answer)
                  if NUMBER.search(URL.sub("", s))]
    for statement in statements:
        numbers = set(NUMBER.findall(URL.sub("", statement)))
        if not isinstance(checks, list) or not any(
            isinstance(check, dict) and check.get("claim") == statement and check.get("supported") is True
            and isinstance(check.get("quote"), str) and check["quote"].strip()
            and numbers <= set(NUMBER.findall(check["quote"]))
            and any(p["url"] == check.get("url") and p["url"] in answer and check["quote"] in p["text"] for p in passages)
            for check in checks):
            return False
    return True
