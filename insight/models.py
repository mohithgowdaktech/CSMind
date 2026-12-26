"""The two small ONNX models: a bi-encoder for recall, a cross-encoder for precision.

Both run on CPU inside the API process. That keeps document text inside the
account and removes a network hop from every search. Weights are pinned to a
repository revision and checked against a SHA-256 before use.
"""
import hashlib
import json
from functools import lru_cache
from urllib.request import urlopen

import numpy as np

from insight import config

HUB = "https://huggingface.co/{repo}/resolve/{revision}/{file}"
EMBEDDER = ("sentence-transformers/all-MiniLM-L6-v2", "1110a243fdf4706b3f48f1d95db1a4f5529b4d41")
RERANKER = ("cross-encoder/ms-marco-MiniLM-L6-v2", "233902d25c440f23af6f7d6e94d2946bac0bee0a")
DIMENSION = 384
# Changing either model or the chunker must invalidate stored vectors.
VERSION = f"{EMBEDDER[0]}@{EMBEDDER[1][:8]}"
FILES = {
    "embedder/model.onnx": (EMBEDDER, "onnx/model_quint8_avx2.onnx"),
    "embedder/tokenizer.json": (EMBEDDER, "tokenizer.json"),
    "reranker/model.onnx": (RERANKER, "onnx/model_quint8_avx2.onnx"),
    "reranker/tokenizer.json": (RERANKER, "tokenizer.json"),
}
CHECKSUMS = config.HERE / "models.sha256.json"


def download():
    """Fetch any missing weights and verify every file."""
    expected = json.loads(CHECKSUMS.read_text()) if CHECKSUMS.exists() else {}
    for name, ((repo, revision), file) in FILES.items():
        target = config.model_dir() / name
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with urlopen(HUB.format(repo=repo, revision=revision, file=file), timeout=120) as response:
                body = response.read()
            if name in expected and hashlib.sha256(body).hexdigest() != expected[name]:
                raise RuntimeError(f"Checksum mismatch for {name}")
            target.write_bytes(body)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if expected.get(name, digest) != digest:
            raise RuntimeError(f"Checksum mismatch for {name}; delete it and download again")
        print(f"{name}  {target.stat().st_size / 1e6:.1f} MB  {digest}")


@lru_cache(maxsize=2)
def load(kind):
    import onnxruntime as ort
    from tokenizers import Tokenizer
    root = config.model_dir() / kind
    if not (root / "model.onnx").exists():
        raise RuntimeError("Model weights are missing. Run: python -m insight.cli models")
    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=256 if kind == "embedder" else 384)
    tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
    options = ort.SessionOptions()
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(root / "model.onnx"), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    return tokenizer, session


def _run(kind, batch):
    tokenizer, session = load(kind)
    encoded = tokenizer.encode_batch(batch)
    arrays = {"input_ids": [e.ids for e in encoded], "attention_mask": [e.attention_mask for e in encoded],
              "token_type_ids": [e.type_ids for e in encoded]}
    arrays = {name: np.asarray(value, dtype=np.int64) for name, value in arrays.items()}
    output = session.run(None, {i.name: arrays[i.name] for i in session.get_inputs()})[0]
    return output, arrays["attention_mask"]


def embed(texts):
    """Unit-length vectors, one row per text."""
    rows = []
    for start in range(0, len(texts), 32):
        hidden, mask = _run("embedder", list(texts[start:start + 32]))
        pooled = (hidden * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
        rows.append(pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12))
    return np.vstack(rows).astype(np.float32) if rows else np.zeros((0, DIMENSION), np.float32)


def rerank(query, texts):
    """Relevance of each text to the query, scaled to 0-1."""
    if not texts:
        return np.zeros(0)
    logits, _ = _run("reranker", [(query, text) for text in texts])
    return 1 / (1 + np.exp(-logits.reshape(-1)))
