"""Typed embedding identities shared by the engine, persistence and retrieval."""

import array
import hashlib
import math
import sys
import json
from dataclasses import asdict, dataclass

EMBEDDING_DIM = 384
TRANSFORM = "signed-fold-l2-f32le-v1"


def stable_digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class EmbeddingSpace:
    backend: str
    model: str
    revision: str
    config_digest: str
    source_dimension: int
    dimension: int = EMBEDDING_DIM
    transform: str = TRANSFORM

    @property
    def identity(self) -> str:
        return stable_digest(asdict(self))

    def as_dict(self) -> dict:
        return {**asdict(self), "id": self.identity}


class EmbeddedVector(list):
    """List-compatible outcome with the identity of the vector actually computed."""

    def __init__(
        self, values, space: EmbeddingSpace | None, degraded: bool = False, error: str | None = None
    ):
        super().__init__(values)
        self.space = space
        self.degraded = degraded
        self.error = error


class EmbeddedBlob(bytes):
    """Bytes-compatible embedding carrying provenance until persisted by SQLite."""

    space: EmbeddingSpace

    def __new__(cls, data: bytes, space: EmbeddingSpace):
        obj = super().__new__(cls, data)
        obj.space = space
        return obj


def register_embedding(conn, blob: bytes | None) -> str | None:
    if blob is None:
        return None
    space = getattr(blob, "space", None)
    if not isinstance(space, EmbeddingSpace) or len(blob) != space.dimension * 4:
        return None
    vector = array.array("f")
    vector.frombytes(blob)
    if sys.byteorder != "little":
        vector.byteswap()
    if not all(math.isfinite(value) for value in vector):
        return None
    conn.execute(
        "INSERT OR IGNORE INTO embedding_spaces(id, descriptor) VALUES (?, ?)",
        (space.identity, json.dumps(space.as_dict(), sort_keys=True)),
    )
    return space.identity
