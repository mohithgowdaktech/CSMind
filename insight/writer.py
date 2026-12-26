"""Writes the answer from evidence, and checks every number in it.

``template`` needs no model. ``verify`` applies to both writers: each sentence
that states a number must cite evidence that contains that number. A model
answer that fails twice is replaced by the template, so an ungrounded figure is
never returned.
"""
import json
import re
from datetime import date

from insight import semantic

INSTRUCTION = """You are the writing agent of a retail analytics platform. Answer the question for a business reader, using only the evidence.
- Lead with the direct answer. Use at most 6 short sentences, plain words and no headings.
- End every sentence that uses evidence with its id in square brackets, such as [M1] or [D2]. Use only ids that exist.
- Copy figures from the evidence. You may round them. Do not calculate new figures.
- Sales tables are the source of record. If a document states a different figure, use the table and say the document is preliminary.
- A document gives a reported reason. Say "reported", and do not claim proof of cause.
- All sales data belongs to Harbour & Pine. Never present it as the results of another company, even if the question names one.
- If evidence is missing, denied or incomplete, say so plainly.
Return the answer text only."""

NO_ANSWER = "I could not find data or documents that answer this question."
OUTSIDE = "I can't answer about {name}. I only have data for Harbour & Pine, a fictional retailer used as a sample, and no live market or company data."
CITATION = re.compile(r"\[([MDS]\d+)\]")
NUMBER = re.compile(r"(?<![\w.])(-?)(\$?)(\d[\d,]*(?:\.\d+)?)(?:\s?(%|percent\b|percentage points?\b|points?\b|million\b|thousand\b|billion\b|[mMkKbB]\b))?")
RISING = re.compile(r"\b(up|rose|risen|increased|grew|grown|higher|gained|climbed)\b", re.I)
FALLING = re.compile(r"\b(down|fell|fallen|decreased|declined|dropped|lower|lost|shrank|slipped)\b", re.I)
SCALE = {"million": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3, "billion": 1e9, "b": 1e9}


def show(value, unit):
    if value is None:
        return "not available"
    if unit == "percent":
        return f"{value * 100:.1f}%"
    if unit == "currency":
        return f"${value / 1e6:.2f} million" if abs(value) >= 1e6 else f"${value:,.0f}" if abs(value) >= 1000 else f"${value:,.2f}"
    return f"{value:,.0f}"


def span(period):
    start, end = map(date.fromisoformat, period)
    if start.day == 1 and end == semantic.month_end(end):
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        if months == 1:
            return start.strftime("%B %Y")
        if months == 3 and start.month % 3 == 1:
            return f"Q{start.month // 3 + 1} {start.year}"
        if months == 12 and start.month == 1:
            return str(start.year)
    return f"{start.day} {start:%B %Y} to {end.day} {end:%B %Y}"


def change(row, name):
    """'down 21.3% from $80,368', or None without a comparison."""
    unit, before, now = semantic.metric(name).unit, row.get(f"{name}_previous"), row.get(name)
    if before is None or now is None:
        return None
    delta = now - before
    word = "up" if delta > 0 else "down"
    if unit == "percent":
        return "level with" + f" {show(before, unit)}" if abs(delta) < .0005 else f"{word} {abs(delta) * 100:.1f} points from {show(before, unit)}"
    if not before:
        return f"up from {show(before, unit)}"
    return f"level with {show(before, unit)}" if abs(delta / before) < .0005 else f"{word} {abs(delta / before) * 100:.1f}% from {show(before, unit)}"


def table_sentences(item):
    data, tag = item["data"], f"[{item['id']}]"
    rows, dimensions, names = data["rows"], data["dimensions"], data["metrics"]
    scope = ", ".join(v for values in data["filters"].values() for v in values)
    when = span(data["period"]) + (f" for {scope}" if scope else "")
    lines = []
    if not dimensions:
        for name in names:
            moved = change(rows[0], name)
            lines.append(f"{semantic.metric(name).label} was {show(rows[0][name], semantic.metric(name).unit)} in {when}"
                         + (f", {moved} in {span(data['previous_period'])}" if moved else "") + f" {tag}.")
        return lines + [f"{note} {tag}" for note in data["notes"]]

    def named(row):
        return " / ".join(str(row[d]) for d in dimensions)
    lead = names[0]
    label, unit = semantic.metric(lead).label, semantic.metric(lead).unit
    if any(d in semantic.TIME for d in dimensions):
        valued = [r for r in rows if r[lead] is not None]
        high, low = max(valued, key=lambda r: r[lead]), min(valued, key=lambda r: r[lead])
        lines.append(f"{label} in {when} peaked at {show(high[lead], unit)} in {named(high)} and was lowest at {show(low[lead], unit)} in {named(low)} {tag}.")
    elif data["previous_period"]:
        moves = [r[f"{lead}_change"] or 0 for r in rows]
        first, moved = rows[0], moves[0]
        extreme = moved == (min(moves) if moved < 0 else max(moves))      # false for "biggest rise" when everything fell
        lines.append(f"The {'largest' if extreme else 'smallest'} {'fall' if moved < 0 else 'rise'} in {label.lower()} by {' and '.join(dimensions)} was {named(first)}: {show(first[lead], unit)}, {change(first, lead) or 'with no earlier figure'} {tag}.")
        for row in rows[1:3]:
            if change(row, lead):
                lines.append(f"{named(row)} was {show(row[lead], unit)}, {change(row, lead)} {tag}.")
        total = data["totals"].get(lead)
        if total and total[1] is not None and abs(total[0] - total[1]) > 0:
            share = first[f"{lead}_change"] / (total[0] - total[1])
            if .1 <= share <= 1:
                lines.append(f"{named(first)} alone accounts for {share * 100:.0f}% of the net change {tag}.")
    else:
        listed = "; ".join(f"{named(r)} {show(r[lead], unit)}" for r in rows[:5])
        lines.append(f"{label} in {when}: {listed} {tag}.")
        for name in names[1:]:
            lines.append(f"{semantic.metric(name).label} for {named(rows[0])} was {show(rows[0][name], semantic.metric(name).unit)} {tag}.")
    return lines + [f"{note} {tag}" for note in data["notes"]]


def template(evidence):
    """A plain answer built only from evidence values."""
    lines = []
    for item in evidence:
        if item["status"] != "ok":
            continue
        if item["kind"] == "metric":
            lines += table_sentences(item)
        elif item["kind"] == "sql":
            row = item["data"]["rows"][0]
            lines.append("The custom query returned " + ", ".join(f"{c} {v}" for c, v in zip(item["data"]["columns"], row)) + f" [{item['id']}].")
    passages = [e for e in evidence if e["kind"] == "document" and e["status"] == "ok"]
    # Weak passages are kept as evidence for the reader but not quoted as an answer.
    for item in [p for p in passages if p["data"]["score"] >= .3][:2]:
        lines.append(f"{item['data']['title']} ({item['data']['section']}) reports: \"{item['data']['text']}\" [{item['id']}]")
    failures = list(dict.fromkeys(e["error"] for e in evidence if e["status"] != "ok"))
    lines += [f"{'Not shown' if any(e['status'] == 'denied' and e['error'] == f for e in evidence) else 'Not available'}: {f}." for f in failures]
    return "\n".join(lines) or NO_ANSWER


def brief(evidence):
    """Evidence in the compact form the model sees."""
    compact = []
    for item in evidence:
        entry = {"id": item["id"], "kind": item["kind"], "status": item["status"]}
        if item["status"] != "ok":
            entry["problem"] = item["error"]
        elif item["kind"] == "metric":
            data = item["data"]
            units = {n: semantic.metric(n).unit for n in data["metrics"]}
            entry |= {"units": units, "filters": data["filters"], "period": data["period"], "compared_with": data["previous_period"],
                      "rows": [readable(r, data) for r in data["rows"][:15]], "ranking": data["ranking"], "notes": data["notes"]}
        elif item["kind"] == "sql":
            entry |= {"purpose": item["label"], "columns": item["data"]["columns"], "rows": item["data"]["rows"][:15]}
        else:
            entry |= {k: item["data"][k] for k in ("title", "section", "date", "text")}
        compact.append(entry)
    return compact


def readable(row, data):
    shown = {d: row[d] for d in data["dimensions"]}
    for name in data["metrics"]:
        shown[name] = show(row[name], semantic.metric(name).unit)
        if change(row, name):
            shown[f"{name}_change"] = change(row, name)
    return shown


# --- verification --------------------------------------------------------

def figures(value):
    """Every number a piece of evidence supports, in absolute terms."""
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        yield abs(value)
    elif isinstance(value, str):
        for _, _, digits, unit in NUMBER.findall(value):
            yield float(digits.replace(",", "")) * SCALE.get(unit.lower(), 1)
        yield from (float(n) for n in re.findall(r"\d+", value))
    elif isinstance(value, dict):
        for part in value.values():
            yield from figures(part)
    elif isinstance(value, (list, tuple)):
        for part in value:
            yield from figures(part)


def directions(items):
    """The directions of change that the cited comparisons contain."""
    moves = [row.get(f"{name}_change") for e in items if e["kind"] == "metric" and e["data"]["previous_period"]
             for row in e["data"]["rows"] for name in e["data"]["metrics"]]
    return {"up" if m > 0 else "down" for m in moves if m}


def supported(item):
    data = item["data"]
    if item["kind"] != "metric":
        pool = set(figures({k: v for k, v in data.items() if k not in ("score", "statements", "chunk_id")}))
        return pool | {v * 100 for v in pool if item["kind"] == "sql"}
    pool = set(figures([data["period"], data["previous_period"], data["notes"], data["filters"]])) | {len(data["rows"])}
    pool |= set(figures([[row[d] for d in data["dimensions"]] for row in data["rows"]]))
    for name in data["metrics"]:
        factor = 100 if semantic.metric(name).unit == "percent" else 1
        for row in data["rows"]:
            now, before = row.get(name), row.get(f"{name}_previous")
            pool |= {abs(v) * factor for v in (now, before) if v is not None}
            if now is not None and before is not None:
                pool.add(abs(now - before) * factor)
                if before and factor == 1:
                    pool.add(abs(now / before - 1) * 100)
        total = data["totals"].get(name)
        if total:
            pool |= {abs(v) for v in total if v is not None}
            if total[1] is not None and total[0] != total[1]:
                pool |= {abs(total[0] - total[1])} | {abs(r[f"{name}_change"] / (total[0] - total[1])) * 100 for r in data["rows"] if r.get(f"{name}_change") is not None}
                if total[1]:
                    pool.add(abs(total[0] / total[1] - 1) * 100)
    return pool


def sentences(text):
    """Sentences, with None between paragraphs. A trailing citation stays with its sentence."""
    found = []
    for paragraph in re.split(r"\n+", text):
        paragraph = re.sub(r"([.!?]\"?)\s*((?:\[[MDS]\d+\]\s*)+)", r" \2\1 ", paragraph)
        found += [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\"$])", paragraph) if s.strip()] + [None]
    return found


def verify(answer, evidence):
    """Problems that stop an answer from being returned. An empty list passes."""
    usable = {e["id"]: e for e in evidence if e["status"] == "ok"}
    if not usable:
        return []
    problems = []
    cited = set(CITATION.findall(answer))
    if not cited:
        problems.append("The answer cites no evidence")
    problems += [f"[{i}] does not exist" for i in sorted(cited - set(usable))]
    parts, following = [], []
    for sentence in reversed(sentences(answer)):      # an uncited sentence belongs to the next citation in its paragraph
        if sentence is None:
            following = []
            continue
        following = [i for i in CITATION.findall(sentence) if i in usable] or following
        parts.append((sentence, following))
    for sentence, ids in reversed(parts):
        pool = set().union(*(supported(usable[i]) for i in ids)) if ids else set()
        plain = re.sub(r"\bQ[1-4]\b", "", CITATION.sub("", sentence))
        for _, _, digits, unit in NUMBER.findall(plain):
            scale = SCALE.get(unit.lower(), 1)
            decimals = len(digits.partition(".")[2])
            value, tolerance = float(digits.replace(",", "")) * scale, .5 * 10 ** -decimals * scale * 1.0001
            if not decimals and scale == 1 and value >= 1000 and digits.endswith("00"):     # "about 63,200"
                tolerance = 50.0
            if not any(abs(value - known) <= tolerance for known in pool):
                problems.append(f"{digits}{' ' + unit if unit else ''} is not in " + (", ".join(ids) if ids else "any cited evidence"))
        # Right numbers with the wrong direction are the most misleading error.
        cited_items = [usable[i] for i in ids]
        if cited_items and all(e["kind"] == "metric" for e in cited_items) and (known := directions(cited_items)):
            for word, pattern in (("up", RISING), ("down", FALLING)):
                if pattern.search(plain) and word not in known:
                    problems.append(f"{', '.join(ids)} contains no {'rise' if word == 'up' else 'fall'}")
    return problems


def payload(question, evidence, problems, history):
    data = {"question": question, "evidence": brief(evidence)}
    if history:
        data["earlier_questions"] = [t["question"] for t in history]
    if problems:
        data["fix_these_problems"] = problems[:8]
    return json.loads(json.dumps(data, default=str))
