"""The agent graph: plan, gather in parallel, write, verify.

    plan -> (metrics | sql | documents, in parallel) -> review
         -> investigate -> write -> verify

Two loops are allowed, each at most once: review -> plan when nothing usable
came back, and verify -> write when a number or citation is unsupported. After
that the graph degrades to rules or the template instead of failing.
"""
import operator
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as Late
from contextlib import closing
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send

from app.services import observability, reasoning
from insight import access, config, planner, retrieval, semantic, writer

BUDGET_SECONDS = 24        # API Gateway HTTP APIs stop waiting at 30
TRANSIENT = (OSError, sqlite3.OperationalError)
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="insight-llm")


@dataclass
class Context:
    """Per-request facts. Kept out of the state so no prompt can contain them."""
    who: access.Principal
    path: Any
    run_id: str
    history: list = field(default_factory=list)
    deadline: float = field(default_factory=lambda: time.monotonic() + BUDGET_SECONDS)
    llm: bool = field(default_factory=config.llm_configured)


class State(TypedDict, total=False):
    question: str
    plan: planner.Plan
    planned_by: str
    written_by: str
    plans: int
    drafts: int
    evidence: Annotated[list, operator.add]
    final_evidence: list
    problems: list
    answer: str
    status: str
    trace: Annotated[list, operator.add]
    usage: Annotated[list, operator.add]


class ModelUnavailable(Exception):
    pass


def step(name, started, **detail):
    return {"step": name, "ms": round((time.perf_counter() - started) * 1000), **detail}


def ask_model(context, instruction, data, limit, *, json_object=False, attempts=3):
    """Call the shared CSMind model gateway with backoff, inside the request budget."""
    for attempt in range(attempts):
        remaining = context.deadline - time.monotonic() - 1
        if remaining < 2:
            raise ModelUnavailable("out of time")
        try:
            text, usage = _pool.submit(reasoning.reason, instruction, data, limit, json_object=json_object).result(timeout=min(remaining, 12))
            return text, usage
        except reasoning.ProviderBusy as exc:
            if attempt + 1 == attempts:
                raise ModelUnavailable("provider busy") from exc
            time.sleep(min(.5 * 2 ** attempt, max(0, context.deadline - time.monotonic())))
        except Late as exc:
            raise ModelUnavailable("model timed out") from exc
        except Exception as exc:       # credentials, network, rejected request
            observability.log("insight_model", context.run_id, level="ERROR", error=type(exc).__name__)
            raise ModelUnavailable(type(exc).__name__) from exc
    raise ModelUnavailable("no attempts left")


def plan(state: State, runtime: Runtime[Context]):
    started, context = time.perf_counter(), runtime.context
    outside, inside = semantic.scope(context.path, context.who, state["question"])
    refused = [{"kind": "metric", "label": "Access check", "order": 99, "attempt": state.get("plans", 0) + 1, "status": "denied",
                "error": f"Your access covers {context.who.scope}, not {', '.join(outside)}"}] if outside else []
    if outside and not inside:
        return {"plan": planner.Plan(), "planned_by": "rules", "plans": state.get("plans", 0) + 1, "evidence": refused,
                "trace": [step("Planner", started, by="access check", tasks=0)]}
    known = semantic.catalogue(context.path, context.who)
    usage, detail, chosen = [], {}, None
    if context.llm:
        data = {"question": state["question"], "catalogue": planner.describe(known, context.who),
                "conversation": [{"question": t["question"], "plan": t["plan"]} for t in context.history[-3:]]}
        failures = [e["error"] for e in state.get("evidence", ()) if e["status"] == "failed"]
        if failures:
            data["previous_plan_failed"] = failures[:3]
        for _ in range(2):
            try:
                text, used = ask_model(context, planner.INSTRUCTION, data, 900, json_object=True)
                usage.append(used)
                chosen = planner.usable(planner.parse(text), known)
                break
            except planner.PlanError as exc:
                data["fix_this_error"] = str(exc)[:500]
                detail["repaired"] = str(exc)[:200]
            except ModelUnavailable as exc:
                detail["fallback"] = str(exc)
                break
        else:
            detail["fallback"] = "invalid plan twice"
    by = "model" if chosen else "rules"
    if not chosen:
        names = [] if state["question"].isupper() else planner.strangers(state["question"], vocabulary(context))
        chosen = planner.Plan(outside=names[0][:80]) if names else planner.rules(state["question"], known, context.who, context.history)
    return {"plan": chosen, "planned_by": by, "plans": state.get("plans", 0) + 1, "usage": usage, "evidence": refused,
            "trace": [step("Planner", started, by=by, tasks=len(chosen.metrics) + len(chosen.sql) + len(chosen.documents), **detail)]}


def vocabulary(context):
    return planner.vocabulary(semantic.catalogue(context.path, context.who), retrieval.words(context.path, context.who))


def dispatch(state: State):
    """One parallel worker per task."""
    chosen, attempt = state["plan"], state["plans"]
    sends = [Send("metrics", {"query": q, "order": n, "attempt": attempt}) for n, q in enumerate(chosen.metrics)]
    sends += [Send("sql", {"query": q, "order": n, "attempt": attempt}) for n, q in enumerate(chosen.sql)]
    if chosen.documents:
        sends.append(Send("documents", {"queries": chosen.documents, "order": 0, "attempt": attempt}))
    return sends or "review"


def attempt_tool(work, attempts=3):
    """Run a tool. Transient faults are retried and every failure becomes evidence.

    LangGraph's RetryPolicy raises once its attempts run out, which would end
    the whole run. One failed source should leave a partial answer instead.
    """
    for n in range(attempts):
        try:
            return {"status": "ok", "data": work()}
        except access.Denied as exc:
            return {"status": "denied", "error": str(exc)}
        except access.QueryError as exc:
            return {"status": "failed", "error": str(exc)}
        except TRANSIENT as exc:
            if n + 1 == attempts:
                observability.log("insight_tool", level="ERROR", error=type(exc).__name__)
                return {"status": "failed", "error": "A data source did not respond"}
            time.sleep(.1 * 2 ** n)


def metrics(task, runtime: Runtime[Context]):
    started, context, query = time.perf_counter(), runtime.context, task["query"]

    def work():
        with closing(access.restricted(context.path, context.who)) as db:
            return semantic.execute(db, query, context.who, semantic.catalogue(context.path, context.who))
    result = attempt_tool(work)
    label = ", ".join(semantic.metric(n).label for n in query.metrics) + (f" by {' and '.join(query.dimensions)}" if query.dimensions else "")
    return {"evidence": [{"kind": "metric", "label": label, "order": task["order"], "attempt": task["attempt"], **result}],
            "trace": [step("Metrics analyst", started, task=label, status=result["status"])]}


def sql(task, runtime: Runtime[Context]):
    started, context, query = time.perf_counter(), runtime.context, task["query"]

    def work():
        with closing(access.restricted(context.path, context.who)) as db:
            statement = access.check(query.sql)
            columns, rows, truncated = access.run(db, statement)
        if not rows:
            raise access.QueryError("The custom query returned nothing")
        return {"columns": columns, "rows": rows, "statements": [{"sql": statement, "params": []}],
                "notes": [f"Only the first {access.MAX_ROWS} rows were read."] if truncated else []}
    result = attempt_tool(work)
    return {"evidence": [{"kind": "sql", "label": query.purpose, "order": task["order"], "attempt": task["attempt"], **result}],
            "trace": [step("SQL analyst", started, status=result["status"])]}


def documents(task, runtime: Runtime[Context]):
    started, context = time.perf_counter(), runtime.context

    def work():
        best = {}
        for query in task["queries"]:
            old = "2025 polic" in query.lower() or "previous polic" in query.lower() or "old polic" in query.lower()
            for hit in retrieval.search(context.path, query, context.who, superseded=old):
                if hit["score"] > best.get(hit["chunk_id"], {"score": -1})["score"]:
                    best[hit["chunk_id"]] = hit
        return sorted(best.values(), key=lambda h: -h["score"])[:6]
    result = attempt_tool(work)
    common = {"kind": "document", "attempt": task["attempt"]}
    if result["status"] != "ok":
        evidence = [{**common, "label": "Document search", "order": 0, **result}]
    else:
        evidence = [{**common, "label": f"{h['title']}, {h['section']}", "order": n, "status": "ok", "data": h} for n, h in enumerate(result["data"])]
    return {"evidence": evidence, "trace": [step("Document researcher", started, passages=len(evidence), status=result["status"])]}


def review(state: State):
    """Order parallel results so ids are stable, and drop evidence from an abandoned plan."""
    started, order = time.perf_counter(), {"metric": 0, "sql": 1, "document": 2}
    latest = [e for e in state.get("evidence", ()) if e["attempt"] == state["plans"]]
    latest.sort(key=lambda e: (order[e["kind"]], e["order"]))
    counts, numbered = {}, []
    for item in latest:
        letter = {"metric": "M", "sql": "S", "document": "D"}[item["kind"]]
        counts[letter] = counts.get(letter, 0) + 1
        numbered.append({**item, "id": f"{letter}{counts[letter]}"})
    return {"final_evidence": numbered, "trace": [step("Reviewer", started, usable=sum(e["status"] == "ok" for e in numbered))]}


def after_review(state: State, runtime: Runtime[Context]):
    items = state["final_evidence"]
    failed = any(e["status"] == "failed" for e in items) and not any(e["status"] in ("ok", "denied") for e in items)
    if failed and runtime.context.llm and state["plans"] < 2:
        return "plan"
    return "investigate" if lead(state) else "write"


def lead(state):
    """What the sales data says moved most, as a document query. None when there is nothing to chase."""
    if not state["plan"].documents:
        return None
    for item in state["final_evidence"]:
        if item["kind"] != "metric" or item["status"] != "ok" or not item["data"]["previous_period"]:
            continue
        data = item["data"]
        if data["dimensions"] and data["rows"][0].get(f"{data['metrics'][0]}_change"):
            row = data["rows"][0]
            places = [v for name, values in data["filters"].items() if name not in data["dimensions"] for v in values]
            return f"{' '.join(str(row[d]) for d in data['dimensions'])} {' '.join(places)}, {writer.span(data['period'])}"
    return None


def investigate(state: State, runtime: Runtime[Context]):
    """Second retrieval hop. The first search ran in parallel with the SQL, so it
    could not know which product or region was responsible for the change."""
    started, context, query = time.perf_counter(), runtime.context, lead(state)
    result = attempt_tool(lambda: retrieval.search(context.path, query, context.who, limit=4))
    others = [e for e in state["final_evidence"] if e["kind"] != "document" or e["status"] != "ok"]
    passages = {e["data"]["chunk_id"]: e for e in state["final_evidence"] if e["kind"] == "document" and e["status"] == "ok"}
    found = 0
    for hit in result.get("data", ()):
        known = passages.get(hit["chunk_id"])
        found += known is None
        if known is None or hit["score"] > known["data"]["score"]:
            passages[hit["chunk_id"]] = {"kind": "document", "label": f"{hit['title']}, {hit['section']}", "order": 0, "attempt": state["plans"], "status": "ok", "data": hit}
    ranked = sorted(passages.values(), key=lambda e: -e["data"]["score"])[:6]
    return {"final_evidence": others + [{**e, "id": f"D{n}"} for n, e in enumerate(ranked, 1 + sum(o["kind"] == "document" for o in others))],
            "trace": [step("Investigator", started, task=query, found=found, status=result["status"])]}


def write(state: State, runtime: Runtime[Context]):
    started, context, items = time.perf_counter(), runtime.context, state["final_evidence"]
    drafts, usage, detail = state.get("drafts", 0) + 1, [], {}
    clarification = state["plan"].clarification
    if state["plan"].outside:
        return {"answer": writer.OUTSIDE.format(name=state["plan"].outside), "written_by": state["planned_by"], "drafts": drafts, "status": "out_of_scope",
                "trace": [step("Writer", started)]}
    if clarification and not items:
        return {"answer": clarification, "written_by": "model", "drafts": drafts, "status": "clarify", "trace": [step("Writer", started)]}
    text, by = None, "template"
    if context.llm and drafts <= 2 and any(e["status"] == "ok" for e in items):
        try:
            text, used = ask_model(context, writer.INSTRUCTION, writer.payload(state["question"], items, state.get("problems"), context.history), 700)
            usage.append(used)
            by = "model"
        except ModelUnavailable as exc:
            detail["fallback"] = str(exc)
    if text is None:
        text = writer.template(items)
    return {"answer": text, "written_by": by, "drafts": drafts, "usage": usage, "trace": [step("Writer", started, by=by, **detail)]}


def verify(state: State, runtime: Runtime[Context]):
    started = time.perf_counter()
    if state.get("status") == "out_of_scope":
        return {"problems": [], "trace": [step("Verifier", started, problems=0)]}
    # Figures can be right and still belong to someone else, so names are checked too.
    unknown = planner.strangers(writer.CITATION.sub("", state["answer"]), vocabulary(runtime.context)) if state["written_by"] == "model" and state.get("status") != "clarify" else []
    asked = next((n for n in unknown if re.search(rf"\b{re.escape(n)}\b", state["question"], re.I)), None)
    if asked:
        return {"problems": [], "status": "out_of_scope", "answer": writer.OUTSIDE.format(name=asked),
                "trace": [step("Verifier", started, problems=1, reasons=[f"No data about {asked}"])]}
    empty = state["written_by"] == "template" and state["answer"] == writer.NO_ANSWER
    problems = [] if empty or state.get("status") == "clarify" else writer.verify(state["answer"], state["final_evidence"]) + [f"{n} is not named in any evidence" for n in unknown]
    statuses = {e["status"] for e in state["final_evidence"]}
    # Only "clarify" is final. Any other status belongs to an earlier, rejected draft.
    status = "clarify" if state.get("status") == "clarify" else ("no_evidence" if empty else "answered" if statuses == {"ok"} else "partial" if "ok" in statuses else "denied" if "denied" in statuses else "no_evidence")
    return {"problems": problems, "status": status, "trace": [step("Verifier", started, problems=len(problems), **({"reasons": problems[:4]} if problems else {}))]}


def after_verify(state: State):
    if not state["problems"]:
        return END
    # Draft 2 is the model's correction and draft 3 is always the template.
    return "write" if state["written_by"] == "model" and state["drafts"] < 3 else "withhold"


def withhold(state: State):
    """Last resort. Unreachable unless the template itself has a defect."""
    return {"answer": "I could not verify an answer to this question. The evidence is listed below.", "status": "unverified"}


@lru_cache
def build():
    graph = StateGraph(State, context_schema=Context)
    for name, node in dict(plan=plan, metrics=metrics, sql=sql, documents=documents, review=review, investigate=investigate, write=write, verify=verify, withhold=withhold).items():
        graph.add_node(name, node)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", dispatch, ["metrics", "sql", "documents", "review"])
    for worker in ("metrics", "sql", "documents"):
        graph.add_edge(worker, "review")
    graph.add_conditional_edges("review", after_review, ["plan", "investigate", "write"])
    graph.add_edge("investigate", "write")
    graph.add_edge("write", "verify")
    graph.add_conditional_edges("verify", after_verify, ["write", "withhold", END])
    graph.add_edge("withhold", END)
    return graph.compile()


def run(question, context):
    return build().invoke({"question": question, "evidence": [], "trace": [], "usage": []}, context=context, config={"recursion_limit": 25})
