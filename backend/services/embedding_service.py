import logging
import threading
import time
from math import isfinite

EMBEDDING_DIM = 1024
logger = logging.getLogger(__name__)

_lock = threading.Lock()
_instance = None


def _model():
    global _instance
    if _instance is None:
        with _lock:  # FastAPI runs sync endpoints in threads: load only once
            if _instance is None:
                from FlagEmbedding import BGEM3FlagModel

                # CPU compatible. If a CUDA GPU is correctly configured, this may be
                # changed to use_fp16=True and devices=["cuda:0"].
                _instance = BGEM3FlagModel("BAAI/bge-m3", use_fp16=False, devices=["cpu"])
    return _instance


def warmup() -> float:
    """Load BGE-M3 and run one tiny encode so the first user question is fast."""
    started = time.perf_counter()
    embed_texts(["khoi dong he thong"], batch_size=1)
    elapsed = time.perf_counter() - started
    logger.info("Embedding model warmed up in %.1fs", elapsed)
    return elapsed


def embed_texts(texts: list[str], batch_size: int = 2) -> list[list[float]]:
    if not texts:
        return []

    vectors: list[list[float]] = []
    model = _model()
    for start in range(0, len(texts), batch_size):
        output = model.encode(
            texts[start:start + batch_size],
            batch_size=batch_size,
            max_length=512,
            return_dense=True,
            return_sparse=False,
            return_colbert_vecs=False,
        )
        for embedding in output["dense_vecs"]:
            vector = embedding.tolist()
            if len(vector) != EMBEDDING_DIM or not all(isfinite(v) for v in vector):
                raise ValueError("BGE-M3 returned an invalid dense vector")
            vectors.append(vector)
    return vectors
