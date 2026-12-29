"""Troubleshooting guide retriever (FR-03): LangChain + local offline embeddings + pgvector.

Uses deterministic local feature-hashed embeddings (384-dim, normalized) implementing
`langchain_core.embeddings.Embeddings` so retrieval works with ZERO paid API keys and
NO external model download in Kind or offline test environments.

On PostgreSQL (`pgvector/pgvector:pg16`), vectors are stored in `troubleshooting_guides.embedding`
using the `vector(384)` column type and queried with cosine distance (`<=>`).
On SQLite (unit tests), vectors are stored as JSON float arrays and ranked by exact cosine similarity.
"""

import hashlib
import logging
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

from langchain_core.embeddings import Embeddings
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

EMBEDDING_DIM = 384
GUIDES_DIR = Path(__file__).resolve().parent / "guides"


class LocalHashEmbeddings(Embeddings):
    """Zero-cost deterministic local embedding model compatible with LangChain."""

    def __init__(self, dim: int = EMBEDDING_DIM):
        self.dim = dim

    def _embed(self, content: str) -> List[float]:
        vec = [0.0] * self.dim
        tokens = re.findall(r"[a-z0-9_/-]+", (content or "").lower())
        if not tokens:
            return vec
        # Include unigrams and bigrams so multi-word phrases (e.g. "readiness probe") match cleanly
        features = list(tokens) + [f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1)]
        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(x * x for x in vec))
        if norm > 0.0:
            vec = [round(x / norm, 6) for x in vec]
        return vec

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> List[float]:
        return self._embed(text)


def cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def load_local_guides(guides_dir: Path = GUIDES_DIR) -> List[Dict[str, str]]:
    """Load markdown troubleshooting guides from disk."""
    guides: List[Dict[str, str]] = []
    if not guides_dir.exists():
        return guides
    for path in sorted(guides_dir.glob("*.md")):
        content = path.read_text(encoding="utf-8")
        first_line = content.splitlines()[0].lstrip("# ").strip() if content.splitlines() else path.stem
        guides.append(
            {
                "guide_id": path.stem,
                "title": first_line,
                "source_path": f"backend/app/rag/guides/{path.name}",
                "content": content,
            }
        )
    return guides


class TroubleshootingRetriever:
    """Indexes troubleshooting guides into pgvector (or in-memory fallback) and retrieves citations."""

    def __init__(self, embeddings: Optional[Embeddings] = None, guides_dir: Path = GUIDES_DIR):
        self.embeddings = embeddings or LocalHashEmbeddings()
        self.guides_dir = guides_dir
        self._memory_index: Optional[List[Dict[str, Any]]] = None

    def _ensure_memory_index(self) -> List[Dict[str, Any]]:
        if self._memory_index is None:
            raw_guides = load_local_guides(self.guides_dir)
            vectors = self.embeddings.embed_documents([f"{g['title']}\n{g['content']}" for g in raw_guides])
            self._memory_index = [
                dict(g, embedding=v) for g, v in zip(raw_guides, vectors)
            ]
        return self._memory_index

    def sync_to_db(self, db: Session) -> int:
        """Upsert all troubleshooting guides + embeddings into `troubleshooting_guides`."""
        guides = self._ensure_memory_index()
        dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
        count = 0
        for g in guides:
            if dialect == "postgresql":
                vec_literal = "[" + ",".join(str(x) for x in g["embedding"]) + "]"
                db.execute(
                    text(
                        """
                        INSERT INTO troubleshooting_guides (guide_id, title, source_path, content, embedding)
                        VALUES (:guide_id, :title, :source_path, :content, CAST(:embedding AS vector))
                        ON CONFLICT (guide_id) DO UPDATE SET
                            title = EXCLUDED.title,
                            source_path = EXCLUDED.source_path,
                            content = EXCLUDED.content,
                            embedding = EXCLUDED.embedding
                        """
                    ),
                    {
                        "guide_id": g["guide_id"],
                        "title": g["title"],
                        "source_path": g["source_path"],
                        "content": g["content"],
                        "embedding": vec_literal,
                    },
                )
            else:
                import json

                existing = db.execute(
                    text("SELECT guide_id FROM troubleshooting_guides WHERE guide_id = :gid"),
                    {"gid": g["guide_id"]},
                ).first()
                if existing:
                    db.execute(
                        text(
                            """
                            UPDATE troubleshooting_guides
                            SET title = :title, source_path = :source_path, content = :content, embedding = :embedding
                            WHERE guide_id = :guide_id
                            """
                        ),
                        {
                            "guide_id": g["guide_id"],
                            "title": g["title"],
                            "source_path": g["source_path"],
                            "content": g["content"],
                            "embedding": json.dumps(g["embedding"]),
                        },
                    )
                else:
                    db.execute(
                        text(
                            """
                            INSERT INTO troubleshooting_guides (guide_id, title, source_path, content, embedding)
                            VALUES (:guide_id, :title, :source_path, :content, :embedding)
                            """
                        ),
                        {
                            "guide_id": g["guide_id"],
                            "title": g["title"],
                            "source_path": g["source_path"],
                            "content": g["content"],
                            "embedding": json.dumps(g["embedding"]),
                        },
                    )
            count += 1
        db.commit()
        return count

    def retrieve(
        self,
        query: str,
        top_k: int = 1,
        db: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieve the most relevant troubleshooting guide(s) with citation metadata."""
        q_vec = self.embeddings.embed_query(query)

        if db is not None and db.bind is not None and db.bind.dialect.name == "postgresql":
            try:
                vec_literal = "[" + ",".join(str(x) for x in q_vec) + "]"
                rows = db.execute(
                    text(
                        """
                        SELECT guide_id, title, source_path, content,
                               1 - (embedding <=> CAST(:qvec AS vector)) AS score
                        FROM troubleshooting_guides
                        ORDER BY embedding <=> CAST(:qvec AS vector)
                        LIMIT :top_k
                        """
                    ),
                    {"qvec": vec_literal, "top_k": top_k},
                ).fetchall()
                if rows:
                    return [
                        {
                            "guide_id": r[0],
                            "title": r[1],
                            "source_path": r[2],
                            "snippet": str(r[3])[:360].strip(),
                            "score": round(float(r[4]), 4),
                            "store": "pgvector",
                        }
                        for r in rows
                    ]
            except Exception as exc:
                logger.warning("pgvector query failed, falling back to local guide index: %s", exc)

        # In-memory exact cosine similarity fallback (for SQLite tests / offline runs)
        index = self._ensure_memory_index()
        scored = [
            (cosine_similarity(q_vec, g["embedding"]), g)
            for g in index
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {
                "guide_id": g["guide_id"],
                "title": g["title"],
                "source_path": g["source_path"],
                "snippet": g["content"][:360].strip(),
                "score": round(float(score), 4),
                "store": "local-cosine",
            }
            for score, g in scored[:top_k]
        ]
