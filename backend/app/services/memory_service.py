import hashlib
import json
import math
import re
from typing import Any

from app.core.database import get_conn, utc_now_iso


LOCAL_EMBED_DIM = 128


def _local_hash_embedding(text: str, dim: int = LOCAL_EMBED_DIM) -> list[float]:
    """Deterministic zero-dependency local embedding using word & character n-grams."""
    vec = [0.0] * dim
    cleaned = re.sub(r"[^a-z0-9\s]", " ", text.lower()).strip()
    if not cleaned:
        return vec
    tokens = cleaned.split()
    grams: list[str] = list(tokens)
    for token in tokens:
        if len(token) >= 3:
            grams.extend(token[i : i + 3] for i in range(len(token) - 2))
    for g in grams:
        digest = hashlib.blake2b(g.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def _scrub_secrets(text: str) -> str:
    """AgentMemory secret-scrubbing: redact API keys and bearer tokens before persisting."""
    out = re.sub(r"\bAIza[0-9A-Za-z\-_]{20,}\b", "[REDACTED_GOOGLE_KEY]", text)
    out = re.sub(r"\bsk-[A-Za-z0-9\-_]{16,}\b", "[REDACTED_API_KEY]", out)
    out = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/=]{16,}", r"\1[REDACTED_TOKEN]", out)
    return out


def _summarize_tiers(content: str) -> tuple[str, str]:
    """OpenViking-inspired 3-tier hierarchy: L0 abstract + L1 overview from L2 full content."""
    clean = " ".join(content.strip().split())
    first_sentence = re.split(r"(?<=[.!?])\s+", clean)[0]
    abstract = first_sentence[:78].rstrip()
    if len(first_sentence) > 78:
        abstract += "..."
    overview = clean[:220].rstrip()
    if len(clean) > 220:
        overview += "..."
    return abstract, overview


class MemoryService:
    """Hybrid relational + 3-tier hierarchical semantic memory service backed by SQLite + FTS5."""

    def __init__(self, embed_fn=None):
        self.embed_fn = embed_fn

    async def compute_embedding(self, text: str) -> list[float]:
        if self.embed_fn is not None:
            try:
                emb = await self.embed_fn(text)
                if emb:
                    return emb
            except Exception:
                pass
        return _local_hash_embedding(text)

    async def add_memory(
        self,
        content: str,
        category: str = "general",
        importance: int = 3,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean = _scrub_secrets(content.strip())
        abstract, overview = _summarize_tiers(clean)
        now = utc_now_iso()
        embedding = await self.compute_embedding(clean)
        meta = dict(metadata or {})
        meta.setdefault("confidence", round(min(1.0, 0.55 + importance * 0.08), 2))
        meta_json = json.dumps(meta)
        emb_json = json.dumps(embedding)

        with get_conn() as conn:
            # Deduplicate identical memories
            dup = conn.execute(
                "SELECT * FROM memories WHERE LOWER(content) = LOWER(?) LIMIT 1",
                (clean,),
            ).fetchone()
            if dup:
                return self._row_to_dict(dup)

            cur = conn.execute(
                """
                INSERT INTO memories (category, abstract, overview, content, metadata_json, embedding_json, importance, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (category, abstract, overview, clean, meta_json, emb_json, importance, now, now),
            )
            mem_id = cur.lastrowid

        return {
            "id": mem_id,
            "category": category,
            "viking_uri": f"viking://user/default/memories/{category}/{mem_id}",
            "abstract": abstract,
            "overview": overview,
            "content": clean,
            "importance": importance,
            "confidence": float(meta["confidence"]),
            "metadata": meta,
            "created_at": now,
        }

    async def extract_auto_memories(self, user_message: str) -> list[dict[str, Any]]:
        """Automatically extracts durable personal preferences & facts from casual chat."""
        text = user_message.strip()
        if len(text) < 8 or text.lower().startswith(("remember ", "note that ", "save memory ")):
            return []

        patterns: list[tuple[str, str, int]] = [
            (r"\b(?:my name is|call me)\s+([A-Za-z][A-Za-z0-9 _-]{1,30})", "personal", 5),
            (r"\b(?:i prefer|i always|i usually|i hate|i love|i like)\s+([^.!?]{4,90})", "personal", 4),
            (r"\b(?:my\s+[a-z0-9 ]{2,25}\s+exam\s+is\s+[^.!?]{3,60})", "academic", 5),
            (r"\b(?:my\s+peak\s+(?:study|focus|energy)\s+[^.!?]{3,70})", "personal", 4),
        ]

        saved: list[dict[str, Any]] = []
        for pattern, category, importance in patterns:
            m = re.search(pattern, text, flags=re.IGNORECASE)
            if m:
                fact = m.group(0).strip()
                item = await self.add_memory(
                    content=fact,
                    category=category,
                    importance=importance,
                    metadata={"source": "auto_extracted"},
                )
                saved.append(item)
        return saved

    def list_memories(self, category: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with get_conn() as conn:
            if category:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE category = ? ORDER BY importance DESC, id DESC LIMIT ?",
                    (category, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memories ORDER BY importance DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def delete_memory(self, memory_id: int) -> bool:
        with get_conn() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    async def search_memories(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        q_emb = await self.compute_embedding(query)
        fts_ids: set[int] = set()
        tokens = [t for t in re.findall(r"[a-zA-Z0-9]+", query) if len(t) >= 2]

        with get_conn() as conn:
            if tokens:
                fts_query = " OR ".join(f"{t}*" for t in tokens[:8])
                try:
                    fts_rows = conn.execute(
                        "SELECT rowid FROM memories_fts WHERE memories_fts MATCH ? LIMIT 30",
                        (fts_query,),
                    ).fetchall()
                    fts_ids = {int(r["rowid"]) for r in fts_rows}
                except Exception:
                    fts_ids = set()
            all_rows = conn.execute("SELECT * FROM memories ORDER BY id DESC LIMIT 400").fetchall()

        scored: list[dict[str, Any]] = []
        for row in all_rows:
            item = self._row_to_dict(row)
            try:
                emb = json.loads(row["embedding_json"])
            except Exception:
                emb = []
            if len(emb) != len(q_emb):
                sim = _cosine_similarity(_local_hash_embedding(item["content"]), _local_hash_embedding(query))
            else:
                sim = _cosine_similarity(emb, q_emb)
            fts_bonus = 0.35 if item["id"] in fts_ids else 0.0
            imp_bonus = (item["importance"] - 1) * 0.03
            score = round(sim + fts_bonus + imp_bonus, 4)
            if score > 0.05 or item["id"] in fts_ids:
                item["score"] = score
                scored.append(item)

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]

    async def build_tiered_context(self, query: str) -> dict[str, Any]:
        """Builds token-efficient 3-tier memory context (L2 deep matches + L0 abstract index)."""
        deep_matches = await self.search_memories(query, limit=3)
        deep_ids = {m["id"] for m in deep_matches}
        recent = self.list_memories(limit=12)
        abstracts = [
            {"id": m["id"], "category": m["category"], "abstract": m["abstract"] or m["content"][:78]}
            for m in recent
            if m["id"] not in deep_ids
        ][:8]
        return {
            "relevant_full": [
                {"category": m["category"], "content": m["content"]} for m in deep_matches
            ],
            "memory_index_abstracts": abstracts,
        }

    async def record_episode(
        self,
        source: str,
        user_message: str,
        assistant_reply: str,
        tools_used: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """AgentMemory session episode capture for non-trivial actions."""
        if not tools_used and len((user_message or "").strip()) < 18:
            return None
        tool_note = f" | tools: {', '.join(tools_used[:4])}" if tools_used else ""
        summary = _scrub_secrets(
            f"Session ({source}): {user_message.strip()[:120]} -> {assistant_reply.strip()[:120]}{tool_note}"
        )
        return await self.add_memory(
            content=summary,
            category="episode",
            importance=2,
            metadata={"source": "session_episode", "confidence": 0.72, "tools": tools_used or []},
        )

    def get_context_tree(self, uri: str = "viking://", skills_hub=None) -> dict[str, Any]:
        """OpenViking-compatible viking:// virtual context tree with L0/L1/L2 tiers."""
        mems = self.list_memories(limit=60)
        cat_counts: dict[str, int] = {}
        for m in mems:
            c = m.get("category", "general")
            cat_counts[c] = cat_counts.get(c, 0) + 1

        directories = [
            {
                "uri": "viking://user/default/memories",
                "type": "memories",
                "abstract": f"{len(mems)} persistent memories across {len(cat_counts)} categories",
                "children": [
                    {
                        "uri": f"viking://user/default/memories/{cat}",
                        "category": cat,
                        "count": cnt,
                    }
                    for cat, cnt in sorted(cat_counts.items())
                ],
            }
        ]
        if skills_hub is not None:
            stats = skills_hub.get_catalog_stats()
            packs = stats.get("packs", {})
            directories.extend(
                [
                    {
                        "uri": f"viking://skills/{p}",
                        "type": "skills",
                        "abstract": f"{packs.get(p, 0)} {p} skills ready (L0/L1/L2 on demand)",
                        "count": packs.get(p, 0),
                    }
                    for p in ("scientific", "cybersecurity", "diagram", "harness")
                ]
            )
            directories.append(
                {
                    "uri": "viking://resources",
                    "type": "resources",
                    "abstract": "AgentMemory + OpenViking docs & context blueprints",
                    "count": packs.get("agentmemory", 0) + packs.get("openviking", 0),
                }
            )
        return {"root": uri, "directories": directories, "total_memories": len(mems)}

    def get_profile(self) -> dict[str, Any]:
        with get_conn() as conn:
            rows = conn.execute("SELECT key, value_json FROM user_profile").fetchall()
        result: dict[str, Any] = {}
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value_json"])
            except Exception:
                result[row["key"]] = row["value_json"]
        return result

    def update_profile(self, updates: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with get_conn() as conn:
            for key, value in updates.items():
                conn.execute(
                    """
                    INSERT INTO user_profile (key, value_json, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                    """,
                    (key, json.dumps(value), now),
                )
        return self.get_profile()

    @staticmethod
    def _row_to_dict(row) -> dict[str, Any]:
        try:
            meta = json.loads(row["metadata_json"])
        except Exception:
            meta = {}
        keys = row.keys()
        abstract = row["abstract"] if "abstract" in keys and row["abstract"] else _summarize_tiers(row["content"])[0]
        overview = row["overview"] if "overview" in keys and row["overview"] else _summarize_tiers(row["content"])[1]
        cat = row["category"]
        mid = row["id"]
        return {
            "id": mid,
            "category": cat,
            "viking_uri": f"viking://user/default/memories/{cat}/{mid}",
            "abstract": abstract,
            "overview": overview,
            "content": row["content"],
            "importance": row["importance"],
            "confidence": float(meta.get("confidence", min(1.0, 0.55 + int(row["importance"]) * 0.08))),
            "metadata": meta,
            "created_at": row["created_at"],
        }
