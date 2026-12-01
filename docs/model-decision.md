# Why CSMind runs MiniLM on Lambda and evaluates answers with Groq

The first Sydney trial stopped before retrieving a paper. The supervisor tried to embed the question with Titan and received `Operation not allowed`. Direct tests of Titan and Nova Lite also failed. Both inference paths had applied quotas of zero requests per minute. Groq had already produced a response from a deployed Lambda. Those observations guided the trial design. The underlying reason for the account restriction remains unconfirmed.

## Decision

Use a CPU Lambda running the quantized ONNX version of `sentence-transformers/all-MiniLM-L6-v2` to encode questions, abstracts and evidence passages. The same tokenizer, attention-mask mean pooling and normalization run for all three. Store the 384-dimensional vectors in two cosine indexes in S3 Vectors. The packager pins the model revision and includes the weights so inference can start without contacting the model host. [Model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)

```text
Question or source text -> MiniLM Lambda -> abstract or passage vector index
Retrieved evidence + question -> draft -> Groq evaluation -> citation checks
Low score -> targeted search -> second evaluation -> deliver or flag for review
```

Step Functions owns the retry decision. The evaluator requests a score, reason, follow-up query and supporting quotations from Groq. A missing citation forces a zero score. For numerical comparisons, code checks the quoted material against the retrieved passages. A score below 0.7 triggers one targeted search. A second failure marks the report for review.

## What the trial gains and gives up

| Choice | Benefit | Cost or limitation |
| --- | --- | --- |
| MiniLM in a dedicated Lambda | Semantic retrieval works across different wording. All workers use the same packaged model. | A cold invocation loads the model. Each batch adds a synchronous Lambda call. CPU time, requests and vector storage are metered. |
| Quantized CPU inference | The model fits a Lambda zip and can reuse a warm inference session. | Quantization can change rankings. The tokenizer reads up to 256 tokens per input, so information late in a long abstract can be missed. |
| Groq for drafting and evaluation | One existing credential supplies both operations. The trial can run while Bedrock quotas are zero. | The two roles share provider limits and can repeat the same factual mistake. The question, draft and selected evidence go to Groq. Exact quotes establish provenance, while scientific comparability still needs human judgment. |
| Model-specific vector indexes | Queries and documents share one embedding space. The earlier 256-dimensional indexes remain available for rollback. | Old vectors cannot be reused. The two original Sydney indexes were empty at inspection. For a populated installation, re-embed source text into the new indexes before switching traffic. |

## Alternatives considered

Titan with Nova Lite required the least model packaging, but neither runtime call succeeded in this account. Cohere Embed v4 through Bedrock also had zero applied inference quota. A keyword-only retriever would simplify operation but lose the requested semantic retrieval. Hosting Ollama in a temporary notebook would tie the demo to an external session and tunnel.

## How to assess the trade

Inspect a completed run's S3 evidence audit. Check whether the retrieved passage supports the answer, including units and baselines. Compare a paraphrased query with the original and record which passages appear. Measure cold and warm latency separately and track Groq token usage. The project weights cited factual coverage at 70%, latency at 15%, and token efficiency at 15%. The workflow's 0.7 threshold is an individual model judgment. Measuring achieved accuracy requires labeled questions and human review. [Deployment and paired evaluation guide](../HYBRID.md)
