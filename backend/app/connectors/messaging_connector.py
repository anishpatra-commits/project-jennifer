import asyncio
import json
import re
import shutil
import subprocess
from typing import Any
from urllib.parse import quote
import httpx

from app.connectors.google_connector import GoogleConnector
from app.core.config import get_settings
from app.core.database import get_conn, utc_now_iso


class MessagingConnector:
    """Unified Phase 3 Messaging Hub for WhatsApp QR Bridge, Android SMS Bridge, and Email."""

    def __init__(self, google: GoogleConnector | None = None):
        self.google = google or GoogleConnector()

    def _resolve_contact(self, recipient: str) -> dict[str, Any] | None:
        clean = recipient.strip()
        with get_conn() as conn:
            row = conn.execute(
                """
                SELECT * FROM contacts
                WHERE LOWER(name) = LOWER(?) OR phone = ? OR whatsapp_id = ?
                LIMIT 1
                """,
                (clean, clean, clean),
            ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT * FROM contacts WHERE LOWER(name) LIKE LOWER(?) LIMIT 1",
                    (f"%{clean}%",),
                ).fetchone()
        return dict(row) if row else None

    def log_message(
        self,
        channel: str,
        direction: str,
        sender: str,
        recipient: str,
        body: str,
        status: str = "logged",
        project_tag: str = "",
        external_id: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with get_conn() as conn:
            if external_id:
                existing = conn.execute(
                    "SELECT * FROM messages WHERE channel = ? AND external_id = ? LIMIT 1",
                    (channel, external_id),
                ).fetchone()
                if existing:
                    return dict(existing)
            cur = conn.execute(
                """
                INSERT INTO messages (channel, direction, sender, recipient, project_tag, body, status, external_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (channel, direction, sender, recipient, project_tag, body, status, external_id, now),
            )
            mid = cur.lastrowid
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
        return dict(row)

    def list_messages(
        self,
        channel: str | None = None,
        project_tag: str | None = None,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM messages WHERE 1=1"
        params: list[Any] = []
        if channel:
            query += " AND channel = ?"
            params.append(channel)
        if project_tag:
            query += " AND LOWER(project_tag) = LOWER(?)"
            params.append(project_tag)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with get_conn() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    # --- WhatsApp QR Bridge ---
    async def get_whatsapp_status(self) -> dict[str, Any]:
        url = get_settings().whatsapp_bridge_url.rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"{url}/status")
                r.raise_for_status()
                data = r.json()
                data["bridge_online"] = True
                return data
        except Exception:
            return {
                "bridge_online": False,
                "connected": False,
                "state": "bridge_offline",
                "qr_data_url": "",
                "pairing_code": "",
                "last_error": "",
            }

    async def connect_whatsapp(self, fresh: bool = False) -> dict[str, Any]:
        url = get_settings().whatsapp_bridge_url.rstrip("/")
        async with httpx.AsyncClient(timeout=12.0) as client:
            r = await client.post(f"{url}/connect", json={"fresh": fresh})
            r.raise_for_status()
            data = r.json()
            data["bridge_online"] = True
            return data

    async def request_whatsapp_pairing_code(self, phone: str) -> dict[str, Any]:
        settings = get_settings()
        url = settings.whatsapp_bridge_url.rstrip("/")
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                f"{url}/pair-code",
                json={
                    "phone": phone,
                    "defaultCountryCode": settings.whatsapp_default_country_code,
                },
            )
            data = r.json()
            if r.status_code >= 400:
                raise RuntimeError(data.get("error", f"HTTP {r.status_code}"))
            data["bridge_online"] = True
            return data

    async def logout_whatsapp(self) -> dict[str, Any]:
        url = get_settings().whatsapp_bridge_url.rstrip("/")
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(f"{url}/logout")
            r.raise_for_status()
            return r.json()

    async def list_whatsapp_chats(self) -> list[dict[str, Any]]:
        url = get_settings().whatsapp_bridge_url.rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"{url}/chats")
                r.raise_for_status()
                return r.json().get("chats", [])
        except Exception:
            return []

    async def list_whatsapp_messages(self, query: str = "", limit: int = 20) -> dict[str, Any]:
        """Read recent incoming/outgoing WhatsApp messages from the live bridge + SQLite log."""
        url = get_settings().whatsapp_bridge_url.rstrip("/")
        bridge_msgs: list[dict[str, Any]] = []
        bridge_online = False
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                r = await client.get(f"{url}/messages", params={"query": query, "limit": limit})
                r.raise_for_status()
                bridge_msgs = r.json().get("messages") or []
                bridge_online = True
        except Exception:
            pass

        db_msgs = self.list_messages(channel="whatsapp", limit=limit * 2)
        q_lower = query.strip().lower()
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for m in [*bridge_msgs, *db_msgs]:
            if q_lower and q_lower not in (
                f"{m.get('sender', '')} {m.get('recipient', '')} {m.get('chat_name', '')} {m.get('body', '')}"
            ).lower():
                continue
            key = m.get("external_id") or f"{m.get('sender')}:{m.get('body')}:{m.get('created_at', '')[:16]}"
            if key in seen:
                continue
            seen.add(key)
            merged.append(m)
        return {
            "bridge_online": bridge_online,
            "count": len(merged[:limit]),
            "messages": merged[:limit],
        }

    async def send_whatsapp(
        self, recipient: str, message: str, project_tag: str = ""
    ) -> dict[str, Any]:
        contact = self._resolve_contact(recipient)
        target = recipient
        if contact:
            target = contact.get("whatsapp_id") or contact.get("phone") or recipient

        settings = get_settings()
        url = settings.whatsapp_bridge_url.rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                r = await client.post(
                    f"{url}/send",
                    json={
                        "recipient": target,
                        "message": message,
                        "defaultCountryCode": settings.whatsapp_default_country_code,
                    },
                )
                data = r.json()
                if r.status_code == 200 and data.get("sent"):
                    logged = self.log_message(
                        channel="whatsapp",
                        direction="out",
                        sender="me",
                        recipient=f"{recipient} ({data.get('jid', target)})",
                        body=message,
                        status="sent",
                        project_tag=project_tag,
                        external_id=data.get("message_id", ""),
                    )
                    return {"sent": True, "mode": "baileys_bridge", **data, "logged": logged}
                err = data.get("error", f"HTTP {r.status_code}")
        except Exception as exc:
            err = f"WhatsApp bridge unreachable: {exc}"

        digits = re.sub(r"[^\d]", "", target)
        wa_link = f"https://wa.me/{digits}?text={quote(message)}" if len(digits) >= 8 else ""
        logged = self.log_message(
            channel="whatsapp",
            direction="out",
            sender="me",
            recipient=recipient,
            body=message,
            status="queued_offline",
            project_tag=project_tag,
        )
        return {
            "sent": False,
            "error": err,
            "wa_link": wa_link,
            "logged": logged,
        }

    # --- Android SMS Bridge ---
    def _get_termux_url(self) -> str:
        env_url = get_settings().termux_sms_url.strip()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT value_json FROM user_profile WHERE key = 'sms_bridge_config'"
            ).fetchone()
        if row:
            try:
                saved = json.loads(row["value_json"]).get("termux_sms_url", "").strip()
                if saved:
                    return saved
            except Exception:
                pass
        return env_url

    def save_sms_config(self, termux_sms_url: str) -> dict[str, Any]:
        clean = termux_sms_url.strip()
        with get_conn() as conn:
            if clean:
                conn.execute(
                    """
                    INSERT INTO user_profile (key, value_json, updated_at) VALUES ('sms_bridge_config', ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                    """,
                    (json.dumps({"termux_sms_url": clean}), utc_now_iso()),
                )
            else:
                conn.execute("DELETE FROM user_profile WHERE key = 'sms_bridge_config'")
        return self.get_sms_status()

    @staticmethod
    def _find_kdeconnect_cli() -> str | None:
        from pathlib import Path
        found = shutil.which("kdeconnect-cli")
        if found:
            return found
        for candidate in (
            Path(r"C:\Program Files\KDE Connect\bin\kdeconnect-cli.exe"),
            Path(r"C:\Program Files (x86)\KDE Connect\bin\kdeconnect-cli.exe"),
        ):
            if candidate.exists():
                return str(candidate)
        return None

    def get_sms_status(self) -> dict[str, Any]:
        termux_url = self._get_termux_url()
        kde_available = bool(self._find_kdeconnect_cli())
        mode = "termux" if termux_url else ("kdeconnect" if kde_available else "not_configured")
        return {
            "configured": mode != "not_configured",
            "mode": mode,
            "termux_sms_url": termux_url,
            "kdeconnect_available": kde_available,
        }

    async def send_sms(self, recipient: str, message: str, project_tag: str = "") -> dict[str, Any]:
        contact = self._resolve_contact(recipient)
        target = (contact.get("phone") if contact else "") or recipient
        termux_url = self._get_termux_url()

        # 1. Termux / Tasker HTTP bridge on Android
        if termux_url:
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    r = await client.post(
                        termux_url,
                        json={"number": target, "message": message},
                    )
                    r.raise_for_status()
                logged = self.log_message(
                    channel="sms",
                    direction="out",
                    sender="me",
                    recipient=target,
                    body=message,
                    status="sent_termux",
                    project_tag=project_tag,
                )
                return {"sent": True, "mode": "termux_http", "recipient": target, "logged": logged}
            except Exception as exc:
                return {"sent": False, "mode": "termux_http", "error": str(exc)}

        # 2. KDE Connect CLI if available
        kde = self._find_kdeconnect_cli()
        if kde:
            try:
                proc = await asyncio.to_thread(
                    subprocess.run,
                    [kde, "--send-sms", message, "--destination", target],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if proc.returncode == 0:
                    logged = self.log_message(
                        channel="sms",
                        direction="out",
                        sender="me",
                        recipient=target,
                        body=message,
                        status="sent_kdeconnect",
                        project_tag=project_tag,
                    )
                    return {"sent": True, "mode": "kdeconnect", "recipient": target, "logged": logged}
            except Exception:
                pass

        logged = self.log_message(
            channel="sms",
            direction="out",
            sender="me",
            recipient=target,
            body=message,
            status="not_configured",
            project_tag=project_tag,
        )
        return {
            "sent": False,
            "mode": "not_configured",
            "error": "Set TERMUX_SMS_URL in .env or pair Android via KDE Connect to send real SMS.",
            "logged": logged,
        }

    # --- Email Dispatch ---
    async def send_email(
        self, recipient: str, subject: str, body: str, project_tag: str = ""
    ) -> dict[str, Any]:
        contact = self._resolve_contact(recipient)
        to_addr = (contact.get("email") if contact else "") or recipient
        res = await self.google.send_email(to_addr, subject or "Message from Jennifer", body)
        status = "sent" if res.get("sent") else "not_configured"
        logged = self.log_message(
            channel="email",
            direction="out",
            sender="me",
            recipient=to_addr,
            body=f"[{subject}] {body}",
            status=status,
            project_tag=project_tag,
        )
        return {**res, "logged": logged}
