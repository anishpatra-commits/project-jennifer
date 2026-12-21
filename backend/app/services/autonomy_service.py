import json
from typing import Any

from app.core.database import get_conn, utc_now_iso


LOW_RISK_TOOLS = {
    "create_task",
    "complete_task",
    "generate_daily_checklist",
    "generate_schedule",
    "add_memory",
    "search_memory",
    "create_reminder",
    "add_exam",
    "add_project",
    "generate_diagram",
    "read_emails",
    "read_whatsapp_messages",
    "draft_email",
    "sync_calendar",
    "list_drive_files",
    "lookup_youtube",
    "get_youtube_channel",
    "web_search",
    "fetch_webpage",
    "open_in_chrome",
    "chrome_list_tabs",
    "chrome_switch_tab",
    "chrome_tab_action",
    "verify_submission",
    "list_state",
}

HIGH_RISK_TOOLS = {
    "send_whatsapp_message",
    "send_sms",
    "send_email",
    "answer_phone_call",
    "submit_file",
    "create_youtube_playlist",
    "add_video_to_playlist",
    "update_youtube_video",
    "publish_flow_video_to_youtube",
}


class AutonomyService:
    """Enforces two-tier tool permissions and maintains the autonomous audit log."""

    def get_risk_level(self, tool_name: str) -> str:
        return "high" if tool_name in HIGH_RISK_TOOLS else "low"

    def is_trusted_mode(self) -> bool:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT value_json FROM user_profile WHERE key = 'autonomy_trusted_mode'"
            ).fetchone()
        if not row:
            return False
        try:
            return bool(json.loads(row["value_json"]))
        except Exception:
            return False

    def set_trusted_mode(self, enabled: bool) -> bool:
        now = utc_now_iso()
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO user_profile (key, value_json, updated_at) VALUES ('autonomy_trusted_mode', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (json.dumps(enabled), now),
            )
        self.log_action(
            actor="user",
            action=f"Set Trusted Auto-Mode to {enabled}",
            tool_name="autonomy_policy",
            risk_level="low",
            status="executed",
            detail={"trusted_auto_mode": enabled},
        )
        return enabled

    def requires_confirmation(self, tool_name: str) -> bool:
        if self.get_risk_level(tool_name) == "low":
            return False
        return not self.is_trusted_mode()

    def queue_pending_action(self, tool_name: str, payload: dict[str, Any], summary: str) -> dict[str, Any]:
        now = utc_now_iso()
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO pending_actions (tool_name, payload_json, summary, risk_level, status, created_at)
                VALUES (?, ?, ?, 'high', 'pending', ?)
                """,
                (tool_name, json.dumps(payload), summary, now),
            )
            action_id = cur.lastrowid
        self.log_action(
            actor="ultron",
            action=f"Queued approval: {summary}",
            tool_name=tool_name,
            risk_level="high",
            status="awaiting_confirmation",
            detail=payload,
        )
        return {
            "id": action_id,
            "tool_name": tool_name,
            "payload": payload,
            "summary": summary,
            "risk_level": "high",
            "status": "pending",
            "created_at": now,
        }

    def list_pending_actions(self, status: str = "pending") -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_actions WHERE status = ? ORDER BY id DESC LIMIT 50",
                (status,),
            ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "tool_name": r["tool_name"],
                    "payload": json.loads(r["payload_json"]),
                    "summary": r["summary"],
                    "risk_level": r["risk_level"],
                    "status": r["status"],
                    "created_at": r["created_at"],
                    "resolved_at": r["resolved_at"],
                }
            )
        return out

    def resolve_pending_action(self, action_id: int, approved: bool) -> dict[str, Any] | None:
        new_status = "approved" if approved else "rejected"
        now = utc_now_iso()
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM pending_actions WHERE id = ?", (action_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE pending_actions SET status = ?, resolved_at = ? WHERE id = ?",
                (new_status, now, action_id),
            )
        payload = json.loads(row["payload_json"])
        self.log_action(
            actor="user",
            action=f"{'Approved' if approved else 'Rejected'} action #{action_id}: {row['summary']}",
            tool_name=row["tool_name"],
            risk_level=row["risk_level"],
            status=new_status,
            detail=payload,
        )
        return {
            "id": row["id"],
            "tool_name": row["tool_name"],
            "payload": payload,
            "summary": row["summary"],
            "status": new_status,
            "resolved_at": now,
        }

    def log_action(
        self,
        actor: str,
        action: str,
        tool_name: str = "",
        risk_level: str = "low",
        status: str = "executed",
        detail: dict[str, Any] | None = None,
    ) -> None:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (actor, action, tool_name, risk_level, status, detail_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (actor, action, tool_name, risk_level, status, json.dumps(detail or {}), utc_now_iso()),
            )

    def list_audit_logs(self, limit: int = 40) -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {
                "id": r["id"],
                "actor": r["actor"],
                "action": r["action"],
                "tool_name": r["tool_name"],
                "risk_level": r["risk_level"],
                "status": r["status"],
                "detail": json.loads(r["detail_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
