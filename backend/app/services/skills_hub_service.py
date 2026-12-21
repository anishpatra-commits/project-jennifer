from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any


def _vendor_root() -> Path:
    return Path(__file__).resolve().parents[3] / "vendor"


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Extract simple key/value YAML frontmatter fields without external YAML deps."""
    if not text.startswith("---"):
        return {}, text
    end_idx = text.find("\n---", 3)
    if end_idx == -1:
        return {}, text
    header = text[3:end_idx]
    body = text[end_idx + 4 :].lstrip()
    meta: dict[str, str] = {}
    cur_key = ""
    for line in header.splitlines():
        if re.match(r"^[a-zA-Z0-9_-]+\s*:", line):
            k, v = line.split(":", 1)
            cur_key = k.strip()
            meta[cur_key] = v.strip().strip("\"'")
        elif cur_key and line.startswith((" ", "\t")) and ":" not in line:
            meta[cur_key] = f"{meta[cur_key]} {line.strip()}".strip()
    return meta, body


def _make_l0_l1(name: str, desc: str, body: str) -> tuple[str, str]:
    l0 = (desc or name).strip()
    if len(l0) > 140:
        l0 = l0[:137].rstrip() + "..."
    snippet = " ".join(body.split())[:320]
    l1 = f"{name}: {desc}".strip(": ")
    if snippet:
        l1 = f"{l1}\n\n{snippet}"
    return l0, l1[:460]


class SkillsHubService:
    """Unified L0/L1/L2 skill & knowledge index across cloned GitHub agent repos."""

    def __init__(self, vendor_dir: Path | None = None):
        self.vendor_dir = vendor_dir or _vendor_root()
        self._items: list[dict[str, Any]] | None = None

    def _build_index(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        v = self.vendor_dir

        # 1. Scientific Agent Skills (K-Dense-AI/scientific-agent-skills)
        sci_root = v / "scientific-agent-skills" / "skills"
        if sci_root.exists():
            for skill_dir in sorted(sci_root.iterdir()):
                if not skill_dir.is_dir():
                    continue
                md = skill_dir / "SKILL.md"
                if not md.exists():
                    continue
                try:
                    raw = md.read_text(encoding="utf-8", errors="replace")
                    meta, body = _parse_frontmatter(raw[:4000])
                except Exception:
                    continue
                slug = skill_dir.name
                name = meta.get("name") or slug
                desc = meta.get("description") or f"Scientific skill for {slug}"
                l0, l1 = _make_l0_l1(name, desc, body)
                items.append(
                    {
                        "id": f"scientific/{slug}",
                        "uri": f"viking://skills/scientific/{slug}",
                        "pack": "scientific",
                        "repo": "K-Dense-AI/scientific-agent-skills",
                        "name": name,
                        "description": desc,
                        "l0": l0,
                        "l1": l1,
                        "path": str(md),
                    }
                )

        # 2. Anthropic Cybersecurity Skills (mukul975/Anthropic-Cybersecurity-Skills)
        cyber_root = v / "Anthropic-Cybersecurity-Skills"
        cyber_idx = cyber_root / "index.json"
        if cyber_idx.exists():
            try:
                data = json.loads(cyber_idx.read_text(encoding="utf-8", errors="replace"))
                for sk in data.get("skills") or []:
                    rel = sk.get("path") or ""
                    md = cyber_root / rel / "SKILL.md"
                    slug = Path(rel).name or sk.get("name", "skill")
                    name = sk.get("name") or slug
                    desc = sk.get("description") or f"Cybersecurity skill: {name}"
                    l0 = desc[:140].rstrip() + ("..." if len(desc) > 140 else "")
                    items.append(
                        {
                            "id": f"cybersecurity/{slug}",
                            "uri": f"viking://skills/cybersecurity/{slug}",
                            "pack": "cybersecurity",
                            "repo": "mukul975/Anthropic-Cybersecurity-Skills",
                            "name": name,
                            "description": desc,
                            "l0": l0,
                            "l1": f"{name}: {desc[:360]}",
                            "path": str(md),
                        }
                    )
            except Exception:
                pass

        # 3. Diagram Design (cathrynlavery/diagram-design)
        diag_skill = v / "diagram-design" / "skills" / "diagram-design"
        if diag_skill.exists():
            main_md = diag_skill / "SKILL.md"
            if main_md.exists():
                raw = main_md.read_text(encoding="utf-8", errors="replace")
                meta, body = _parse_frontmatter(raw[:3000])
                l0, l1 = _make_l0_l1("diagram-design", meta.get("description", "54 editorial HTML+SVG diagram types"), body)
                items.append(
                    {
                        "id": "diagram/diagram-design",
                        "uri": "viking://skills/diagram/diagram-design",
                        "pack": "diagram",
                        "repo": "cathrynlavery/diagram-design",
                        "name": "diagram-design",
                        "description": meta.get("description", "Editorial diagram design system with 54 diagram types"),
                        "l0": l0,
                        "l1": l1,
                        "path": str(main_md),
                    }
                )
            refs_dir = diag_skill / "references"
            if refs_dir.exists():
                for ref_md in sorted(refs_dir.glob("*.md")):
                    slug = ref_md.stem
                    try:
                        first_lines = " ".join(ref_md.read_text(encoding="utf-8", errors="replace")[:500].splitlines()[:8])
                    except Exception:
                        first_lines = slug
                    desc = f"Diagram design spec ({slug}): {first_lines[:180]}"
                    items.append(
                        {
                            "id": f"diagram/{slug}",
                            "uri": f"viking://skills/diagram/{slug}",
                            "pack": "diagram",
                            "repo": "cathrynlavery/diagram-design",
                            "name": slug,
                            "description": desc,
                            "l0": desc[:140],
                            "l1": desc[:320],
                            "path": str(ref_md),
                        }
                    )

        # 4. Awesome Harness Engineering (walkinglabs/awesome-harness-engineering)
        harness_dir = v / "awesome-harness-engineering"
        if harness_dir.exists():
            for md in sorted(harness_dir.rglob("*.md")):
                if ".github" in md.parts:
                    continue
                slug = md.stem.lower()
                try:
                    preview = " ".join(md.read_text(encoding="utf-8", errors="replace")[:900].split())
                except Exception:
                    preview = slug
                desc = f"Harness engineering guide ({md.name}): {preview[:220]}"
                items.append(
                    {
                        "id": f"harness/{slug}",
                        "uri": f"viking://skills/harness/{slug}",
                        "pack": "harness",
                        "repo": "walkinglabs/awesome-harness-engineering",
                        "name": f"harness-{slug}",
                        "description": desc,
                        "l0": desc[:140],
                        "l1": preview[:420],
                        "path": str(md),
                    }
                )

        # 5. AgentMemory & OpenViking Docs / Resources
        for pack_key, folder, repo_name in (
            ("agentmemory", "agentmemory", "rohitg00/agentmemory"),
            ("openviking", "OpenViking", "volcengine/OpenViking"),
        ):
            rdir = v / folder
            if not rdir.exists():
                continue
            for md in sorted(rdir.glob("*.md"))[:6]:
                slug = md.stem.lower()
                try:
                    preview = " ".join(md.read_text(encoding="utf-8", errors="replace")[:700].split())
                except Exception:
                    preview = slug
                items.append(
                    {
                        "id": f"{pack_key}/{slug}",
                        "uri": f"viking://resources/{pack_key}/{slug}",
                        "pack": pack_key,
                        "repo": repo_name,
                        "name": f"{pack_key}-{slug}",
                        "description": f"{repo_name} architecture & docs ({md.name})",
                        "l0": f"{repo_name}: {md.name}",
                        "l1": preview[:360],
                        "path": str(md),
                    }
                )

        return items

    def ensure_index(self) -> list[dict[str, Any]]:
        if self._items is None:
            self._items = self._build_index()
        return self._items

    def get_catalog_stats(self) -> dict[str, Any]:
        items = self.ensure_index()
        counts: dict[str, int] = {}
        for it in items:
            counts[it["pack"]] = counts.get(it["pack"], 0) + 1
        return {
            "total_indexed": len(items),
            "packs": counts,
            "repos": [
                {"name": "Browser Use", "repo": "browser-use/browser-use", "pack": "browser-use", "status": "installed"},
                {"name": "Agent Memory", "repo": "rohitg00/agentmemory", "pack": "agentmemory", "count": counts.get("agentmemory", 0)},
                {"name": "Scientific Agent Skills", "repo": "K-Dense-AI/scientific-agent-skills", "pack": "scientific", "count": counts.get("scientific", 0)},
                {"name": "Diagram Design", "repo": "cathrynlavery/diagram-design", "pack": "diagram", "count": counts.get("diagram", 0)},
                {"name": "Anthropic Cybersecurity Skills", "repo": "mukul975/Anthropic-Cybersecurity-Skills", "pack": "cybersecurity", "count": counts.get("cybersecurity", 0)},
                {"name": "Awesome Harness Engineering", "repo": "walkinglabs/awesome-harness-engineering", "pack": "harness", "count": counts.get("harness", 0)},
                {"name": "OpenViking Context DB", "repo": "volcengine/OpenViking", "pack": "openviking", "count": counts.get("openviking", 0)},
            ],
        }

    def search_skills(self, query: str = "", pack: str = "", limit: int = 12) -> list[dict[str, Any]]:
        items = self.ensure_index()
        pack_filter = (pack or "").strip().lower()
        filtered = [it for it in items if not pack_filter or it["pack"] == pack_filter]
        q = (query or "").strip().lower()
        if not q:
            return [
                {k: it[k] for k in ("id", "uri", "pack", "repo", "name", "description", "l0")}
                for it in filtered[:limit]
            ]

        tokens = [t for t in re.findall(r"[a-z0-9\-]+", q) if len(t) >= 2]
        scored: list[tuple[float, dict[str, Any]]] = []
        for it in filtered:
            name_l = it["name"].lower()
            desc_l = it["description"].lower()
            id_l = it["id"].lower()
            score = 0.0
            if q in name_l or q in id_l:
                score += 6.0
            elif q in desc_l:
                score += 3.0
            for tok in tokens:
                if tok in name_l:
                    score += 2.2
                if tok in desc_l:
                    score += 1.0
            if score > 0:
                scored.append((score, it))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [
            {**{k: it[k] for k in ("id", "uri", "pack", "repo", "name", "description", "l0")}, "score": round(sc, 2)}
            for sc, it in scored[:limit]
        ]

    def load_skill(self, skill_id_or_uri: str, max_chars: int = 12000) -> dict[str, Any] | None:
        key = (skill_id_or_uri or "").strip().replace("viking://skills/", "").replace("viking://resources/", "")
        items = self.ensure_index()
        match = next(
            (
                it
                for it in items
                if it["id"].lower() == key.lower()
                or it["uri"].lower() == (skill_id_or_uri or "").strip().lower()
                or it["name"].lower() == key.lower()
            ),
            None,
        )
        if not match:
            return None
        path = Path(match["path"])
        content = ""
        if path.exists():
            try:
                content = path.read_text(encoding="utf-8", errors="replace")[:max_chars]
            except Exception as exc:
                content = f"Could not read file: {exc}"
        return {
            **{k: match[k] for k in ("id", "uri", "pack", "repo", "name", "description", "l0", "l1", "path")},
            "l2_content": content,
        }

    def match_relevant_skills_for_prompt(self, user_message: str, limit: int = 2) -> list[dict[str, Any]]:
        """Auto-match specialized science, cybersecurity, diagram, or harness skills only when domain cues appear."""
        low = (user_message or "").lower()
        domain_packs: list[str] = []
        if re.search(r"\b(protein|gene|dna|rna|molecule|chemistry|rdkit|pubmed|clinical|bio|genomic|cell|drug|physics|astropy|scipy|latex|research paper)\b", low):
            domain_packs.append("scientific")
        if re.search(r"\b(cyber|security|vulnerability|cve|pentest|phishing|malware|mitre|owasp|firewall|forensic|siem|yara|audit|exploit|ransomware|soc)\b", low):
            domain_packs.append("cybersecurity")
        if re.search(r"\b(diagram|architecture|flowchart|sequence|sankey|swimlane|erd|database schema|wardley|timeline|mermaid|excalidraw)\b", low):
            domain_packs.append("diagram")
        if re.search(r"\b(harness|evals|context engineering|agentic|prompt engineering|benchmark agent)\b", low):
            domain_packs.append("harness")
        if not domain_packs:
            return []

        results: list[dict[str, Any]] = []
        for p in domain_packs:
            hits = self.search_skills(query=user_message, pack=p, limit=max(1, limit))
            results.extend(hits)
        results.sort(key=lambda x: x.get("score", 0.0), reverse=True)
        return results[:limit]
