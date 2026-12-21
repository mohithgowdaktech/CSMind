import hashlib
import json
import os
import unittest
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import MagicMock, patch

from app.services import reasoning, vector_store
from lambdas import showcase

PAPER = {"id": "https://arxiv.org/abs/2401.00001", "title": "Attention", "summary": "A memory comparison."}
NEW = {"id": "https://arxiv.org/abs/2402.00002", "title": "Follow-up", "summary": "Measures peak memory."}
STATE = json.loads((Path(__file__).resolve().parents[1] / "stepfunctions/hybrid_research.json").read_text())


def branch(state, event):
    for test in state["Choices"]:
        value = event
        for part in test["Variable"][2:].split("."):
            value = value[part]
        if "StringEquals" in test and value == test["StringEquals"]:
            return test["Next"]
        if "NumericEquals" in test and value == test["NumericEquals"]:
            return test["Next"]
        if "NumericGreaterThanEquals" in test and value >= test["NumericGreaterThanEquals"]:
            return test["Next"]
    return state["Default"]


class HybridWorkflow(unittest.TestCase):
    def run_research(self, scores, cached):
        reviews = iter(scores)
        def reason(instruction, data, limit, **options):
            if "Judge whether" in instruction:
                return json.dumps({"score": next(reviews), "reason": "test review", "query": "measured peak memory"}), {"inputTokens": 40}
            if "Classify the supplied records" in instruction:
                return '{"route":"cached","query":"attention","reason":"check corpus"}', {}
            if "scholarly search" in instruction:
                return data["gap"], {}
            if "Select up to five" in instruction:
                return "[1,2]", {}
            return "Sources " + " ".join(p["id"] for p in data["sources"]), {}
        event = {"run_id": "test", "topic": "efficient attention", "channel": "api"}
        from app.services.fulltext import retrieve
        handlers = {"Evidence": retrieve, "Supervisor": showcase.supervisor, "Rag": showcase.rag, "WebSearch": showcase.web_search,
                    "Actions": showcase.draft, "Evaluator": showcase.evaluate, "Finish": showcase.finish}
        aws = MagicMock()
        with (patch.dict(os.environ, S3_REPORTS_BUCKET="reports",
                         DYNAMO_PAPERS_TABLE="papers", DYNAMO_REPORTS_TABLE="reports"),
              patch.object(reasoning, "reason", side_effect=reason),
              patch.object(vector_store, "nearest", return_value=[PAPER] if cached else []),
              patch.object(vector_store, "index_sources", return_value=1),
              patch.object(showcase.sources, "live", return_value=([NEW], [])) as search,
              patch("app.services.fulltext.load_paper", return_value=[]), patch("app.services.fulltext.pdf_passages", return_value=[]),
              patch.object(showcase, "save_session"), patch.object(showcase, "save_report") as save,
              patch.object(showcase, "client", return_value=aws), patch("lambdas.workflow.client", return_value=aws),
              patch("lambdas.workflow.get", return_value="report")):
            start = STATE["States"][STATE["StartAt"]]
            name = start["Next"]
            for _ in range(35):
                state = STATE["States"][name]
                if name == "RetryScholar":
                    self.assertEqual(event["scholar"]["attempt"], 0)
                    self.assertEqual(event["search_query"], "measured peak memory")
                    event["scholarResponse"] = {"scholar": {"status": "checked", "papers": []}}
                    name = state["Next"]
                    continue
                if name == "UnwrapScholar":
                    event["scholar"] = event["scholarResponse"]["scholar"]
                    name = state["Next"]
                    continue
                if state["Type"] == "Parallel":
                    source = state["Branches"][0]
                    if branch(source["States"][source["StartAt"]], event) != "UseCache":
                        event = showcase.web_search(event, None)
                    event["scholar"] = {"status":"checked","papers":[]}
                    name = STATE["States"][state["Next"]]["Next"]
                    continue
                if state["Type"] == "Choice":
                    name = branch(state, event)
                    continue
                if state["Type"] == "Pass":
                    event[state["ResultPath"][2:]] = state["Result"]
                else:
                    handler = handlers[state["Resource"][2:-4]]
                    event = handler(event, None)
                if state.get("End"):
                    break
                name = state["Next"]
            else:
                self.fail("workflow did not terminate")
            save.assert_called_once()
            self.assertEqual(len(event["reviews"]), len(scores))
            self.assertEqual(search.call_count, int(not cached) + len(scores) - 1)
            if len(scores) > 1:
                self.assertEqual(search.call_args.args, ("measured peak memory",))
            return event

    def test_empty_corpus_uses_live_sources(self):
        self.assertEqual(self.run_research([0.7], False)["status"], "ready")

    def test_cache_hit_avoids_live_calls(self):
        self.assertEqual(self.run_research([0.8], True)["attempts"], 1)

    def test_retry_delivers_revised_answer(self):
        self.assertEqual(self.run_research([0.6, 0.9], True)["status"], "ready")

    def test_two_failures_flag_review(self):
        self.assertEqual(self.run_research([0.3, 0.5], False)["status"], "review_required")

    def test_missing_citations_override_high_score(self):
        with (patch.object(reasoning, "reason",
                return_value=('{"score":1,"reason":"ok","query":"evidence"}', {}))):
            event = showcase.evaluate({"papers": [PAPER], "topic": "t", "answer": "Unsupported",
                                       "run_id": "job", "attempt": 1, "usage": []}, None)
        self.assertEqual(event["evaluation"]["score"], 0)

    def test_remarks_reach_revision_and_can_block_delivery(self):
        states = STATE["States"]
        revise = states["ResearchUserFeedback"]
        self.assertEqual((revise["Next"], revise["ResultPath"], revise["Result"]), ("DraftReport", "$.attempt", 1))
        remark = "Explain the dataset split with a citation"
        event = {"run_id": "job", "attempt": 1, "topic": "attention", "papers": [PAPER],
                 "answer": "Earlier answer", "usage": [], "human": {"action": "research", "feedback": remark}}
        for addressed, route in [(False, "RetryWithEvidenceGap"), (True, "SaveReport")]:
            with patch.object(reasoning, "reason", side_effect=[
                ("A revision " + PAPER["id"], {}),
                (json.dumps({"score": 0.95, "reason": "checked", "query": "dataset split",
                             "feedback_addressed": addressed}), {})]) as model:
                reviewed = showcase.evaluate(showcase.draft(event, None), None)
            self.assertEqual(model.call_args_list[0].args[1]["previous_draft"], "Earlier answer")
            for call in model.call_args_list:
                self.assertEqual(call.args[1]["report_remark"], remark)
            self.assertEqual(branch(states["QualityDecision"], reviewed), route)
            if not addressed:
                self.assertEqual(branch(states["QualityDecision"], {**reviewed,"attempt":2}), "MarkForReview")

    def test_both_approval_timeouts_close_without_saving_a_report(self):
        states = STATE["States"]
        for name in ("WaitForReviewer", "WaitForScholarDecision"):
            self.assertEqual(states[name]["TimeoutSeconds"], 3600)
            self.assertEqual(states[name]["Catch"], [{"ErrorEquals": ["States.Timeout"], "ResultPath": None,
                                                      "Next": "ExpireReview"}])
        db = MagicMock()
        with patch.dict(os.environ, DYNAMO_REPORTS_TABLE="reports"), patch.object(showcase, "client", return_value=db), patch.object(showcase, "save_report") as save:
            result = showcase.finish({"expired_run_id": "job"}, None)
        self.assertEqual(result, {"status": "review_expired"})
        self.assertEqual(set(db.put_item.call_args.kwargs["Item"]), {"report_id","result"})
        save.assert_not_called()
        self.assertTrue(states["ExpireReview"]["End"])


class Providers(unittest.TestCase):
    def test_minilm_invocation_preserves_batch_order_and_checks_shape(self):
        service = MagicMock()
        vectors = [[0.1] * 384, [0.2] * 384]
        with (patch.dict(os.environ, EMBEDDING_FUNCTION="minilm"),
              patch.object(vector_store, "client", return_value=service)):
            service.invoke.return_value = {"Payload": BytesIO(json.dumps(vectors).encode())}
            self.assertEqual(vector_store.embeddings(["query", "passage"]), vectors)
            request = service.invoke.call_args.kwargs
            self.assertEqual(request["FunctionName"], "minilm")
            self.assertEqual(json.loads(request["Payload"]), {"texts": ["query", "passage"]})
            service.invoke.return_value = {"Payload": BytesIO(b"[[1]]")}
            with self.assertRaises(ValueError):
                vector_store.embedding("query")

    def test_groq_reads_secret_and_normalizes_response(self):
        aws = MagicMock()
        aws.get_parameter.return_value = {"Parameter": {"Value": "test-only"}}
        response = {"choices": [{"message": {"content": " ok "}}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}}
        with (patch.dict(os.environ, {"LLM_BACKEND": "groq", "GROQ_KEY_PARAMETER": "/test"}, clear=True),
              patch.object(reasoning, "client", return_value=aws),
              patch.object(reasoning, "urlopen", return_value=BytesIO(json.dumps(response).encode())) as http):
            self.assertEqual(reasoning.reason("choose", {"q": "test"}), ("ok", {"inputTokens": 5, "outputTokens": 3}))
            req = http.call_args.args[0]
            self.assertEqual(json.loads(req.data)["model"], "openai/gpt-oss-20b")
            self.assertEqual(req.get_header("Authorization"), "Bearer test-only")
            aws.get_parameter.assert_called_once_with(Name="/test", WithDecryption=True)

    def test_bedrock_switch_skips_groq(self):
        with (patch.dict(os.environ, LLM_BACKEND="bedrock", BEDROCK_MODEL_ARN="profile"),
              patch.object(reasoning, "converse", return_value=("answer", {})) as converse,
              patch.object(reasoning, "urlopen") as http):
            self.assertEqual(reasoning.reason("draft", {}), ("answer", {}))
            self.assertEqual(converse.call_args.args[0], "profile")
            http.assert_not_called()

    def test_groq_throttling_is_retryable(self):
        with (patch.dict(os.environ, LLM_BACKEND="groq", GROQ_API_KEY="test-only"),
              patch.object(reasoning, "urlopen", side_effect=HTTPError("https://example.org",429,"limit",{},None))):
            with self.assertRaises(reasoning.ProviderBusy):
                reasoning.reason("draft", {})

    def test_vector_cache_skips_known_papers(self):
        service = MagicMock()
        key = hashlib.sha256(PAPER["id"].encode()).hexdigest()
        service.get_vectors.return_value = {"vectors": [{"key": key}]}
        with (patch.dict(os.environ, VECTOR_INDEX_ARN="index"), patch.object(vector_store, "client", return_value=service),
              patch.object(vector_store, "embeddings", return_value=[[0.1] * 384]) as embed):
            self.assertEqual(vector_store.index_sources([PAPER, NEW, NEW]), 1)
            self.assertEqual(vector_store.index_sources([PAPER]), 0)
            embed.assert_called_once_with([NEW["title"] + "\n" + NEW["summary"]])
            self.assertEqual(service.put_vectors.call_args.kwargs["vectors"][0]["metadata"], NEW)


class CitationLinking(unittest.TestCase):
    PASSAGE = {"url": "https://arxiv.org/abs/2402.00002", "location": "Table 2", "text": "Peak memory fell to 4 GB."}

    def test_label_forms_become_retrieved_urls(self):
        papers, passages = [PAPER, NEW], [self.PASSAGE]
        cases = {
            "Tiling saves memory [S1].": "Tiling saves memory " + PAPER["id"] + ".",
            "Both agree [S1, S2].": "Both agree " + PAPER["id"] + " " + NEW["id"] + ".",
            "It is faster【2】.": "It is faster " + NEW["id"] + ".",
            "It is faster【1†L5-L9】.": "It is faster " + PAPER["id"] + ".",
            "Peak memory fell (source: passage 1, Table 2).": "Peak memory fell " + self.PASSAGE["url"] + ".",
            "Unknown label [S9].": "Unknown label [S9].",
            "A [link](https://example.org) and [note].": "A [link](https://example.org) and [note].",
        }
        for written, linked in cases.items():
            self.assertEqual(showcase.link_citations(written, papers, passages), linked)

    def test_labelled_draft_is_linked_and_passes_the_citation_gate(self):
        event = {"run_id": "job", "attempt": 1, "topic": "efficient attention", "papers": [PAPER],
                 "passages": [self.PASSAGE], "usage": []}
        with patch.object(reasoning, "reason", side_effect=[
                ("Tiling saves memory [S1]; peak memory fell (source: passage 1, Table 2).", {}),
                (json.dumps({"score": 0.9, "reason": "supported", "query": "q"}), {})]) as model:
            drafted = showcase.draft(event, None)
            reviewed = showcase.evaluate(drafted, None)
        sent = model.call_args_list[0].args[1]
        self.assertEqual([s["label"] for s in sent["sources"]], ["S1"])
        self.assertEqual([p["label"] for p in sent["passages"]], ["S2"])
        self.assertIn(PAPER["id"], drafted["answer"])
        self.assertIn(self.PASSAGE["url"], drafted["answer"])
        self.assertEqual(reviewed["evaluation"]["score"], 0.9)

    def test_review_preview_carries_sources(self):
        aws = MagicMock()
        draft = {"run_id": "job", "answer": "Draft " + PAPER["id"], "reviews": [{"score": 0.4}],
                 "papers": [PAPER], "passages": [self.PASSAGE]}
        with patch.dict(os.environ, DYNAMO_REPORTS_TABLE="reports"), patch.object(showcase, "client", return_value=aws):
            showcase.finish({"task_token": "token", "draft": draft, "run_id": "job"}, None)
        preview = json.loads(aws.put_item.call_args.kwargs["Item"]["preview"]["S"])
        self.assertEqual(preview["papers"], [{"title": PAPER["title"], "id": PAPER["id"]}])
        self.assertEqual(preview["passages"], [self.PASSAGE])
