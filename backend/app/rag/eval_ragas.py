"""Starter Ragas-compatible evaluation runner for Context Recall, Precision, and Faithfulness."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from typing import Any

from app.rag.graph import CorrectiveRAGEngine

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{3,}")


def _term_overlap(a: str, b: str) -> float:
    ta = set(_TOKEN_RE.findall((a or "").lower()))
    tb = set(_TOKEN_RE.findall((b or "").lower()))
    if not ta:
        return 0.0
    return len(ta & tb) / len(ta)


async def evaluate_rag_dataset(dataset_path: str | Path, engine: CorrectiveRAGEngine) -> dict[str, Any]:
    """Run Context Recall, Context Precision, and Faithfulness checks over a Ragas JSON dataset."""
    rows = json.loads(Path(dataset_path).read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []

    for row in rows:
        q = row["question"]
        ground_truth = row.get("ground_truth", "")
        expected_contexts = row.get("contexts") or []
        out = await engine.query(q)
        retrieved_texts = [c["snippet"] for c in out.get("local_citations", [])] + [
            w["snippet"] for w in out.get("web_citations", [])
        ]
        joined_retrieved = " ".join(retrieved_texts)

        # Context Recall: fraction of ground-truth concepts recovered in retrieved contexts
        recall = _term_overlap(ground_truth, joined_retrieved) if ground_truth else (1.0 if retrieved_texts else 0.0)
        # Context Precision: fraction of retrieved snippets matching expected contexts or ground truth
        target_ref = " ".join(expected_contexts) or ground_truth
        relevant_hits = sum(1 for txt in retrieved_texts if _term_overlap(target_ref, txt) >= 0.25 or _term_overlap(txt, target_ref) >= 0.25)
        precision = (relevant_hits / len(retrieved_texts)) if retrieved_texts else 0.0
        # Faithfulness: fraction of answer terms grounded in retrieved context
        faithfulness = _term_overlap(out.get("reply", ""), joined_retrieved) if joined_retrieved else 1.0

        results.append(
            {
                "question": q,
                "context_recall": round(recall, 3),
                "context_precision": round(precision, 3),
                "faithfulness": round(faithfulness, 3),
                "local_citations_count": len(out.get("local_citations", [])),
                "web_citations_count": len(out.get("web_citations", [])),
            }
        )

    n = max(1, len(results))
    return {
        "count": len(results),
        "avg_context_recall": round(sum(r["context_recall"] for r in results) / n, 3),
        "avg_context_precision": round(sum(r["context_precision"] for r in results) / n, 3),
        "avg_faithfulness": round(sum(r["faithfulness"] for r in results) / n, 3),
        "items": results,
    }


if __name__ == "__main__":
    import sys
    from app.rag.watcher import StorageSyncWatcher

    ds = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "tests" / "rag_eval_dataset.json"
    eng = CorrectiveRAGEngine()
    StorageSyncWatcher(eng.store).sync_all()
    print(json.dumps(asyncio.run(evaluate_rag_dataset(ds, eng)), indent=2))
