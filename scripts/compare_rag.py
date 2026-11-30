"""Compare human-graded paired runs: python scripts/compare_rag.py runs.json"""
import json
import statistics
import sys


def score(run, seconds_budget, token_budget):
    # Grade expected facts, so omitting every difficult claim cannot earn full credit.
    facts = run["correct_cited_facts"] / run["expected_facts"]
    speed = min(1, seconds_budget / max(run["seconds"], 0.001))
    economy = min(1, token_budget / max(run["tokens"], 1))
    return 0 if run["unsupported_numbers"] else 100 * (.70 * facts + .15 * speed + .15 * economy)


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as source:
        data = json.load(source)
    for variant in ("abstract", "full_text"):
        runs = [pair[variant] for pair in data["pairs"]]
        print(variant, "mean score", round(statistics.mean(
            score(r, data["seconds_budget"], data["token_budget"]) for r in runs), 2),
            "median seconds", statistics.median(r["seconds"] for r in runs),
            "unsupported numbers", sum(r["unsupported_numbers"] for r in runs))
