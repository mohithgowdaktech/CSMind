"""Public research metadata used by ingestion and the search action group."""
import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from xml.etree.ElementTree import ParseError

from app.research import search
from app.services import guard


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
        papers.append({"id": url[:500], "title": guard.sanitize(row["title"], 240),
                       "summary": guard.sanitize(row.get("abstract") or "", 1600),
                       "doi": (ids.get("DOI") or "").lower()[:200],
                       "pdf": ((row.get("openAccessPdf") or {}).get("url") or "")[:1500]})
    return papers


def crossref(topic, contact):
    from app.services.fulltext import safe_pdf
    response = fetch("https://api.crossref.org/works", {"query.bibliographic": topic,
                     "rows": 4, "select": "DOI,title,abstract"})
    papers = []
    for row in response["message"]["items"]:
        if not row.get("title") or not row.get("DOI"):
            continue
        doi = row["DOI"].lower()
        paper = {"id": "https://doi.org/" + doi, "doi": doi, "title": guard.sanitize(row["title"][0], 240),
                 "summary": guard.sanitize(html.unescape(re.sub(r"<[^>]+>", " ", row.get("abstract") or "")), 1600),
                 "source": "Crossref", "pdf": ""}
        if len(papers) < 2:
            try:
                oa = fetch("https://api.unpaywall.org/v2/" + quote(doi, safe="/"), {"email": contact})
                locations = [oa.get("best_oa_location")] + (oa.get("oa_locations") or [])
                paper["oa_status"] = oa.get("oa_status") or "unknown"
                for loc in filter(None, locations):
                    url = loc.get("url_for_pdf") or ""
                    landing = loc.get("url_for_landing_page") or loc.get("url") or ""
                    if landing.startswith("https://"):
                        paper.setdefault("oa_landing", landing[:1500])
                    for link in (url, landing):
                        match = re.fullmatch(r"https?://arxiv\.org/(?:pdf|abs)/(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?", link)
                        if match:
                            paper["id"] = "https://arxiv.org/abs/" + match[1]
                            paper["pdf"] = "https://arxiv.org/pdf/" + match[1]
                            break
                    if url and safe_pdf(url) and not paper["pdf"]:
                        paper["pdf"] = url[:1500]
                    if "arxiv.org/abs/" in paper["id"]:
                        break
            except HTTPError as exc:
                paper["oa_status"] = f"Unpaywall HTTP {exc.code}"
            except (URLError, TimeoutError, ValueError):
                paper["oa_status"] = "Unpaywall unavailable"
        papers.append(paper)
    return papers


def wikipedia(topic):
    result = fetch("https://en.wikipedia.org/w/api.php", {
        "action": "query", "format": "json", "list": "search", "srsearch": topic, "srlimit": 3})
    return [{"id": f"https://en.wikipedia.org/?curid={r['pageid']}", "title": guard.sanitize(r["title"], 240),
             "summary": guard.clean(html.unescape(re.sub(r"<[^>]+>", "", r["snippet"])))}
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
