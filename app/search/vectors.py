"""Embeddings and vector search for natural-language metric discovery.

Embedder
--------
HashingEmbedder turns text into a fixed-size vector with "feature hashing":
each word and each 3-letter piece of a word is hashed to a position in the
vector. Texts that share words and word pieces get similar vectors, so
"rainfall" is close to "rain" and "windiest" is close to "wind".

It is not a neural model. It was chosen because it is deterministic, needs no
download and no GPU, and is good enough for a catalogue of a few dozen metrics
whose descriptions and synonyms are written in the semantic layer. Any other
embedder (for example a sentence-transformer or SAP AI Core) only needs an
`embed(text) -> list[float]` method with the same dimension.

Vector stores
-------------
InMemoryVectorStore  numpy, used with SQLite and in tests
PgVectorStore        PostgreSQL + pgvector, cosine distance operator <=>
HanaVectorStore      SAP HANA Cloud vector engine, REAL_VECTOR + COSINE_SIMILARITY
"""

from __future__ import annotations

import hashlib
import math
import re

import numpy as np

DIMENSION = 256
STOP_WORDS = {
    "the",
    "a",
    "an",
    "of",
    "in",
    "on",
    "for",
    "and",
    "or",
    "to",
    "is",
    "was",
    "which",
    "what",
    "had",
    "has",
    "have",
    "did",
    "do",
    "does",
    "by",
    "per",
    "each",
    "how",
    "it",
    "use",
    "with",
}


def _tokens(text: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP_WORDS]
    # very small stemming: windiest -> wind, coldest -> cold, metrics -> metric
    stems = []
    for w in words:
        for suffix in ("iest", "est", "ies", "s"):
            if len(w) > len(suffix) + 3 and w.endswith(suffix):
                w = w[: -len(suffix)]
                break
        stems.append(w)
    return stems


class HashingEmbedder:
    dimension = DIMENSION

    def _features(self, text: str) -> list[tuple[str, float]]:
        features = []
        tokens = _tokens(text)
        for token in tokens:
            features.append((f"w:{token}", 1.0))
            padded = f"#{token}#"
            for i in range(len(padded) - 2):
                features.append((f"c:{padded[i : i + 3]}", 0.3))  # word pieces count less than whole words
        for a, b in zip(tokens, tokens[1:], strict=False):
            features.append((f"b:{a}_{b}", 0.7))  # word pairs, e.g. "rainy day"
        return features

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for feature, weight in self._features(text):
            digest = hashlib.md5(feature.encode()).digest()
            index = int.from_bytes(digest[:4], "little") % self.dimension
            sign = 1.0 if digest[4] % 2 == 0 else -1.0  # random sign keeps collisions from adding up
            vector[index] += sign * weight
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]


# ---------------------------------------------------------------------------
class InMemoryVectorStore:
    def __init__(self):
        self.names: list[str] = []
        self.matrix = np.zeros((0, DIMENSION))

    def setup(self) -> None:
        pass

    def upsert(self, items: list[tuple[str, str, list[float]]]) -> None:
        """items = [(metric_name, text, embedding), ...]"""
        data = {name: vec for name, vec in zip(self.names, self.matrix, strict=True)}
        for name, _text, vec in items:
            data[name] = np.array(vec)
        self.names = list(data)
        self.matrix = np.array(list(data.values())) if data else np.zeros((0, DIMENSION))

    def search(self, vector: list[float], k: int) -> list[tuple[str, float]]:
        if not self.names:
            return []
        scores = self.matrix @ np.array(vector)  # vectors are normalised, so dot product = cosine similarity
        best = np.argsort(-scores)[:k]
        return [(self.names[i], float(scores[i])) for i in best]


class PgVectorStore:
    def __init__(self, db):
        self.db = db

    def setup(self) -> None:
        self.db.execute("CREATE EXTENSION IF NOT EXISTS vector")
        self.db.execute(
            f"""CREATE TABLE IF NOT EXISTS metric_embeddings (
                metric_name TEXT PRIMARY KEY, content TEXT NOT NULL, embedding vector({DIMENSION}) NOT NULL)"""
        )

    @staticmethod
    def _literal(vec: list[float]) -> str:
        return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"

    def upsert(self, items):
        self.db.executemany(
            """INSERT INTO metric_embeddings (metric_name, content, embedding) VALUES (%s, %s, %s::vector)
               ON CONFLICT (metric_name) DO UPDATE SET content = EXCLUDED.content, embedding = EXCLUDED.embedding""",
            [(name, text, self._literal(vec)) for name, text, vec in items],
        )

    def search(self, vector, k):
        literal = self._literal(vector)
        rows = self.db.fetch(
            """SELECT metric_name, 1 - (embedding <=> %s::vector) AS score
               FROM metric_embeddings ORDER BY embedding <=> %s::vector LIMIT %s""",
            (literal, literal, k),
        )
        return [(name, float(score)) for name, score in rows]


class HanaVectorStore:
    """Uses the HANA Cloud vector engine (REAL_VECTOR type, available since HANA Cloud QRC1/2024)."""

    def __init__(self, db):
        self.db = db

    def setup(self) -> None:
        existing = self.db.fetch(
            "SELECT COUNT(*) FROM TABLES WHERE SCHEMA_NAME = CURRENT_SCHEMA AND TABLE_NAME = 'METRIC_EMBEDDINGS'"
        )
        if existing[0][0] == 0:
            self.db.execute(
                f"""CREATE COLUMN TABLE METRIC_EMBEDDINGS (
                    METRIC_NAME NVARCHAR(100) PRIMARY KEY, CONTENT NVARCHAR(2000) NOT NULL,
                    EMBEDDING REAL_VECTOR({DIMENSION}) NOT NULL)"""
            )

    @staticmethod
    def _literal(vec):
        return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"

    def upsert(self, items):
        self.db.executemany(
            "UPSERT METRIC_EMBEDDINGS (METRIC_NAME, CONTENT, EMBEDDING) VALUES (?, ?, TO_REAL_VECTOR(?)) "
            "WITH PRIMARY KEY",
            [(name, text, self._literal(vec)) for name, text, vec in items],
        )

    def search(self, vector, k):
        rows = self.db.fetch(
            "SELECT TOP " + str(int(k)) + " METRIC_NAME, COSINE_SIMILARITY(EMBEDDING, TO_REAL_VECTOR(?)) AS SCORE "
            "FROM METRIC_EMBEDDINGS ORDER BY SCORE DESC",
            (self._literal(vector),),
        )
        return [(name, float(score)) for name, score in rows]


def create_vector_store(db):
    if db.dialect == "postgres":
        return PgVectorStore(db)
    if db.dialect == "hana":
        return HanaVectorStore(db)
    return InMemoryVectorStore()


class MetricSearch:
    """Index every metric of the semantic layer and find the best ones for a question."""

    def __init__(self, layer, store, embedder=None):
        self.layer = layer
        self.store = store
        self.embedder = embedder or HashingEmbedder()

    def reindex(self) -> int:
        self.store.setup()
        items = []
        for metric in self.layer.metrics.values():
            text = metric.search_text()
            items.append((metric.name, text, self.embedder.embed(text)))
        self.store.upsert(items)
        return len(items)

    def search(self, query: str, k: int = 3) -> list[tuple[str, float]]:
        return self.store.search(self.embedder.embed(query), k)
