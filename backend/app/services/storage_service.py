from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
from typing import Any
import xml.etree.ElementTree as ET
import zipfile


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def attachments_root() -> Path:
    d = _project_root() / "data" / "attachments"
    d.mkdir(parents=True, exist_ok=True)
    return d


def resolve_local_folder(folder_or_path: str = "Desktop") -> Path:
    raw = (folder_or_path or "Desktop").strip()
    low = raw.lower()
    home = Path.home()
    named = {
        "desktop": home / "Desktop",
        "downloads": home / "Downloads",
        "documents": home / "Documents",
        "pictures": home / "Pictures",
        "videos": home / "Videos",
        "attachments": attachments_root(),
        "exports": _project_root() / "data" / "studio_exports",
    }
    if low in named:
        p = named[low]
        p.mkdir(parents=True, exist_ok=True)
        return p
    candidate = Path(raw).expanduser()
    if candidate.exists():
        return candidate
    return home / "Desktop"


def list_local_files(folder: str = "Desktop", query: str = "", limit: int = 30) -> dict[str, Any]:
    target = resolve_local_folder(folder)
    if not target.exists() or not target.is_dir():
        return {"folder": str(target), "count": 0, "items": []}
    q = (query or "").strip().lower()
    items: list[dict[str, Any]] = []
    try:
        entries = list(target.iterdir())
    except Exception as exc:
        return {"folder": str(target), "count": 0, "items": [], "error": str(exc)}

    entries.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    for p in entries:
        if q and q not in p.name.lower():
            continue
        try:
            st = p.stat()
            items.append(
                {
                    "name": p.name,
                    "path": str(p),
                    "is_dir": p.is_dir(),
                    "ext": p.suffix.lower(),
                    "size_bytes": 0 if p.is_dir() else st.st_size,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                }
            )
        except Exception:
            continue
        if len(items) >= max(1, min(limit, 100)):
            break
    return {"folder": str(target), "count": len(items), "items": items}


def find_local_file(query_or_path: str, allowed_exts: tuple[str, ...] = ()) -> Path | None:
    raw = (query_or_path or "").strip()
    if not raw:
        return None
    direct = Path(raw).expanduser()
    if direct.exists() and direct.is_file():
        return direct

    q = raw.lower()
    search_dirs = [
        attachments_root(),
        Path.home() / "Desktop",
        Path.home() / "Pictures",
        Path.home() / "Downloads",
        Path.home() / "Documents",
    ]
    best: list[Path] = []
    for d in search_dirs:
        if not d.exists():
            continue
        for p in d.rglob("*"):
            if not p.is_file():
                continue
            if allowed_exts and p.suffix.lower() not in allowed_exts:
                continue
            if q in p.name.lower():
                best.append(p)
                if len(best) >= 20:
                    break
        if best:
            break
    if not best:
        return None
    best.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return best[0]


def read_local_document(file_path: str, max_chars: int = 8000) -> dict[str, Any]:
    p = find_local_file(file_path) or Path(file_path).expanduser()
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": f"File not found: {file_path}"}
    ext = p.suffix.lower()
    text = ""
    if ext == ".docx":
        try:
            with zipfile.ZipFile(p) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            text = " ".join("".join(el.itertext()) for el in root.iter() if el.tag.endswith("}p"))
        except Exception as exc:
            return {"ok": False, "path": str(p), "error": f"Could not parse docx: {exc}"}
    elif ext == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(p))
            pages = [page.extract_text() or "" for page in reader.pages[:25]]
            text = "\n".join(pages).strip()
        except Exception as exc:
            return {"ok": False, "path": str(p), "error": f"Could not parse pdf: {exc}"}
    elif ext in (".txt", ".md", ".json", ".csv", ".py", ".js", ".html", ".css", ".log", ".yaml", ".yml", ".xml", ".bat"):
        text = p.read_text(encoding="utf-8", errors="replace")
    else:
        return {
            "ok": True,
            "path": str(p),
            "name": p.name,
            "ext": ext,
            "size_bytes": p.stat().st_size,
            "text_preview": f"[Binary/media file: {p.name} ({p.stat().st_size} bytes)]",
        }
    return {
        "ok": True,
        "path": str(p),
        "name": p.name,
        "ext": ext,
        "size_bytes": p.stat().st_size,
        "text_preview": text[:max_chars],
    }


def _safe_rel_name(filename: str) -> Path:
    parts = [re.sub(r"[^a-zA-Z0-9._ -]", "_", seg).strip() for seg in re.split(r"[/\\]+", filename or "file")]
    clean = [seg for seg in parts if seg and seg not in (".", "..")]
    return Path(*clean) if clean else Path("attachment.bin")


def save_uploaded_files(items: list[tuple[str, bytes]]) -> list[dict[str, Any]]:
    batch_dir = attachments_root() / datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    batch_dir.mkdir(parents=True, exist_ok=True)
    saved: list[dict[str, Any]] = []
    for raw_name, content in items:
        rel = _safe_rel_name(raw_name)
        dest = batch_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        ext = dest.suffix.lower()
        kind = (
            "image"
            if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")
            else ("video" if ext in (".mp4", ".mov", ".webm", ".mkv", ".avi") else "document")
        )
        preview = ""
        if kind == "document" and ext in (".txt", ".md", ".json", ".csv", ".py", ".log", ".docx"):
            doc = read_local_document(str(dest), max_chars=600)
            preview = doc.get("text_preview", "")[:300]
        saved.append(
            {
                "name": dest.name,
                "relative_path": str(rel).replace("\\", "/"),
                "path": str(dest),
                "ext": ext,
                "kind": kind,
                "size_bytes": len(content),
                "preview": preview,
            }
        )
    return saved


def _resolve_target_path(raw_path: str, default_base: str = "Desktop") -> Path:
    raw = (raw_path or "").strip()
    if not raw:
        return resolve_local_folder(default_base)
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    found = find_local_file(raw)
    if found:
        return found
    return resolve_local_folder(default_base) / raw


def manage_local_file(action: str, source_path: str, destination_path: str = "") -> dict[str, Any]:
    """Create folders, rename, move, copy, or delete local files/folders."""
    act = (action or "").strip().lower()
    src = _resolve_target_path(source_path)

    if act == "create_folder":
        src.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "action": act, "path": str(src)}

    if not src.exists():
        return {"ok": False, "action": act, "error": f"Source not found: {source_path}"}

    if act == "delete":
        if src.is_dir():
            shutil.rmtree(src)
        else:
            src.unlink()
        return {"ok": True, "action": act, "deleted": str(src)}

    if act in ("rename", "move", "copy"):
        if not (destination_path or "").strip():
            return {"ok": False, "action": act, "error": "destination_path is required"}
        dest_raw = Path(destination_path.strip()).expanduser()
        dest = dest_raw if dest_raw.is_absolute() else (src.parent / dest_raw if act == "rename" else _resolve_target_path(destination_path))
        if dest.exists() and dest.is_dir() and act in ("move", "copy"):
            dest = dest / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if act == "copy":
            if src.is_dir():
                shutil.copytree(src, dest, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dest)
        else:
            shutil.move(str(src), str(dest))
        return {"ok": True, "action": act, "source": str(src), "destination": str(dest)}

    return {"ok": False, "action": act, "error": f"Unsupported action: {action}"}


def organize_local_folder(folder: str = "Desktop") -> dict[str, Any]:
    """Organize loose files in a folder (e.g. Desktop, Downloads) into category subfolders."""
    target = resolve_local_folder(folder)
    if not target.exists() or not target.is_dir():
        return {"ok": False, "error": f"Folder not found: {folder}"}
    categories = {
        "Images": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"},
        "Videos": {".mp4", ".mov", ".webm", ".mkv", ".avi"},
        "Documents": {".pdf", ".docx", ".doc", ".txt", ".md", ".csv", ".xlsx", ".pptx"},
        "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
        "Code": {".py", ".js", ".ts", ".html", ".css", ".json", ".yaml", ".yml"},
    }
    moved: list[dict[str, str]] = []
    for item in list(target.iterdir()):
        if not item.is_file() or item.suffix.lower() in (".lnk", ".url", ".ini"):
            continue
        ext = item.suffix.lower()
        bucket = next((cat for cat, exts in categories.items() if ext in exts), "Other")
        dest_dir = target / bucket
        dest_dir.mkdir(exist_ok=True)
        dest = dest_dir / item.name
        if dest.exists():
            dest = dest_dir / f"{item.stem}_{datetime.now(timezone.utc).strftime('%H%M%S')}{item.suffix}"
        shutil.move(str(item), str(dest))
        moved.append({"file": item.name, "folder": bucket})
    return {"ok": True, "folder": str(target), "moved_count": len(moved), "moved": moved[:30]}
