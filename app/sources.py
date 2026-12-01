"""Public research metadata used by ingestion and the search action group."""
import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree.ElementTree import ParseError

from app.research import search


def fetch(url, params=None, headers=None):
    if params:
        url += "?" + urlencode(params)
    request = Request(url, headers={"User-Agent": "CSMind/1.0 (student research tool)", **(headers or {})})
    with urlopen(request, timeout=8) as response:
        return json.load(response)


def paper_repositories(paper_id):
    match = re.fullmatch(r"https?://arxiv\.org/abs/(\d{4}\.\d{4,5})(?:v\d+)?", paper_id)
    if not match:
        return []
    try:
        result = fetch("https://paperswithcode.co/api/v1/papers/arxiv/" + match[1],
                       {"include_resources": "true"})
    except HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    repos = []
    for item in result["repositories"][:3]:
        url = item["url"]
        repo = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/?", url or "")
        if not repo:
            continue
        record = {"url": url, "official": item["is_official"], "source": "Papers with Code"}
        try:
            metadata = fetch("https://api.github.com/repos/" + repo[1])
            record["stars"] = metadata["stargazers_count"]
        except (URLError, TimeoutError):
            record["github_status"] = "unavailable"
        repos.append(record)
    return repos


def semantic(topic, key=None):
    result = fetch("https://api.semanticscholar.org/graph/v1/paper/search", {
        "query": topic, "limit": 4, "fields": "title,url,abstract,externalIds,openAccessPdf"},
        {"x-api-key": key} if key else {})
    papers = []
    for row in result["data"]:
        if not row.get("url") or not row.get("title"):
            continue
        ids = row.get("externalIds") or {}
        arxiv = ids.get("ArXiv", "")
        url = "https://arxiv.org/abs/" + arxiv if re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", arxiv) else row["url"]
        papers.append({"id": url[:500], "title": row["title"][:240], "summary": (row.get("abstract") or "")[:1600],
                       "doi": (ids.get("DOI") or "").lower()[:200],
                       "pdf": ((row.get("openAccessPdf") or {}).get("url") or "")[:1500]})
    return papers


def wikipedia(topic):
    result = fetch("https://en.wikipedia.org/w/api.php", {
        "action": "query", "format": "json", "list": "search", "srsearch": topic, "srlimit": 3})
    return [{"id": f"https://en.wikipedia.org/?curid={r['pageid']}", "title": r["title"],
             "summary": html.unescape(re.sub(r"<[^>]+>", "", r["snippet"]))}
            for r in result["query"]["search"]]


def live(topic, *, include_scholar=True):
    results, unavailable = [], []
    with ThreadPoolExecutor(max_workers=3) as pool:
        requests = [
            ("arXiv", pool.submit(scholarly_search, topic)),
            ("Wikipedia", pool.submit(wikipedia, topic)),
        ]
        if include_scholar:
            requests.insert(1, ("Semantic Scholar", pool.submit(semantic, topic)))
        for name, request in requests:
            try:
                results.extend(request.result()[:4])
            except (URLError, TimeoutError, ValueError, KeyError, ParseError) as exc:
                unavailable.append(f"{name}: {type(exc).__name__}")
    return results, unavailable


def scholarly_search(topic):
    topic = re.sub(r"\bevidence gap\b", "", topic, flags=re.I).strip() or topic
    focused = search(topic, focused=True)
    return focused or search(topic, broaden=True)
