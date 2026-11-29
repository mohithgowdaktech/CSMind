import re
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree as ET


def search(topic, broaden=False):
    words = re.findall(r"[^\W_]+", topic, re.UNICODE)
    if not words:
        raise ValueError("Enter a topic with at least one word")
    terms = " OR ".join("all:" + w for w in words) if broaden else 'all:"' + " ".join(words) + '"'
    params = urlencode({"search_query": f"cat:cs.* AND ({terms})", "max_results": 10})
    with urlopen("https://export.arxiv.org/api/query?" + params, timeout=15) as response:
        root = ET.fromstring(response.read())
    ns = {"a": "http://www.w3.org/2005/Atom"}
    papers = []
    for entry in root.findall("a:entry", ns):
        fields = {k: " ".join(entry.findtext("a:" + k, "", ns).split())
                  for k in ("id", "title", "summary")}
        if "arxiv.org/api/errors" in fields["id"]:
            raise ValueError("arXiv rejected the search")
        if all(fields.values()):
            papers.append(fields)
    return papers


def quality_gate(papers):
    unique = {p["id"]: p for p in papers if p.get("id") and p.get("summary")}
    return {"papers": list(unique.values()), "paper_count": len(unique),
            "sufficient": len(unique) >= 5}


def classify(event):
    if event.get("paper_key"):
        return "paper_upload"
    return "existing_topic" if event.get("known_topic") else "new_topic"
