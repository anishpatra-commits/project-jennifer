"""Qdrant Hybrid Dense + Sparse BM25 Vector Store with RRF Fusion and Metadata Filters."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import threading
from typing import Any

from qdrant_client import QdrantClient, models

from app.core.config import get_settings

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")


class HybridVectorStore:
    """Manages a Qdrant hybrid collection (dense semantic + sparse BM25 + RRF)."""

    def __init__(
        self,
        qdrant_path: str | None = None,
        qdrant_url: str | None = None,
        collection_name: str | None = None,
        dense_model: str | None = None,
        sparse_model: str | None = None,
        allow_model_download: bool = True,
    ):
        settings = get_settings()
        self.qdrant_url = (qdrant_url if qdrant_url is not None else settings.rag_qdrant_url).strip()
        self.qdrant_path = qdrant_path or settings.rag_qdrant_path
        self.collection_name = collection_name or settings.rag_collection
        self.dense_model_name = dense_model or settings.rag_dense_model
        self.sparse_model_name = sparse_model or settings.rag_sparse_model
        self.allow_model_download = allow_model_download

        self._lock = threading.RLock()
        self._client: QdrantClient | None = None
        self._dense_model: Any = None
        self._sparse_model: Any = None
        self._dense_dim: int = 384
        self._using_fallback_embed = False
        self._collection_ready = False

    def _get_client(self) -> QdrantClient:
        if self._client is None:
            if self.qdrant_url:
                self._client = QdrantClient(url=self.qdrant_url)
            else:
                path_obj = Path(self.qdrant_path)
                path_obj.mkdir(parents=True, exist_ok=True)
                self._client = QdrantClient(path=str(path_obj))
        return self._client

    def _init_embedders(self) -> None:
        if self._dense_model is not None or self._using_fallback_embed:
            return
        if self.allow_model_download:
            try:
                from fastembed import SparseTextEmbedding, TextEmbedding

                self._dense_model = TextEmbedding(model_name=self.dense_model_name)
                self._sparse_model = SparseTextEmbedding(model_name=self.sparse_model_name)
                probe = next(iter(self._dense_model.embed(["dimension probe"])))
                self._dense_dim = len(probe)
                return
            except Exception:
                self._dense_model = None
                self._sparse_model = None
        self._using_fallback_embed = True
        self._dense_dim = 384

    def _fallback_dense(self, texts: list[str]) -> list[list[float]]:
        vecs: list[list[float]] = []
        for txt in texts:
            v = [0.0] * self._dense_dim
            tokens = _TOKEN_RE.findall(txt.lower())
            for tok in tokens:
                digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
                idx = int.from_bytes(digest[:4], "little") % self._dense_dim
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                v[idx] += sign
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            vecs.append([x / norm for x in v])
        return vecs

    def _fallback_sparse(self, texts: list[str]) -> list[models.SparseVector]:
        out: list[models.SparseVector] = []
        for txt in texts:
            counts: dict[int, float] = {}
            for tok in _TOKEN_RE.findall(txt.lower()):
                idx = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest(), "little") % 65536
                counts[idx] = counts.get(idx, 0.0) + 1.0
            pairs = sorted(counts.items())
            out.append(models.SparseVector(indices=[k for k, _ in pairs], values=[v for _, v in pairs]))
        return out

    def embed_dense(self, texts: list[str]) -> list[list[float]]:
        self._init_embedders()
        if self._dense_model is not None:
            return [list(map(float, vec)) for vec in self._dense_model.embed(texts)]
        return self._fallback_dense(texts)

    def embed_sparse(self, texts: list[str]) -> list[models.SparseVector]:
        self._init_embedders()
        if self._sparse_model is not None:
            out: list[models.SparseVector] = []
            for sp in self._sparse_model.embed(texts):
                out.append(
                    models.SparseVector(
                        indices=[int(i) for i in sp.indices],
                        values=[float(v) for v in sp.values],
                    )
                )
            return out
        return self._fallback_sparse(texts)

    def ensure_collection(self) -> None:
        with self._lock:
            if self._collection_ready:
                return
            self._init_embedders()
            client = self._get_client()
            if not client.collection_exists(self.collection_name):
                client.create_collection(
                    collection_name=self.collection_name,
                    vectors_config={
                        "dense": models.VectorParams(size=self._dense_dim, distance=models.Distance.COSINE),
                    },
                    sparse_vectors_config={
                        "sparse": models.SparseVectorParams(modifier=models.Modifier.IDF),
                    },
                )
            self._collection_ready = True

    def upsert_chunks(self, records: list[dict[str, Any]]) -> int:
        if not records:
            return 0
        with self._lock:
            self.ensure_collection()
            client = self._get_client()
            texts = [str(r["contextual_text"]) for r in records]
            dense_vecs = self.embed_dense(texts)
            sparse_vecs = self.embed_sparse(texts)
            points = [
                models.PointStruct(
                    id=r["id"],
                    vector={
                        "dense": dense_vecs[i],
                        "sparse": sparse_vecs[i],
                    },
                    payload={
                        "file_path": r["file_path"],
                        "file_name": r["file_name"],
                        "file_type": r["file_type"],
                        "last_modified": r["last_modified"],
                        "last_modified_ts": r["last_modified_ts"],
                        "project_tag": r["project_tag"],
                        "content_hash": r["content_hash"],
                        "section": r["section"],
                        "page": r["page"],
                        "chunk_index": r["chunk_index"],
                        "context_header": r["context_header"],
                        "raw_text": r["raw_text"],
                        "contextual_text": r["contextual_text"],
                    },
                )
                for i, r in enumerate(records)
            ]
            client.upsert(collection_name=self.collection_name, points=points)
            return len(points)

    def delete_by_file_path(self, file_path: str) -> None:
        resolved = str(Path(file_path).resolve()) if Path(file_path).exists() else str(file_path)
        with self._lock:
            self.ensure_collection()
            client = self._get_client()
            candidates = list({str(file_path), resolved})
            client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[models.FieldCondition(key="file_path", match=models.MatchAny(any=candidates))]
                    )
                ),
            )

    def get_indexed_file_hashes(self) -> dict[str, str]:
        """Return mapping of file_path -> content_hash for all currently indexed files."""
        with self._lock:
            self.ensure_collection()
            client = self._get_client()
            hashes: dict[str, str] = {}
            offset = None
            while True:
                points, offset = client.scroll(
                    collection_name=self.collection_name,
                    limit=250,
                    offset=offset,
                    with_payload=["file_path", "content_hash"],
                    with_vectors=False,
                )
                for pt in points:
                    payload = pt.payload or {}
                    fp = payload.get("file_path")
                    ch = payload.get("content_hash")
                    if fp and ch:
                        hashes[str(fp)] = str(ch)
                if offset is None:
                    break
            return hashes

    @staticmethod
    def _build_filter(
        project_tag: str | None = None,
        file_type: str | None = None,
        modified_after_ts: float | None = None,
        modified_before_ts: float | None = None,
    ) -> models.Filter | None:
        must: list[models.Condition] = []
        if project_tag:
            must.append(models.FieldCondition(key="project_tag", match=models.MatchValue(value=project_tag)))
        if file_type:
            must.append(models.FieldCondition(key="file_type", match=models.MatchValue(value=file_type.lstrip(".").lower())))
        if modified_after_ts is not None or modified_before_ts is not None:
            must.append(
                models.FieldCondition(
                    key="last_modified_ts",
                    range=models.Range(gte=modified_after_ts, lte=modified_before_ts),
                )
            )
        return models.Filter(must=must) if must else None

    def hybrid_search(
        self,
        query: str,
        limit: int = 25,
        project_tag: str | None = None,
        file_type: str | None = None,
        modified_after_ts: float | None = None,
        modified_before_ts: float | None = None,
    ) -> list[dict[str, Any]]:
        """Run parallel dense + sparse BM25 prefetches merged with Reciprocal Rank Fusion (RRF)."""
        clean_q = (query or "").strip()
        if not clean_q:
            return []
        with self._lock:
            self.ensure_collection()
            client = self._get_client()
            q_dense = self.embed_dense([clean_q])[0]
            q_sparse = self.embed_sparse([clean_q])[0]
            flt = self._build_filter(project_tag, file_type, modified_after_ts, modified_before_ts)
            prefetch_limit = max(25, limit)
            resp = client.query_points(
                collection_name=self.collection_name,
                prefetch=[
                    models.Prefetch(query=q_dense, using="dense", limit=prefetch_limit, filter=flt),
                    models.Prefetch(query=q_sparse, using="sparse", limit=prefetch_limit, filter=flt),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=limit,
                with_payload=True,
            )
            results: list[dict[str, Any]] = []
            for pt in resp.points:
                payload = dict(pt.payload or {})
                payload["id"] = str(pt.id)
                payload["score"] = float(pt.score or 0.0)
                results.append(payload)
            return results

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            self.ensure_collection()
            client = self._get_client()
            info = client.get_collection(self.collection_name)
            hashes = self.get_indexed_file_hashes()
            return {
                "mode": "qdrant-remote" if self.qdrant_url else "qdrant-local",
                "collection": self.collection_name,
                "dense_model": self.dense_model_name,
                "sparse_model": self.sparse_model_name,
                "fallback_embedder": self._using_fallback_embed,
                "total_indexed_files": len(hashes),
                "total_chunks": int(info.points_count or 0),
            }

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None
            self._collection_ready = False
