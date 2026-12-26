"""One question from start to finish: memory, graph, audit and metrics."""
import time
from uuid import uuid4

from app.services import observability
from insight import graph


def ask(question, thread, who, path, version, memory, *, llm=None):
    run_id, started = str(uuid4()), time.perf_counter()
    context = graph.Context(who=who, path=path, run_id=run_id, history=memory.recall(who.user, thread))
    if llm is not None:
        context.llm = llm
    record = {"run_id": run_id, "role": who.role, "scope": who.scope, "question": question, "snapshot": version}
    try:
        state = graph.run(question, context)
    except Exception as exc:
        memory.append(who.user, {**record, "status": "error", "error": type(exc).__name__})
        observability.log("insight_ask", run_id, level="ERROR", error=type(exc).__name__)
        observability.metric("InsightErrors", 1)
        raise
    evidence, elapsed = state["final_evidence"], round((time.perf_counter() - started) * 1000)
    tokens = {side: sum(u.get(f"{side}Tokens") or 0 for u in state["usage"]) for side in ("input", "output")}
    # The audit write comes first: an answer that cannot be recorded is not returned.
    memory.append(who.user, {
        **record, "status": state["status"], "planned_by": state["planned_by"], "written_by": state["written_by"],
        "sql": [s for e in evidence if e["status"] == "ok" and e["kind"] != "document" for s in e["data"]["statements"]],
        "documents": sorted({e["data"]["doc_id"] for e in evidence if e["kind"] == "document" and e["status"] == "ok"}),
        "denied": [e["error"] for e in evidence if e["status"] == "denied"], "tokens": tokens, "ms": elapsed})
    if state["status"] not in ("clarify", "out_of_scope"):
        memory.remember(who.user, thread, {"question": question, "plan": state["plan"].model_dump(mode="json")})
    observability.log("insight_ask", run_id, status=state["status"], planned_by=state["planned_by"], written_by=state["written_by"],
                      drafts=state["drafts"], question_chars=len(question), evidence=len(evidence), ms=elapsed)
    observability.metric("InsightLatency", elapsed, "Milliseconds")
    observability.metric("InsightTokens", sum(tokens.values()))
    observability.metric("InsightDegraded", int(context.llm and "rules" == state["planned_by"] or context.llm and state["written_by"] == "template"))
    return {"run_id": run_id, "thread_id": thread, "status": state["status"], "answer": state["answer"],
            "mode": {"planner": state["planned_by"], "writer": state["written_by"]}, "snapshot": version,
            "evidence": [{k: v for k, v in e.items() if k not in ("order", "attempt")} for e in evidence],
            "trace": state["trace"], "tokens": tokens, "ms": elapsed}
