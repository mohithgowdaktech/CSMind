import hashlib
import json
import os

from app.services.aws import client


def embeddings(texts):
    if not texts:
        return []
    result = client("lambda").invoke(FunctionName=os.environ["EMBEDDING_FUNCTION"],
                                     Payload=json.dumps({"texts": texts}).encode())
    if result.get("FunctionError"):
        raise RuntimeError("MiniLM inference failed")
    vectors = json.load(result["Payload"])
    if len(vectors) != len(texts) or any(len(v) != 384 for v in vectors):
        raise ValueError("MiniLM returned unexpected vector dimensions")
    return vectors


def embedding(text):
    return embeddings([text])[0]


def index_sources(papers):
    # Stable IDs make duplicate deliveries and concurrent upserts safe.
    records = {hashlib.sha256(p["id"].encode()).hexdigest(): p for p in papers}
    if not records:
        return 0
    service = client("s3vectors")
    arn = os.environ["VECTOR_INDEX_ARN"]
    existing = service.get_vectors(indexArn=arn, keys=list(records))["vectors"]
    for v in existing:
        records.pop(v["key"], None)
    missing = {key: {k: paper[k][:n] for k, n in [("id", 500), ("title", 240), ("summary", 1600)]}
               for key, paper in records.items()}
    vectors = embeddings([p["title"] + "\n" + p["summary"] for p in missing.values()]) if missing else []
    batch = [{"key": key, "data": {"float32": v}, "metadata": metadata}
             for (key, metadata), v in zip(missing.items(), vectors, strict=True)]
    if batch:
        service.put_vectors(indexArn=arn, vectors=batch)
    return len(batch)


def nearest(query):
    result = client("s3vectors").query_vectors(indexArn=os.environ["VECTOR_INDEX_ARN"],
        queryVector={"float32": embedding(query)}, topK=5, returnMetadata=True, returnDistance=True)
    return [{**v["metadata"], "distance": v["distance"]} for v in result["vectors"]]
