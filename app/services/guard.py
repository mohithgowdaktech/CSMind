"""Defences for text that reaches a prompt from an untrusted source.

Titles, abstracts and passages come from third-party sites and can contain
text aimed at the model rather than at the reader. Two things reduce what
such text can do:

* ``clean`` removes characters that let displayed text differ from the bytes
  the model sees - bidirectional overrides, zero-width joiners and control
  characters - and collapses whitespace so a passage cannot be padded into a
  wall of instructions.
* ``unsupported`` detects citations the model invented. The evaluator already
  fails an answer that cites nothing retrieved; this fails an answer that
  cites somewhere that was never retrieved, which is how injected text would
  try to smuggle a source into the report.

Normalisation is deliberately tolerant: arXiv version suffixes, URL fragments
and trailing slashes differ between a stored source and a correct citation,
and a false positive here silently zeroes a good report.
"""
import re
from urllib.parse import urlsplit, urlunsplit

# C0/C1 controls, zero-width and joiner marks, bidirectional overrides and the
# byte-order mark, including the directional isolates (U+2066-U+2069) and the
# Arabic letter mark, which reorder displayed text like the overrides do.
# None of these carry meaning in scholarly text.
INVISIBLE = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f"
    "\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]"
)
WHITESPACE = re.compile(r"\s+")
URL = re.compile(r"https?://[^\s<>()\[\]\"']+")
TRAILING = ".,;:!?"

# Fields on a retrieved source or passage that a correct citation may use.
CITABLE = ("id", "url", "pdf", "oa_landing")


def clean(text):
    """Normalise untrusted text without changing its length budget."""
    if not isinstance(text, str):
        return ""
    return WHITESPACE.sub(" ", INVISIBLE.sub("", text)).strip()


def sanitize(text, limit):
    """Normalise untrusted text and cap it at ``limit`` characters."""
    return clean(text)[:limit]


def urls(text):
    """Absolute URLs mentioned in a block of text."""
    return {match.rstrip(TRAILING) for match in URL.findall(text or "")}


def normalise(url):
    """Reduce a URL to the form a citation is compared in."""
    parts = urlsplit(url.strip().rstrip(TRAILING))
    base = urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), "", ""))
    if parts.netloc.lower().endswith("arxiv.org") and parts.path.startswith("/abs/"):
        # A citation may name a version that the stored identifier omits.
        base = re.sub(r"v\d+$", "", base)
    return base


def allowed(sources):
    """Every URL a correct answer is permitted to cite."""
    permitted = set()
    for source in sources or ():
        if not isinstance(source, dict):
            continue
        for field in CITABLE:
            value = source.get(field)
            if isinstance(value, str) and value.startswith("http"):
                permitted.add(normalise(value))
    return permitted


def unsupported(answer, sources):
    """Citations in ``answer`` that no retrieved source supports."""
    permitted = allowed(sources)
    return sorted(url for url in urls(answer) if normalise(url) not in permitted)
