"""CPU sentence embeddings shared by the abstract and passage retrievers."""
from functools import lru_cache
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer


@lru_cache(maxsize=1)
def model():
    root = Path(__file__).resolve().parents[1] / "minilm"
    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=256)
    tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(root / "model.onnx"), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    return tokenizer, session


def handler(event, context):
    texts = event["texts"]
    if not isinstance(texts, list) or not 1 <= len(texts) <= 32 or not all(isinstance(t, str) for t in texts):
        raise ValueError("Expected 1 to 32 text strings")
    tokenizer, session = model()
    encoded = tokenizer.encode_batch(texts)
    mask = np.asarray([e.attention_mask for e in encoded], dtype=np.int64)
    inputs = {"input_ids": np.asarray([e.ids for e in encoded], dtype=np.int64),
              "attention_mask": mask, "token_type_ids": np.zeros_like(mask)}
    hidden = session.run(None, {i.name: inputs[i.name] for i in session.get_inputs()})[0]
    pooled = (hidden * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
    normalized = pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)
    if normalized.shape != (len(texts), 384) or not np.isfinite(normalized).all():
        raise ValueError("Invalid MiniLM embedding")
    return normalized.tolist()
