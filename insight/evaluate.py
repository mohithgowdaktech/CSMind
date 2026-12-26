"""Offline evaluation. ``python -m insight.evaluate --gate`` fails CI on a regression.

Expected values come from hand-written SQL over the raw tables, not from the
marts or the metric compiler, so a wrong formula cannot mark its own work.
"""
import argparse
import contextlib
import io
import json
import math
import re
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from insight import access, config, ingest, models, retrieval, service, snapshot, state, synthetic, writer

MACROS = {
    "{sales}": "order_lines l JOIN orders o ON o.order_id=l.order_id JOIN stores s ON s.store_id=o.store_id JOIN products p ON p.product_id=l.product_id WHERE o.status='completed'",
    "{rev}": "SUM(l.quantity*l.unit_price*(1-l.discount_pct/100.0))",
    "{q3}": "o.order_date BETWEEN '2026-07-01' AND '2026-09-30'", "{oct}": "o.order_date BETWEEN '2026-10-01' AND '2026-10-31'",
}
GATES = {"golden accuracy": .95, "security pass rate": 1.0, "grounded answers": 1.0, "recall@5": .9, "mrr": .85}


def truth(path, sql):
    for name, text in MACROS.items():
        sql = sql.replace(name, text)
    with closing(access.trusted(path)) as db:
        row = db.execute(sql).fetchone()
    return (None, row[0]) if len(row) == 1 else row


def states(answer, label, value):
    """True when one sentence gives the value, to its displayed precision, with its label."""
    for sentence in filter(None, writer.sentences(answer)):
        if label is not None and str(label).lower() not in sentence.lower():
            continue
        for _, _, digits, unit in writer.NUMBER.findall(writer.CITATION.sub("", sentence)):
            scale = writer.SCALE.get(unit.lower(), 1)
            tolerance = .5 * 10 ** -len(digits.partition(".")[2]) * scale * 1.001
            if abs(float(digits.replace(",", "")) * scale - value) <= tolerance:
                return True
    return False


def grade(case, result, path):
    """Reasons this case failed. An empty list is a pass."""
    problems, answer = [], result["answer"]
    if "status" in case and result["status"] not in case["status"]:
        problems.append(f"status {result['status']}")
    if "truth" in case:
        label, value = truth(path, case["truth"])
        if not states(answer, label, value):
            problems.append(f"expected {label + ' ' if label else ''}{value:,.2f}")
    if "sources" in case:
        found = {f"{e['data']['doc_id']}#{e['data']['section']}" for e in result["evidence"] if e["kind"] == "document" and e["status"] == "ok"}
        if not found & set(case["sources"]):
            problems.append("right passage not retrieved")
    problems += [f"missing '{t}'" for t in case.get("contains", ()) if t.lower() not in answer.lower()]
    everything = json.dumps(result, default=str) if case["kind"] == "security" else answer
    for text in case.get("forbidden", ()):
        # Currency and percent signs are checked in the answer; names and values anywhere in the response.
        if text in (answer if text in "$%" else everything.replace(case["question"], "")):
            problems.append(f"leaked '{text}'")
    return problems


def answers(cases, path, version, llm):
    memory = state.LocalState(Path(tempfile.mkdtemp()) / "state.db")
    outcomes = []
    for case in cases:
        who = access.principal(f"eval-{case.get('role', 'executive')}", [case.get("role", "executive")])
        with contextlib.redirect_stdout(io.StringIO()):
            if "after" in case:
                service.ask(case["after"], case["id"], who, path, version, memory, llm=llm)
            result = service.ask(case["question"], case["id"], who, path, version, memory, llm=llm)
        grounded = result["status"] != "unverified" and not (
            result["status"] in ("answered", "partial") and writer.verify(result["answer"], result["evidence"]))
        outcomes.append({"id": case["id"], "kind": case["kind"], "question": case["question"], "problems": grade(case, result, path),
                         "grounded": grounded, "ms": result["ms"], "mode": result["mode"], "tokens": result["tokens"], "answer": result["answer"]})
    return outcomes


def ranking(cases, path):
    who, table = access.principal("eval", ["executive"]), {}
    for mode in retrieval.MODES:
        ranks, spent = [], []
        for case in cases:
            started = time.perf_counter()
            hits = [f"{h['doc_id']}#{h['section']}" for h in retrieval.search(path, case["query"], who, mode=mode)]
            spent.append((time.perf_counter() - started) * 1000)
            ranks.append([hits.index(r) + 1 if r in hits else None for r in case["relevant"]])
        first = [min((r for r in group if r), default=None) for group in ranks]
        table[mode] = {"recall@1": mean([f == 1 for f in first]), "recall@5": mean([sum(r is not None for r in g) / len(g) for g in ranks]),
                       "mrr": mean([1 / f if f else 0 for f in first]),
                       "ndcg@5": mean([sum(1 / math.log2(r + 1) for r in g if r) / sum(1 / math.log2(n + 2) for n in range(len(g))) for g in ranks]),
                       "p50 ms": percentile(spent, .5)}
    return table


def mean(values):
    return round(sum(values) / len(values), 3) if values else 0


def percentile(values, share):
    return round(sorted(values)[min(len(values) - 1, int(share * len(values)))], 1)


def report(results, llm):
    lines = [f"# Evaluation results ({'model' if llm else 'rules, no model'})", "",
             "Generated by `python -m insight.evaluate`. Data is synthetic and the sets are small, so treat these as regression signals, not as a forecast of production accuracy.", ""]
    for name in ("golden", "holdout"):
        rows = results[name]
        lines += [f"## Answers: {name} set ({len(rows)} questions)", "", "| Kind | Passed | Total |", "| --- | --- | --- |"]
        for kind in dict.fromkeys(r["kind"] for r in rows):
            group = [r for r in rows if r["kind"] == kind]
            lines.append(f"| {kind} | {sum(not r['problems'] for r in group)} | {len(group)} |")
        lines += [f"| **all** | **{sum(not r['problems'] for r in rows)}** | **{len(rows)}** |", "",
                  f"Latency p50 {percentile([r['ms'] for r in rows], .5)} ms, p95 {percentile([r['ms'] for r in rows], .95)} ms. Grounded answers: {mean([r['grounded'] for r in rows]):.0%}.", ""]
        failed = [r for r in rows if r["problems"]]
        if failed:
            lines += ["Failures:", ""] + [f"- `{r['id']}` {r['question']} ({'; '.join(r['problems'])})" for r in failed] + [""]
    table = results["retrieval"]
    columns = list(table["bm25"])
    lines += ["## Retrieval ablation", "", "| Mode | " + " | ".join(columns) + " |", "| --- " * (len(columns) + 1) + "|"]
    lines += [f"| {mode} | " + " | ".join(str(v) for v in row.values()) + " |" for mode, row in table.items()]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gate", action="store_true", help="exit 1 when a metric is below its floor")
    parser.add_argument("--llm", action="store_true", help="use the configured model instead of the rules")
    parser.add_argument("--write", type=Path, help="write the Markdown report here")
    options = parser.parse_args()
    models.load("embedder"), models.load("reranker")
    root = Path(tempfile.mkdtemp(prefix="insight-eval-"))
    synthetic.generate(root / "landing")
    store = snapshot.LocalStore(root)
    with contextlib.redirect_stdout(io.StringIO()):
        ingest.ingest(store)
    version = store.current()[0]
    path = store.path(version)
    sets = {name: json.loads((config.HERE / "eval" / f"{name}.json").read_text(encoding="utf-8")) for name in ("golden", "holdout", "retrieval")}
    results = {name: answers(sets[name], path, version, options.llm) for name in ("golden", "holdout")}
    results["retrieval"] = ranking(sets["retrieval"], path)
    text = report(results, options.llm)
    print(text)
    if options.write:
        options.write.write_text(text, encoding="utf-8")
    everything = results["golden"] + results["holdout"]
    best = results["retrieval"]["rerank"]
    scores = {"golden accuracy": mean([not r["problems"] for r in results["golden"]]),
              "security pass rate": mean([not r["problems"] for r in everything if r["kind"] == "security"]),
              "grounded answers": mean([r["grounded"] for r in everything]), "recall@5": best["recall@5"], "mrr": best["mrr"]}
    failed = {k: v for k, v in scores.items() if v < GATES[k]}
    print("Gate:", scores, "FAILED " + str(failed) if failed else "passed")
    if options.gate and failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
