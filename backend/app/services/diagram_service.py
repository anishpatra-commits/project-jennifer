from html import escape
from pathlib import Path
import re
from typing import Any

from app.core.database import get_conn, utc_now_iso


ACCENT_PALETTE = {
    "cyan": ("#22d3ee", "#083344", "#cffafe", "#040c14", "#07121e", "#f1f5f9"),
    "emerald": ("#34d399", "#064e3b", "#d1fae5", "#040c14", "#07121e", "#f1f5f9"),
    "rose": ("#fb7185", "#4c0519", "#ffe4e6", "#040c14", "#07121e", "#f1f5f9"),
    # From cathrynlavery/diagram-design editorial tokens (paper/ink/coral)
    "editorial": ("#bf4520", "#fdeae4", "#2d3142", "#f5f5f5", "#ffffff", "#1e2230"),
}


class DiagramService:
    """Editorial SVG diagram generator enforcing 1px hairlines and single-accent clarity."""

    def list_diagram_types(self) -> list[str]:
        """Return installed cathrynlavery/diagram-design visual types."""
        refs = Path(__file__).resolve().parents[3] / "vendor" / "diagram-design" / "skills" / "diagram-design" / "references"
        if refs.exists():
            types = sorted(p.stem.replace("type-", "") for p in refs.glob("type-*.md"))
            if types:
                return types
        return ["flowchart", "timeline", "architecture", "layers", "sequence", "state"]

    def render_svg(
        self,
        title: str,
        nodes: list[dict[str, str]],
        diagram_type: str = "flowchart",
        accent: str = "cyan",
    ) -> str:
        stroke, fill_soft, text_tint, bg_hex, card_hex, fg_hex = ACCENT_PALETTE.get(accent, ACCENT_PALETTE["cyan"])
        safe_nodes = nodes[:8] if nodes else [{"label": "Start", "sub": "No items yet"}]
        dtype = (diagram_type or "flowchart").strip().lower()

        if dtype == "timeline":
            return self._render_timeline_svg(title, safe_nodes, stroke, fill_soft, text_tint, bg_hex, card_hex, fg_hex)
        if dtype in ("layers", "layer-stack", "architecture", "stack"):
            return self._render_layers_svg(title, safe_nodes, stroke, fill_soft, text_tint, bg_hex, card_hex, fg_hex)
        if dtype in ("sequence", "state"):
            return self._render_timeline_svg(title, safe_nodes, stroke, fill_soft, text_tint, bg_hex, card_hex, fg_hex)
        return self._render_flowchart_svg(title, safe_nodes, stroke, fill_soft, text_tint, bg_hex, card_hex, fg_hex)

    def _render_flowchart_svg(
        self,
        title: str,
        nodes: list[dict[str, str]],
        stroke: str,
        fill_soft: str,
        text_tint: str,
        bg_hex: str = "#040c14",
        card_hex: str = "#07121e",
        fg_hex: str = "#f1f5f9",
    ) -> str:
        cols = min(3, max(1, len(nodes)))
        rows = (len(nodes) + cols - 1) // cols
        box_w, box_h = 200, 68
        gap_x, gap_y = 48, 44
        pad_x, pad_top = 34, 64
        width = pad_x * 2 + cols * box_w + (cols - 1) * gap_x
        height = pad_top + rows * box_h + (rows - 1) * gap_y + 34

        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" style="background:{bg_hex};border-radius:10px;font-family:system-ui,sans-serif;">',
            f'<defs><marker id="arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="{stroke}" /></marker></defs>',
            f'<text x="{pad_x}" y="32" fill="{text_tint}" font-size="14" font-weight="600" letter-spacing="0.06em">{escape(title.upper())}</text>',
            f'<line x1="{pad_x}" y1="42" x2="{width - pad_x}" y2="42" stroke="{stroke}" stroke-opacity="0.25" stroke-width="1" />',
        ]

        coords: list[tuple[int, int]] = []
        for idx, _ in enumerate(nodes):
            r = idx // cols
            c = idx % cols
            if r % 2 == 1:
                c = cols - 1 - c
            x = pad_x + c * (box_w + gap_x)
            y = pad_top + r * (box_h + gap_y)
            coords.append((x, y))

        # Connectors first (1px crisp lines)
        for i in range(len(coords) - 1):
            x1, y1 = coords[i]
            x2, y2 = coords[i + 1]
            cx1, cy1 = x1 + box_w // 2, y1 + box_h // 2
            cx2, cy2 = x2 + box_w // 2, y2 + box_h // 2
            if y1 == y2:
                sx = x1 + box_w if x2 > x1 else x1
                ex = x2 if x2 > x1 else x2 + box_w
                parts.append(
                    f'<line x1="{sx}" y1="{cy1}" x2="{ex}" y2="{cy2}" stroke="{stroke}" stroke-width="1.25" marker-end="url(#arr)" />'
                )
            else:
                parts.append(
                    f'<line x1="{cx1}" y1="{y1 + box_h}" x2="{cx2}" y2="{y2}" stroke="{stroke}" stroke-width="1.25" marker-end="url(#arr)" />'
                )

        # Nodes
        for idx, node in enumerate(nodes):
            x, y = coords[idx]
            label = escape((node.get("label") or f"Step {idx + 1}")[:26])
            sub = escape((node.get("sub") or "")[:32])
            parts.append(
                f'<rect x="{x}" y="{y}" width="{box_w}" height="{box_h}" rx="8" fill="{card_hex}" stroke="{stroke}" stroke-opacity="0.65" stroke-width="1" />'
            )
            parts.append(
                f'<rect x="{x}" y="{y}" width="4" height="{box_h}" rx="2" fill="{stroke}" fill-opacity="0.85" />'
            )
            parts.append(
                f'<text x="{x + 14}" y="{y + 27}" fill="{fg_hex}" font-size="12.5" font-weight="600">{label}</text>'
            )
            if sub:
                parts.append(
                    f'<text x="{x + 14}" y="{y + 47}" fill="{text_tint}" fill-opacity="0.72" font-size="10.5" font-family="ui-monospace,monospace">{sub}</text>'
                )

        parts.append("</svg>")
        return "".join(parts)

    def _render_layers_svg(
        self,
        title: str,
        nodes: list[dict[str, str]],
        stroke: str,
        fill_soft: str,
        text_tint: str,
        bg_hex: str = "#040c14",
        card_hex: str = "#07121e",
        fg_hex: str = "#f1f5f9",
    ) -> str:
        width = 720
        pad_x, pad_top, band_h, gap_y = 34, 62, 54, 14
        height = pad_top + len(nodes) * (band_h + gap_y) + 20
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" style="background:{bg_hex};border-radius:10px;font-family:system-ui,sans-serif;">',
            f'<text x="{pad_x}" y="32" fill="{text_tint}" font-size="14" font-weight="600" letter-spacing="0.06em">{escape(title.upper())}</text>',
            f'<line x1="{pad_x}" y1="42" x2="{width - pad_x}" y2="42" stroke="{stroke}" stroke-opacity="0.25" stroke-width="1" />',
        ]
        for idx, node in enumerate(nodes):
            y = pad_top + idx * (band_h + gap_y)
            label = escape((node.get("label") or f"Layer {idx + 1}")[:44])
            sub = escape((node.get("sub") or f"L{idx}")[:56])
            is_focal = idx == 0
            parts.append(
                f'<rect x="{pad_x}" y="{y}" width="{width - pad_x * 2}" height="{band_h}" rx="7" fill="{fill_soft if is_focal else card_hex}" stroke="{stroke}" stroke-opacity="{0.95 if is_focal else 0.45}" stroke-width="1.2" />'
            )
            parts.append(
                f'<text x="{pad_x + 16}" y="{y + 23}" fill="{fg_hex}" font-size="13" font-weight="600">{label}</text>'
            )
            parts.append(
                f'<text x="{pad_x + 16}" y="{y + 41}" fill="{text_tint}" fill-opacity="0.78" font-size="10.5" font-family="ui-monospace,monospace">{sub}</text>'
            )
        parts.append("</svg>")
        return "".join(parts)

    def _render_timeline_svg(
        self,
        title: str,
        nodes: list[dict[str, str]],
        stroke: str,
        fill_soft: str,
        text_tint: str,
        bg_hex: str = "#040c14",
        card_hex: str = "#07121e",
        fg_hex: str = "#f1f5f9",
    ) -> str:
        width = 720
        row_h = 56
        pad_x = 34
        pad_top = 64
        height = pad_top + len(nodes) * row_h + 24

        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" style="background:{bg_hex};border-radius:10px;font-family:system-ui,sans-serif;">',
            f'<text x="{pad_x}" y="32" fill="{text_tint}" font-size="14" font-weight="600" letter-spacing="0.06em">{escape(title.upper())}</text>',
            f'<line x1="{pad_x}" y1="42" x2="{width - pad_x}" y2="42" stroke="{stroke}" stroke-opacity="0.25" stroke-width="1" />',
            f'<line x1="168" y1="{pad_top + 10}" x2="168" y2="{height - 28}" stroke="{stroke}" stroke-opacity="0.35" stroke-width="1" />',
        ]

        for idx, node in enumerate(nodes):
            y = pad_top + idx * row_h
            time_txt = escape((node.get("sub") or f"T+{idx + 1}")[:18])
            label = escape((node.get("label") or f"Milestone {idx + 1}")[:58])
            parts.append(
                f'<text x="{pad_x}" y="{y + 22}" fill="{stroke}" font-size="11" font-family="ui-monospace,monospace">{time_txt}</text>'
            )
            parts.append(
                f'<circle cx="168" cy="{y + 18}" r="4.5" fill="{bg_hex}" stroke="{stroke}" stroke-width="1.5" />'
            )
            parts.append(
                f'<rect x="192" y="{y}" width="{width - 192 - pad_x}" height="38" rx="7" fill="{card_hex}" stroke="{stroke}" stroke-opacity="0.45" stroke-width="1" />'
            )
            parts.append(
                f'<text x="206" y="{y + 23}" fill="{fg_hex}" font-size="12.5" font-weight="500">{label}</text>'
            )

        parts.append("</svg>")
        return "".join(parts)

    def create_and_save(
        self,
        title: str,
        nodes: list[dict[str, str]],
        diagram_type: str = "flowchart",
        accent: str = "cyan",
    ) -> dict[str, Any]:
        svg = self.render_svg(title, nodes, diagram_type=diagram_type, accent=accent)
        now = utc_now_iso()
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO diagrams (title, diagram_type, svg_content, created_at) VALUES (?, ?, ?, ?)",
                (title, diagram_type, svg, now),
            )
            did = cur.lastrowid
        return {
            "id": did,
            "title": title,
            "diagram_type": diagram_type,
            "svg_content": svg,
            "created_at": now,
        }

    def list_diagrams(self, limit: int = 12) -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM diagrams ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_diagram(self, diagram_id: int) -> bool:
        with get_conn() as conn:
            cur = conn.execute("DELETE FROM diagrams WHERE id = ?", (diagram_id,))
            return cur.rowcount > 0

    @staticmethod
    def parse_prompt_to_nodes(prompt_text: str) -> list[dict[str, str]]:
        cleaned = re.sub(
            r"^(draw|create|make|visualize|build)\s+(a\s+)?(flowchart|diagram|timeline|roadmap)(\s+(of|for))?\s*",
            "",
            prompt_text.strip(),
            flags=re.IGNORECASE,
        )
        parts = [p.strip() for p in re.split(r"\s*(?:->|→|,|;|\bthen\b)\s*", cleaned) if p.strip()]
        if len(parts) <= 1:
            parts = [cleaned or "Understand Goal", "Plan Steps", "Execute", "Verify Output"]
        return [{"label": p, "sub": f"Step {i + 1}"} for i, p in enumerate(parts[:8])]
