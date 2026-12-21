"""Cross-Encoder reranking with local BGE-Reranker-v2-M3 and Cohere/Jina API toggle."""

from __future__ import annotations

import re
import threading
from typing import Any

import httpx

from app.core.config import get_settings

_WORD_RE = re.compile(r"[a-zA-Z0-9_]+")


class CrossEncoderReranker:
    """Reranks fused RAG chunks to retain the top N highest-scoring passages."""

    def __init__(
        self,
        backend: str | None = None,
        model_name: str | None = None,
        allow_model_download: bool = True,
    ):
        settings = get_settings()
        self.backend = (backend or settings.rag_reranker_backend or "local").lower()
        self.model_name = model_name or settings.rag_reranker_model
        self.cohere_api_key = settings.cohere_api_key.strip()
        self.jina_api_key = settings.jina_api_key.strip()
        self.allow_model_download = allow_model_download
        self._lock = threading.Lock()
        self._local_reranker: Any = None
        self._local_failed = False

    def _get_local_reranker(self) -> Any:
        if self._local_reranker is not None or self._local_failed or not self.allow_model_download:
            return self._local_reranker
        with self._lock:
            if self._local_reranker is not None or self._local_failed:
                return self._local_reranker
            try:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self._local_reranker = TextCrossEncoder(model_name=self.model_name)
            except Exception:
                self._local_failed = True
                self._local_reranker = None
            return self._local_reranker

    @staticmethod
    def _lexical_rerank_scores(query: str, docs: list[str], base_scores: list[float]) -> list[float]:
        q_terms = {t for t in _WORD_RE.findall(query.lower()) if len(t) > 1}
        q_lower = query.lower().strip()
        scores: list[float] = []
        for idx, doc in enumerate(docs):
            d_lower = doc.lower()
            d_terms = set(_WORD_RE.findall(d_lower))
            overlap = (len(q_terms & d_terms) / len(q_terms)) if q_terms else 0.0
            exact_bonus = 0.25 if q_lower and q_lower in d_lower else 0.0
            base = float(base_scores[idx]) if idx < len(base_scores) else 0.0
            scores.append(round(overlap * 0.75 + exact_bonus + min(base, 1.0) * 0.2, 4))
        return scores

    async def rerank(self, query: str, chunks: list[dict[str, Any]], top_k: int = 5) -> list[dict[str, Any]]:
        if not chunks:
            return []
        docs = [str(c.get("raw_text") or c.get("contextual_text") or "") for c in chunks]
        base_scores = [float(c.get("score") or 0.0) for c in chunks]

        if self.backend == "cohere" and self.cohere_api_key:
            try:
                async with httpx.AsyncClient(timeout=12.0) as client:
                    r = await client.post(
                        "https://api.cohere.com/v2/rerank",
                        headers={"Authorization": f"Bearer {self.cohere_api_key}"},
                        json={
                            "model": "rerank-v3.5",
                            "query": query,
                            "documents": docs,
                            "top_n": min(top_k, len(docs)),
                        },
                    )
                    r.raise_for_status()
                    ranked = []
                    for item in r.json().get("results") or []:
                        c = dict(chunks[int(item["index"])])
                        c["rerank_score"] = float(item.get("relevance_score") or 0.0)
                        ranked.append(c)
                    if ranked:
                        return ranked[:top_k]
            except Exception:
                pass

        if self.backend == "jina" and self.jina_api_key:
            try:
                async with httpx.AsyncClient(timeout=12.0) as client:
                    r = await client.post(
                        "https://api.jina.ai/v1/rerank",
                        headers={"Authorization": f"Bearer {self.jina_api_key}"},
                        json={
                            "model": "jina-reranker-v2-base-multilingual",
                            "query": query,
                            "documents": docs,
                            "top_n": min(top_k, len(docs)),
                        },
                    )
                    r.raise_for_status()
                    ranked = []
                    for item in r.json().get("results") or []:
                        c = dict(chunks[int(item["index"])])
                        c["rerank_score"] = float(item.get("relevance_score") or 0.0)
                        ranked.append(c)
                    if ranked:
                        return ranked[:top_k]
            except Exception:
                pass

        local_ce = self._get_local_reranker()
        if local_ce is not None:
            try:
                ce_scores = [float(s) for s in local_ce.rerank(query, docs)]
                paired = []
                for idx, chunk in enumerate(chunks):
                    c = dict(chunk)
                    c["rerank_score"] = ce_scores[idx]
                    paired.append(c)
                paired.sort(key=lambda x: x["rerank_score"], reverse=True)
                return paired[:top_k]
            except Exception:
                pass

        lex_scores = self._lexical_rerank_scores(query, docs, base_scores)
        paired = []
        for idx, chunk in enumerate(chunks):
            c = dict(chunk)
            c["rerank_score"] = lex_scores[idx]
            paired.append(c)
        paired.sort(key=lambda x: x["rerank_score"], reverse=True)
        return paired[:top_k]
