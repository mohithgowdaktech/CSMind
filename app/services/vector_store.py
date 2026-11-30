import hashlib
import json
import os

from app.services.aws import client


def embedding(text):
    result = client("bedrock-runtime").invoke_model(
        modelId=os.environ["BEDROCK_EMBED_MODEL"], contentType="application/json",
        body=json.dumps({"inputText": text, "dimensions": 256, "normalize": True}))
    return json.load(result["body"])["embedding"]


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
    batch = []
    for key, paper in records.items():
        metadata = {k: paper[k][:n] for k, n in [("id", 500), ("title", 240), ("summary", 1600)]}
        vector = embedding(metadata["title"] + "\n" + metadata["summary"])
        batch.append({"key": key, "data": {"float32": vector}, "metadata": metadata})
    if batch:
        service.put_vectors(indexArn=arn, vectors=batch)
    return len(batch)


def nearest(query):
    result = client("s3vectors").query_vectors(indexArn=os.environ["VECTOR_INDEX_ARN"],
        queryVector={"float32": embedding(query)}, topK=5, returnMetadata=True, returnDistance=True)
    return [{**v["metadata"], "distance": v["distance"]} for v in result["vectors"]]
