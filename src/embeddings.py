"""
Text embeddings through a local Ollama server (default) or any LiteLLM-supported provider.

Set EMBEDDING_MODEL in .env:
    ollama/nomic-embed-text            (default; run `ollama pull nomic-embed-text` once)
    openrouter/baai/bge-base-en-v1.5   (any LiteLLM embedding model string)
OLLAMA_HOST overrides the server address (default http://localhost:11434).
"""
import os

import httpx
import numpy as np

DEFAULT_MODEL = "ollama/nomic-embed-text"
BATCH = 32


class EmbeddingUnavailable(RuntimeError):
    pass


def model_name() -> str:
    return os.getenv("EMBEDDING_MODEL", DEFAULT_MODEL)


def _prefixes(model: str) -> tuple[str, str]:
    """nomic-embed-text works best with a task prefix on documents and on queries."""
    return ("search_document: ", "search_query: ") if "nomic" in model else ("", "")


def _ollama_host() -> str:
    host = os.getenv("OLLAMA_HOST", "http://localhost:11434").strip().rstrip("/")
    return host if host.startswith("http") else f"http://{host}"


def _embed_batch(batch: list[str], model: str) -> list[list[float]]:
    if model.startswith("ollama/"):
        name = model.split("/", 1)[1]
        try:
            r = httpx.post(f"{_ollama_host()}/api/embed", json={"model": name, "input": batch}, timeout=300)
        except httpx.HTTPError as e:
            raise EmbeddingUnavailable(f"cannot reach Ollama at {_ollama_host()} ({type(e).__name__})") from e
        if r.status_code == 404:
            raise EmbeddingUnavailable(f"Ollama has no model '{name}': run `ollama pull {name}`")
        if r.status_code != 200:
            raise EmbeddingUnavailable(f"Ollama embedding failed ({r.status_code}): {r.text[:150]}")
        return r.json()["embeddings"]
    import litellm
    try:
        resp = litellm.embedding(model=model, input=batch)
    except Exception as e:
        raise EmbeddingUnavailable(f"{type(e).__name__}: {str(e)[:150]}") from e
    return [d["embedding"] for d in resp["data"]]


def embed(texts: list[str], kind: str = "document", model: str | None = None) -> np.ndarray:
    """Unit-length float32 vectors, one row per text. kind is 'document' or 'query'."""
    model = model or model_name()
    doc_prefix, query_prefix = _prefixes(model)
    prefix = query_prefix if kind == "query" else doc_prefix
    rows: list[list[float]] = []
    for i in range(0, len(texts), BATCH):
        rows += _embed_batch([prefix + t for t in texts[i:i + BATCH]], model)
    m = np.asarray(rows, dtype="float32")
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(norms == 0, 1, norms)
