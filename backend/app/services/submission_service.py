from datetime import datetime
from pathlib import Path
import re
from typing import Any

from app.core.config import get_settings
from app.core.database import get_conn, utc_now_iso


class SubmissionService:
    """Tracks deliverables, watches local inbox, verifies file formats/deadlines, and prepares uploads."""

    def _watch_dir(self) -> Path:
        p = Path(get_settings().submissions_watch_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def list_inbox_files(self) -> list[dict[str, Any]]:
        inbox = self._watch_dir()
        files: list[dict[str, Any]] = []
        for p in sorted(inbox.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file():
                files.append(
                    {
                        "name": p.name,
                        "path": str(p),
                        "size_bytes": p.stat().st_size,
                        "ext": p.suffix.lower(),
                    }
                )
        return files

    def create_submission(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        req_fmt = (data.get("required_format") or ".pdf").strip().lower()
        if req_fmt and not req_fmt.startswith("."):
            req_fmt = f".{req_fmt}"
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO file_submissions
                (title, course, portal_url, required_format, naming_pattern, deadline, local_file_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["title"],
                    data.get("course", "General"),
                    data.get("portal_url", ""),
                    req_fmt,
                    data.get("naming_pattern", ""),
                    data.get("deadline"),
                    data.get("local_file_path", ""),
                    now,
                ),
            )
            sid = cur.lastrowid
            row = conn.execute("SELECT * FROM file_submissions WHERE id = ?", (sid,)).fetchone()
        return dict(row)

    def list_submissions(self) -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM file_submissions ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]

    def _resolve_file(self, path_str: str) -> Path | None:
        if not path_str:
            return None
        candidate = Path(path_str)
        if candidate.is_file():
            return candidate
        inbox_candidate = self._watch_dir() / candidate.name
        if inbox_candidate.is_file():
            return inbox_candidate
        return None

    def verify_submission(self, submission_id: int) -> dict[str, Any] | None:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM file_submissions WHERE id = ?", (submission_id,)
            ).fetchone()
            if not row:
                return None
            sub = dict(row)

        issues: list[str] = []
        notes: list[str] = []

        resolved = self._resolve_file(sub["local_file_path"])
        if not resolved:
            issues.append("File not found on disk or in submissions inbox.")
        else:
            size = resolved.stat().st_size
            if size == 0:
                issues.append("File is empty (0 bytes).")
            else:
                notes.append(f"Size OK ({size} bytes)")

            req_ext = (sub["required_format"] or "").lower()
            if req_ext and resolved.suffix.lower() != req_ext:
                issues.append(f"Expected {req_ext} but got {resolved.suffix.lower() or 'no extension'}.")
            elif req_ext:
                # Magic-byte header checks for common formats
                header = resolved.read_bytes()[:8]
                if req_ext == ".pdf" and not header.startswith(b"%PDF-"):
                    issues.append("File extension is .pdf but header is not a valid PDF.")
                elif req_ext in (".zip", ".docx", ".xlsx", ".pptx") and not header.startswith(b"PK"):
                    issues.append(f"File extension is {req_ext} but ZIP/Office signature is invalid.")
                else:
                    notes.append(f"Format {req_ext} verified")

            pattern = (sub.get("naming_pattern") or "").strip()
            if pattern and not re.search(pattern, resolved.name, flags=re.IGNORECASE):
                issues.append(f"Filename '{resolved.name}' does not match required pattern '{pattern}'.")

        deadline = sub.get("deadline")
        if deadline:
            try:
                dl_dt = datetime.fromisoformat(deadline)
                if dl_dt < datetime.now():
                    issues.append(f"Deadline ({deadline}) has passed.")
                else:
                    notes.append(f"Before deadline ({deadline})")
            except Exception:
                notes.append(f"Deadline set: {deadline}")

        status = "verified" if not issues else "failed"
        summary_notes = "; ".join(issues if issues else notes)

        with get_conn() as conn:
            conn.execute(
                """
                UPDATE file_submissions
                SET verification_status = ?, verification_notes = ?, local_file_path = ?
                WHERE id = ?
                """,
                (status, summary_notes, str(resolved) if resolved else sub["local_file_path"], submission_id),
            )
            updated = conn.execute(
                "SELECT * FROM file_submissions WHERE id = ?", (submission_id,)
            ).fetchone()
        return dict(updated)

    def mark_submitted(self, submission_id: int) -> dict[str, Any] | None:
        verified = self.verify_submission(submission_id)
        if not verified:
            return None
        if verified["verification_status"] != "verified":
            return {
                "submitted": False,
                "reason": verified["verification_notes"],
                "submission": verified,
            }

        now = utc_now_iso()
        portal = (verified.get("portal_url") or "").strip()
        mode = "staged_ready" if not portal else "portal_dispatched"
        with get_conn() as conn:
            conn.execute(
                "UPDATE file_submissions SET submission_status = ?, submitted_at = ? WHERE id = ?",
                (mode, now, submission_id),
            )
            updated = conn.execute(
                "SELECT * FROM file_submissions WHERE id = ?", (submission_id,)
            ).fetchone()
        return {"submitted": True, "mode": mode, "submission": dict(updated)}

    def delete_submission(self, submission_id: int) -> bool:
        with get_conn() as conn:
            cur = conn.execute("DELETE FROM file_submissions WHERE id = ?", (submission_id,))
            return cur.rowcount > 0
