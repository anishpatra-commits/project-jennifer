"""Document-aware & contextual chunking pipeline integrated with storage_service."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
from typing import Any
import uuid
import xml.etree.ElementTree as ET
import zipfile

from app.core.config import get_settings
from app.services.storage_service import attachments_root, resolve_local_folder

SUPPORTED_RAG_EXTS = {
    ".pdf",
    ".docx",
    ".md",
    ".txt",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".csv",
    ".html",
    ".css",
    ".yaml",
    ".yml",
    ".log",
}

_SKIP_DIR_NAMES = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "qdrant_rag",
    "chrome_jennifer_profile",
    ".wwebjs_auth",
    ".wwebjs_cache",
}


def get_rag_storage_dirs() -> list[Path]:
    """Return configured storage directories to index and watch."""
    settings = get_settings()
    dirs: list[Path] = []
    raw = (settings.rag_storage_dirs or "").strip()
    if raw:
        for part in raw.split(","):
            tok = part.strip()
            if not tok:
                continue
            p = resolve_local_folder(tok) if tok.lower() in {"desktop", "downloads", "documents", "pictures", "videos", "attachments", "exports"} else Path(tok).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            if p not in dirs:
                dirs.append(p)
        return dirs

    for default_name in ("Desktop", "Documents", "attachments"):
        p = resolve_local_folder(default_name)
        if p.exists() and p not in dirs:
            dirs.append(p)
    drive_dir = Path(settings.local_drive_sync_dir).expanduser()
    if drive_dir.exists() and drive_dir not in dirs:
        dirs.append(drive_dir)
    return dirs


def should_index_file(path: Path, max_file_mb: float = 12.0) -> bool:
    """Return True if path is a supported document/code file outside ignored system dirs."""
    if not path.exists() or not path.is_file():
        return False
    if path.suffix.lower() not in SUPPORTED_RAG_EXTS:
        return False
    if any(part in _SKIP_DIR_NAMES or part.startswith(".") for part in path.parts[:-1]):
        return False
    try:
        if path.stat().st_size > max_file_mb * 1024 * 1024 or path.stat().st_size == 0:
            return False
    except OSError:
        return False
    return True


def compute_file_hash(path: Path) -> str:
    """Compute SHA-256 content hash for incremental change detection."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def infer_project_tag(path: Path, roots: list[Path] | None = None) -> str:
    """Derive a clean project_tag from the immediate subfolder under a storage root."""
    resolved = path.resolve()
    for root in roots or []:
        try:
            rel = resolved.relative_to(root.resolve())
            if len(rel.parts) >= 2:
                return rel.parts[0]
            return root.name.lower()
        except ValueError:
            continue
    return resolved.parent.name or "general"


def _docx_sections(path: Path) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    with zipfile.ZipFile(path) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns_w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    body = root.find(f"{ns_w}body") or root
    cur_section = "Overview"
    buf: list[str] = []

    def _flush() -> None:
        txt = "\n".join(x for x in buf if x.strip()).strip()
        if txt:
            sections.append({"section": cur_section, "page": None, "text": txt})
        buf.clear()

    for child in list(body):
        tag = child.tag
        if tag == f"{ns_w}p":
            p_style = ""
            ppr = child.find(f"{ns_w}pPr")
            if ppr is not None:
                ps = ppr.find(f"{ns_w}pStyle")
                if ps is not None:
                    p_style = ps.attrib.get(f"{ns_w}val", "") or ps.attrib.get("val", "")
            text = "".join(child.itertext()).strip()
            if not text:
                continue
            if "heading" in p_style.lower() or "title" in p_style.lower():
                _flush()
                cur_section = text[:100]
            else:
                buf.append(text)
        elif tag == f"{ns_w}tbl":
            rows_md: list[str] = []
            for r_idx, tr in enumerate(child.findall(f"{ns_w}tr")):
                cells = [
                    re.sub(r"\s+", " ", "".join(tc.itertext())).strip()
                    for tc in tr.findall(f"{ns_w}tc")
                ]
                if any(cells):
                    rows_md.append("| " + " | ".join(cells) + " |")
                    if r_idx == 0:
                        rows_md.append("| " + " | ".join("---" for _ in cells) + " |")
            if rows_md:
                buf.append("\n".join(rows_md))
    _flush()
    return sections


def _pdf_sections(path: Path) -> list[dict[str, Any]]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    sections: list[dict[str, Any]] = []
    cur_section = "Document Start"
    for idx, page in enumerate(reader.pages[:80], start=1):
        raw = (page.extract_text() or "").strip()
        if not raw:
            continue
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if lines:
            first = lines[0]
            if len(first) <= 85 and (first.istitle() or first.isupper() or re.match(r"^(?:\d+\.?\s+|Chapter|Section)", first, re.I)):
                cur_section = first[:100]
        sections.append({"section": cur_section, "page": idx, "text": "\n".join(lines)})
    return sections


def _markdown_or_text_sections(text: str, ext: str) -> list[dict[str, Any]]:
    if ext in (".py", ".js", ".ts", ".tsx", ".jsx"):
        blocks = re.split(r"(?m)^(?=(?:def |async def |class |function |export (?:async )?function |export class ))", text)
        out: list[dict[str, Any]] = []
        for blk in blocks:
            b = blk.strip()
            if not b:
                continue
            first_line = b.splitlines()[0].strip()[:90]
            out.append({"section": first_line or "Code", "page": None, "text": b})
        return out or [{"section": "Code", "page": None, "text": text}]

    lines = text.splitlines()
    sections: list[dict[str, Any]] = []
    cur_section = "Overview"
    buf: list[str] = []
    for ln in lines:
        m = re.match(r"^\s{0,3}(#{1,4})\s+(.+?)\s*$", ln)
        if m:
            txt = "\n".join(buf).strip()
            if txt:
                sections.append({"section": cur_section, "page": None, "text": txt})
            buf = []
            cur_section = m.group(2).strip()[:100]
        else:
            buf.append(ln)
    tail = "\n".join(buf).strip()
    if tail:
        sections.append({"section": cur_section, "page": None, "text": tail})
    return sections


def parse_document_sections(path: Path) -> list[dict[str, Any]]:
    """Parse PDF, DOCX, Markdown, TXT, or code into heading/page/table-preserving sections."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return _pdf_sections(path)
    if ext == ".docx":
        return _docx_sections(path)
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if not text:
        return []
    return _markdown_or_text_sections(text, ext)


def _split_preserving_tables(text: str, max_chars: int = 950, overlap_chars: int = 140) -> list[str]:
    """Split text into coherent chunks while keeping Markdown tables intact where possible."""
    paragraphs = re.split(r"\n{2,}", text.strip())
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        p = para.strip()
        if not p:
            continue
        if len(current) + len(p) + 2 <= max_chars:
            current = f"{current}\n\n{p}".strip() if current else p
            continue
        if current:
            chunks.append(current)
            tail = current[-overlap_chars:].strip() if overlap_chars > 0 and len(current) > overlap_chars else ""
            current = f"{tail}\n\n{p}".strip() if tail and len(p) < max_chars else ""
        if len(p) <= max_chars:
            if not current:
                current = p
        else:
            start = 0
            while start < len(p):
                piece = p[start : start + max_chars].strip()
                if piece:
                    chunks.append(piece)
                if start + max_chars >= len(p):
                    break
                start += max(120, max_chars - overlap_chars)
            current = ""
    if current:
        chunks.append(current)
    return chunks


def _build_contextual_header(file_name: str, section: str, page: int | None, chunk_text: str) -> str:
    """Generate a concise 1-2 sentence contextual header describing document, section, and focus."""
    clean = re.sub(r"\s+", " ", chunk_text).strip()
    first_sentence = re.split(r"(?<=[.!?])\s+", clean)[0][:180]
    page_note = f" (Page {page})" if page else ""
    return (
        f"This excerpt comes from the '{section}' section{page_note} of '{file_name}'. "
        f"It covers: {first_sentence}"
    )


def ingest_file(
    path: Path,
    roots: list[Path] | None = None,
    project_tag: str | None = None,
    content_hash: str | None = None,
) -> list[dict[str, Any]]:
    """Parse and chunk a file into contextual RAG records with full metadata."""
    if not should_index_file(path):
        return []
    sections = parse_document_sections(path)
    if not sections:
        return []

    st = path.stat()
    file_hash = content_hash or compute_file_hash(path)
    resolved_path = str(path.resolve())
    tag = project_tag or infer_project_tag(path, roots)
    last_modified = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
    last_modified_ts = float(st.st_mtime)
    ext = path.suffix.lower().lstrip(".")

    records: list[dict[str, Any]] = []
    chunk_idx = 0
    for sec in sections:
        pieces = _split_preserving_tables(sec["text"])
        for piece in pieces:
            header = _build_contextual_header(path.name, sec["section"], sec["page"], piece)
            contextual = f"{header}\n\n{piece}"
            point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{resolved_path}::{chunk_idx}"))
            records.append(
                {
                    "id": point_id,
                    "file_path": resolved_path,
                    "file_name": path.name,
                    "file_type": ext,
                    "last_modified": last_modified,
                    "last_modified_ts": last_modified_ts,
                    "project_tag": tag,
                    "content_hash": file_hash,
                    "section": sec["section"],
                    "page": sec["page"],
                    "chunk_index": chunk_idx,
                    "context_header": header,
                    "raw_text": piece,
                    "contextual_text": contextual,
                }
            )
            chunk_idx += 1
    return records
