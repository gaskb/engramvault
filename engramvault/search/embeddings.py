import array
import hashlib
import logging
import math
import os
import re
import sys
import threading
from importlib.metadata import PackageNotFoundError, version
from numbers import Real
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from engramvault.config import EMBEDDING_BACKEND, EMBEDDING_MODEL
from engramvault.embedding_space import (
    EMBEDDING_DIM,
    EmbeddedBlob,
    EmbeddedVector,
    EmbeddingSpace,
    stable_digest,
)

logger = logging.getLogger("engramvault.search.embeddings")


def _stable_hash(text: str, seed: int = 0) -> int:
    """Deterministic cross-process hash (independent of PYTHONHASHSEED)."""
    digest = hashlib.md5(f"{seed}:{text}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "little")


def _project_to_dim(vec: List[float], target_dim: int = EMBEDDING_DIM) -> List[float]:
    """Projects or folds any dense vector to `target_dim` and L2-normalizes it."""
    if not vec:
        return [0.0] * target_dim
    if len(vec) == target_dim:
        out = list(vec)
    else:
        out = [0.0] * target_dim
        for i, val in enumerate(vec):
            idx = i % target_dim
            sign = 1.0 if ((i // target_dim) % 2 == 0) else -1.0
            out[idx] += float(val) * sign

    norm = math.sqrt(sum(x * x for x in out))
    if norm > 0:
        out = [x / norm for x in out]
    return out


class EmbeddingEngine:
    """
    Multi-Backend Semantic Embedding Engine (Issue #14).
    Supports:
    1. 'api': Remote dense embeddings via Ollama (/api/embeddings), OpenAI-compatible (/v1/embeddings),
       or Google Gemini (embedContent with 384-dim output).
    2. 'fastembed': Local CPU ONNX dense embeddings (BAAI/bge-small or multilingual MiniLM).
    3. 'native': Deterministic Multilingual Concept-Cluster + N-gram Feature Hashing (384-dim, < 1ms).
    """

    def __init__(
        self,
        backend_mode: Optional[str] = None,
        model_name: Optional[str] = None,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        backend: Optional[str] = None,
    ):
        self.backend_mode = (backend or backend_mode or EMBEDDING_BACKEND or "auto").lower()
        self.model_name = model_name or EMBEDDING_MODEL or "default"
        self.configured_model = self.model_name
        self.revision = (os.getenv("ENGRAMVAULT_EMBEDDING_REVISION") or "default").strip()[:128]
        self._source_dimension: Optional[int] = None
        self._dense_space: Optional[EmbeddingSpace] = None
        self._dimension_lock = threading.Lock()
        self._last_error: Optional[str] = None
        self._initialization_error: Optional[str] = None
        self._fastembed_artifact: Optional[str] = None
        self.api_url = (
            api_url
            or os.getenv("ENGRAMVAULT_EMBEDDING_API_URL")
            or os.getenv("MEMORIA_EMBEDDING_API_URL", "")
        ).rstrip("/")
        self.api_key = (
            api_key
            or os.getenv("ENGRAMVAULT_EMBEDDING_API_KEY")
            or os.getenv("MEMORIA_EMBEDDING_API_KEY", "")
        )
        self._fastembed_model: Any = None
        self.active_backend = "native"
        self._init_backend()
        if self.active_backend in ("api", "ollama", "openai", "gemini"):
            self._is_gemini = (
                self.active_backend == "gemini" or "generativelanguage.googleapis.com" in self.api_url
            )
            self.model_name = (
                ("text-embedding-004" if self._is_gemini else "nomic-embed-text")
                if self.model_name == "default"
                else self.model_name
            )
            if self._is_gemini:
                self.model_name = self.model_name.removeprefix("models/")
                self._endpoint = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}"
                )
            else:
                base = (
                    self.api_url
                    or os.getenv("ENGRAMVAULT_LLM_BASE_URL")
                    or os.getenv("MEMORIA_LLM_BASE_URL", "http://localhost:11434/v1")
                ).rstrip("/")
                self._endpoint = (
                    f"{base}/embeddings" if base.endswith("/v1") else f"{base}/v1/embeddings"
                )
        else:
            self._endpoint = ""

    def similarity(self, text_a: str, text_b: str) -> float:
        """Compute cosine similarity between two texts."""
        vec_a = self.embed_text(text_a)
        vec_b = self.embed_text(text_b)
        return self.cosine_similarity(vec_a, vec_b)

    def _init_backend(self):
        if self.backend_mode in ("api", "ollama", "openai", "gemini"):
            self.active_backend = self.backend_mode
            return

        if self.backend_mode in ("auto", "fastembed"):
            try:
                from fastembed import TextEmbedding

                target_model = (
                    self.model_name
                    if self.model_name and self.model_name != "default"
                    else "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
                )
                cache_dir = os.getenv("FASTEMBED_CACHE_PATH") or None
                if cache_dir:
                    os.makedirs(cache_dir, exist_ok=True)
                    self._fastembed_model = TextEmbedding(model_name=target_model, cache_dir=cache_dir)
                else:
                    self._fastembed_model = TextEmbedding(model_name=target_model)
                self.active_backend = "fastembed"
                self.model_name = target_model
                self._fastembed_artifact = self._fingerprint_fastembed_artifact()
                logger.info(
                    "FastEmbed ONNX backend initialized: %s (cache_dir=%s)",
                    target_model,
                    cache_dir or "default",
                )
                return
            except Exception as exc:
                self._initialization_error = type(exc).__name__
                logger.warning(
                    "FastEmbed unavailable; using local native fallback (%s)", self._initialization_error
                )

        self.active_backend = "native"
        self.model_name = "multilingual-concept-hash-384"

    def _fingerprint_fastembed_artifact(self) -> Optional[str]:
        """Fingerprint actual ONNX/tokenizer artifacts when the loaded implementation exposes them."""
        try:
            inner = self._fastembed_model.model
            root = Path(inner._model_dir)
            names = [
                inner.model_description.model_file,
                *list(inner.model_description.additional_files or []),
                "tokenizer.json",
                "tokenizer_config.json",
                "special_tokens_map.json",
                "config.json",
                "vocab.txt",
                "sentencepiece.bpe.model",
            ]
            digest = hashlib.sha256()
            found = False
            for name in sorted(set(str(name) for name in names)):
                path = root / name
                if not path.is_file():
                    continue
                found = True
                digest.update(name.encode())
                with path.open("rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
            return digest.hexdigest() if found else None
        except (AttributeError, OSError, TypeError):
            return None

    def _native_clusters(self):
        from engramvault.knowledge.taxonomy import get_semantic_concept_clusters

        return tuple(tuple(cluster) for cluster in get_semantic_concept_clusters())

    def _native_space(self, clusters=None) -> EmbeddingSpace:
        return EmbeddingSpace(
            "native",
            "multilingual-concept-hash-384",
            f"native-v1:{self.revision}",
            stable_digest(clusters if clusters is not None else self._native_clusters()),
            EMBEDDING_DIM,
        )

    def current_space(self) -> Optional[EmbeddingSpace]:
        if self.active_backend == "native":
            return self._native_space()
        if self._source_dimension is None:
            return None
        if self._dense_space is not None:
            return self._dense_space
        if self.active_backend == "fastembed":
            try:
                package_revision = version("fastembed")
            except PackageNotFoundError:
                package_revision = "unknown"
            config = stable_digest(
                {"onnx_engine": package_revision, "artifact": self._fastembed_artifact}
            )
        else:
            url = httpx.URL(self._endpoint)
            # Never persist raw URLs, credentials or query values.
            config = stable_digest(
                {"scheme": url.scheme, "host": url.host, "port": url.port, "path": url.path}
            )
        self._dense_space = EmbeddingSpace(
            self.active_backend, self.model_name, self.revision, config, self._source_dimension
        )
        return self._dense_space

    def _safe_endpoint(self) -> Optional[str]:
        if not self.api_url:
            return None
        try:
            url = httpx.URL(self.api_url)
            host = f"[{url.host}]" if ":" in url.host else url.host
            return f"{url.scheme}://{host}{f':{url.port}' if url.port else ''}{url.path}"
        except Exception:
            return None

    def get_status(self) -> Dict[str, Any]:
        space = self.current_space()
        return {
            "configured_mode": self.backend_mode,
            "configured_model": self.configured_model,
            "active_backend": self.active_backend,
            "model_name": self.model_name,
            "dimension": EMBEDDING_DIM,
            "api_url": self._safe_endpoint(),
            "space": space.as_dict() if space else None,
            "degraded": bool(self._initialization_error or self._last_error),
            "error": self._last_error or self._initialization_error,
        }

    def _dense_vector(self, values) -> Optional[EmbeddedVector]:
        if values is None:
            return None
        try:
            values = list(values)
        except TypeError:
            return None
        if (
            not 8 <= len(values) <= 65536
            or (getattr(self, "_is_gemini", False) and len(values) != EMBEDDING_DIM)
            or any(
                not isinstance(value, Real) or isinstance(value, bool) or not math.isfinite(value)
                for value in values
            )
        ):
            return None
        projected = _project_to_dim(values, EMBEDDING_DIM)
        if not any(projected) or not all(math.isfinite(value) for value in projected):
            return None
        with self._dimension_lock:
            if self._source_dimension is not None and self._source_dimension != len(values):
                return None
            self._source_dimension = len(values)
            space = self.current_space()
        return EmbeddedVector(projected, space)

    def _api_headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._is_gemini:
            headers["x-goog-api-key"] = self.api_key or os.getenv("GEMINI_API_KEY", "")
        elif self.api_key and self.api_key != "dummy":
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _gemini_request(self, text: str) -> dict:
        return {
            "model": f"models/{self.model_name}",
            "content": {"parts": [{"text": text[:4000]}]},
            "outputDimensionality": EMBEDDING_DIM,
        }

    def _embed_via_api(self, text: str) -> Optional[EmbeddedVector]:
        try:
            if self._is_gemini:
                if not self._api_headers().get("x-goog-api-key"):
                    return None
                response = httpx.post(
                    f"{self._endpoint}:embedContent",
                    json=self._gemini_request(text),
                    headers=self._api_headers(),
                    timeout=8.0,
                )
                response.raise_for_status()
                return self._dense_vector(response.json().get("embedding", {}).get("values"))
            response = httpx.post(
                self._endpoint,
                json={"model": self.model_name, "input": text[:4000]},
                headers=self._api_headers(),
                timeout=8.0,
            )
            response.raise_for_status()
            rows = response.json().get("data", [])
            return self._dense_vector(rows[0].get("embedding")) if len(rows) == 1 else None
        except Exception as exc:
            self._last_error = type(exc).__name__
            return None

    def _embed_batch_via_api(self, texts: List[str]) -> Optional[List[Optional[EmbeddedVector]]]:
        try:
            if self._is_gemini:
                if not self._api_headers().get("x-goog-api-key"):
                    return None
                response = httpx.post(
                    f"{self._endpoint}:batchEmbedContents",
                    json={"requests": [self._gemini_request(text) for text in texts]},
                    headers=self._api_headers(),
                    timeout=15.0,
                )
                response.raise_for_status()
                rows = response.json().get("embeddings", [])
                if len(rows) != len(texts):
                    return None
                return [
                    self._dense_vector(row.get("values")) if isinstance(row, dict) else None
                    for row in rows
                ]
            response = httpx.post(
                self._endpoint,
                json={"model": self.model_name, "input": [text[:4000] for text in texts]},
                headers=self._api_headers(),
                timeout=15.0,
            )
            response.raise_for_status()
            rows = response.json().get("data", [])
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                return None
            if all("index" in row for row in rows):
                indices = [row["index"] for row in rows]
                if any(
                    type(index) is not int or not 0 <= index < len(texts) for index in indices
                ) or len(set(indices)) != len(indices):
                    return None
                results: List[Optional[EmbeddedVector]] = [None] * len(texts)
                for row in rows:
                    results[row["index"]] = self._dense_vector(row.get("embedding"))
                return results
            if len(rows) != len(texts) or any("index" in row for row in rows):
                return None
            return [self._dense_vector(row.get("embedding")) for row in rows]
        except Exception as exc:
            self._last_error = type(exc).__name__
            return None

    def _embed_native(self, text: str, clusters=None) -> List[float]:
        """Deterministic Multilingual Semantic Cluster + Feature Hashing Vectorizer."""
        if not text:
            return [0.0] * EMBEDDING_DIM

        vec = [0.0] * EMBEDDING_DIM
        cleaned = text.lower()
        words = re.findall(r"\b[\w\-\.]{2,}\b", cleaned)
        word_set = set(words)

        # Activate semantic concept dimensions when any synonym/concept in a cluster appears
        for cluster_idx, cluster_terms in enumerate(
            clusters if clusters is not None else self._native_clusters()
        ):
            matches = sum(1 for term in cluster_terms if term in word_set or term in cleaned)
            if matches > 0:
                weight = min(3.5, 1.8 + 0.5 * matches)
                for slot in range(4):
                    dim_idx = (cluster_idx * 4 + slot) % 64
                    vec[dim_idx] += weight

        # Word unigrams & bigrams (mapped across dimensions 64..383)
        span = EMBEDDING_DIM - 64
        for w in words:
            h = 64 + (_stable_hash(w, seed=1) % span)
            vec[h] += 1.2

        for i in range(len(words) - 1):
            bi = f"{words[i]}_{words[i + 1]}"
            h = 64 + (_stable_hash(bi, seed=2) % span)
            vec[h] += 1.6

        # Character trigrams for morphological & cross-lingual root tolerance
        for i in range(min(len(cleaned) - 2, 1200)):
            tri = cleaned[i : i + 3]
            h = 64 + (_stable_hash(tri, seed=3) % span)
            vec[h] += 0.35

        norm = math.sqrt(sum(x * x for x in vec))
        if norm > 0:
            vec = [x / norm for x in vec]

        return vec

    def _native_result(self, text: str, error: str | None = None) -> EmbeddedVector:
        clusters = self._native_clusters()
        return EmbeddedVector(
            self._embed_native(text, clusters),
            self._native_space(clusters),
            degraded=bool(error or self._initialization_error),
            error=error or self._initialization_error,
        )

    def _fallback(self, text: str, log: bool = True) -> EmbeddedVector:
        self._last_error = self._last_error or "invalid_or_unavailable_embedding"
        if log:
            logger.warning(
                "Embedding backend %s degraded (%s); native fallback is not indexed in the dense space",
                self.active_backend,
                self._last_error,
            )
        return self._native_result(text, self._last_error)

    def embed_text(self, text: str) -> EmbeddedVector:
        if self.active_backend == "native":
            return self._native_result(text)
        if not text:
            return EmbeddedVector([0.0] * EMBEDDING_DIM, self.current_space())
        self._last_error = None
        result = None
        if self.active_backend in ("api", "ollama", "openai", "gemini"):
            result = self._embed_via_api(text)
        elif self._fastembed_model is not None:
            try:
                result = self._dense_vector(next(self._fastembed_model.embed([text])))
            except Exception as exc:
                self._last_error = type(exc).__name__
        return result if result is not None else self._fallback(text)

    def embed_batch(self, texts: List[str], batch_size: int = 32) -> List[EmbeddedVector]:
        if self.active_backend == "native":
            clusters = self._native_clusters()
            space = self._native_space(clusters)
            return [
                EmbeddedVector(
                    self._embed_native(text, clusters),
                    space,
                    bool(self._initialization_error),
                    self._initialization_error,
                )
                for text in texts
            ]
        self._last_error = None
        results: List[Optional[EmbeddedVector]] = [None] * len(texts)
        positions = [index for index, text in enumerate(texts) if text]
        step = max(1, int(batch_size))
        for start in range(0, len(positions), step):
            group = positions[start : start + step]
            batch = [texts[index] for index in group]
            vectors: Optional[List[Optional[EmbeddedVector]]] = None
            if self.active_backend in ("api", "ollama", "openai", "gemini"):
                vectors = self._embed_batch_via_api(batch)
            elif self._fastembed_model is not None:
                try:
                    raw = list(self._fastembed_model.embed(batch, batch_size=step))
                    if len(raw) == len(batch):
                        vectors = [self._dense_vector(value) for value in raw]
                except Exception as exc:
                    self._last_error = type(exc).__name__
            if vectors is None or len(vectors) != len(batch):
                vectors = [None] * len(batch)
            failed_count = sum(vector is None for vector in vectors)
            for index, vector in zip(group, vectors):
                results[index] = (
                    vector if vector is not None else self._fallback(texts[index], log=False)
                )
            if failed_count:
                logger.warning(
                    "Embedding batch degraded: backend=%s failed=%d total=%d error=%s",
                    self.active_backend,
                    failed_count,
                    len(group),
                    self._last_error,
                )
        final_space = self.current_space()
        return [
            vector if vector is not None else EmbeddedVector([0.0] * EMBEDDING_DIM, final_space)
            for vector in results
        ]

    def resolve_target_space(self) -> Optional[EmbeddingSpace]:
        """Resolve an unknown dense dimension with a harmless probe, never activating fallback as dense."""
        if self.active_backend == "native" and self.backend_mode == "fastembed":
            return None
        space = self.current_space()
        if space is not None:
            return space
        result = self.embed_text("EngramVault embedding dimension probe")
        return None if result.degraded else result.space

    def _index_blob(
        self, vector: EmbeddedVector, space: Optional[EmbeddingSpace]
    ) -> Optional[EmbeddedBlob]:
        if (
            vector.space is None
            or vector.space != space
            or (vector.degraded and self.active_backend != "native")
        ):
            return None
        if self.active_backend == "native" and self.backend_mode == "fastembed":
            return None
        values = array.array("f", vector)
        if sys.byteorder != "little":
            values.byteswap()
        return EmbeddedBlob(values.tobytes(), vector.space)

    def embed_to_blob(self, text: str) -> Optional[EmbeddedBlob]:
        vector = self.embed_text(text)
        return self._index_blob(vector, self.current_space())

    def embed_batch_to_blobs(
        self, texts: List[str], batch_size: int = 32
    ) -> List[Optional[EmbeddedBlob]]:
        vectors = self.embed_batch(texts, batch_size=batch_size)
        space = self.current_space()
        return [self._index_blob(vector, space) for vector in vectors]

    @staticmethod
    def blob_to_vector(blob: bytes) -> List[float]:
        if not blob:
            return []
        arr = array.array("f")
        if len(blob) % 4:
            return []
        arr.frombytes(blob)
        if sys.byteorder != "little":
            arr.byteswap()
        return arr.tolist()

    @staticmethod
    def cosine_similarity(v1: List[float], v2: List[float]) -> float:
        if (
            isinstance(v1, EmbeddedVector)
            and isinstance(v2, EmbeddedVector)
            and (v1.space is None or v1.space != v2.space)
        ):
            return 0.0
        if not v1 or not v2 or len(v1) != len(v2):
            return 0.0
        dot = sum(a * b for a, b in zip(v1, v2))
        return max(-1.0, min(1.0, dot))


_SHARED_ENGINE_LOCK = threading.Lock()
_SHARED_ENGINE: Optional[EmbeddingEngine] = None
_SHARED_ENGINE_KEY: Optional[tuple] = None


def _current_default_engine_key() -> tuple:
    return (
        (os.getenv("ENGRAMVAULT_EMBEDDING_BACKEND") or os.getenv("MEMORIA_EMBEDDING_BACKEND") or EMBEDDING_BACKEND or "auto").lower(),
        os.getenv("ENGRAMVAULT_EMBEDDING_MODEL") or os.getenv("MEMORIA_EMBEDDING_MODEL") or EMBEDDING_MODEL or "default",
        (os.getenv("ENGRAMVAULT_EMBEDDING_API_URL") or os.getenv("MEMORIA_EMBEDDING_API_URL") or "").rstrip("/"),
        os.getenv("ENGRAMVAULT_EMBEDDING_API_KEY") or os.getenv("MEMORIA_EMBEDDING_API_KEY") or "",
    )


def get_shared_embedding_engine(embedder: Optional[EmbeddingEngine] = None) -> EmbeddingEngine:
    """Returns the process-wide shared EmbeddingEngine to avoid loading duplicate ONNX models (#71)."""
    if embedder is not None:
        return embedder
    global _SHARED_ENGINE, _SHARED_ENGINE_KEY
    key = _current_default_engine_key()
    with _SHARED_ENGINE_LOCK:
        if _SHARED_ENGINE is None or _SHARED_ENGINE_KEY != key:
            _SHARED_ENGINE = EmbeddingEngine(
                backend_mode=key[0],
                model_name=key[1],
                api_url=key[2] or None,
                api_key=key[3] or None,
            )
            _SHARED_ENGINE_KEY = key
        return _SHARED_ENGINE


def set_shared_embedding_engine(embedder: Optional[EmbeddingEngine]) -> None:
    """Overrides or resets the shared EmbeddingEngine (primarily for app wiring and tests)."""
    global _SHARED_ENGINE, _SHARED_ENGINE_KEY
    with _SHARED_ENGINE_LOCK:
        _SHARED_ENGINE = embedder
        _SHARED_ENGINE_KEY = _current_default_engine_key() if embedder is not None else None


def reindex_database_embeddings(
    db: Any, engine: Optional[EmbeddingEngine] = None, batch_size: int = 500, embed_batch_size: int = 32
) -> Dict[str, Any]:
    from engramvault.search.reindex import reindex_database_embeddings as run

    return run(db, engine or get_shared_embedding_engine(), batch_size, embed_batch_size)
