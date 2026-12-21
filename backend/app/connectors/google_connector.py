import asyncio
import base64
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import imaplib
import email as py_email
from email.header import decode_header
import json
from pathlib import Path
import re
import secrets
import smtplib
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse
import httpx

from app.core.config import get_settings
from app.core.database import get_conn, utc_now_iso


GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.metadata.readonly",
    "https://www.googleapis.com/auth/youtube",
]


def _decode_mime(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    out: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(str(chunk))
    return "".join(out)


class GoogleConnector:
    """Modular Google Workspace (Gmail, Calendar, Drive) & YouTube connector with zero-cost fallbacks."""

    def __init__(self):
        self._pending_states: set[str] = set()

    def _get_stored_oauth(self) -> dict[str, Any]:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM oauth_tokens WHERE provider = 'google'"
            ).fetchone()
        return dict(row) if row else {}

    def _get_imap_config(self) -> tuple[str, str]:
        settings = get_settings()
        email_addr = settings.gmail_imap_email.strip()
        app_pw = settings.gmail_app_password.strip()
        if email_addr and app_pw:
            return email_addr, app_pw
        with get_conn() as conn:
            row = conn.execute(
                "SELECT value_json FROM user_profile WHERE key = 'gmail_imap_config'"
            ).fetchone()
        if row:
            try:
                cfg = json.loads(row["value_json"])
                return cfg.get("email", ""), cfg.get("app_password", "")
            except Exception:
                pass
        return "", ""

    def _effective_client(self) -> tuple[str, str]:
        settings = get_settings()
        stored = self._get_stored_oauth()
        cid = stored.get("client_id") or settings.google_client_id.strip()
        csec = stored.get("client_secret") or settings.google_client_secret.strip()
        return cid, csec

    def get_status(self) -> dict[str, Any]:
        stored = self._get_stored_oauth()
        cid, csec = self._effective_client()
        imap_email, imap_pw = self._get_imap_config()
        oauth_connected = bool(stored.get("access_token") or stored.get("refresh_token"))
        imap_configured = bool(imap_email and imap_pw)
        return {
            "oauth_configured": bool(cid and csec),
            "oauth_connected": oauth_connected,
            "account_email": stored.get("account_email", ""),
            "imap_configured": imap_configured,
            "imap_email": imap_email if imap_configured else "",
            "redirect_uri": get_settings().google_redirect_uri,
            "local_drive_dir": get_settings().local_drive_sync_dir,
        }

    def save_credentials(
        self,
        client_id: str = "",
        client_secret: str = "",
        gmail_imap_email: str = "",
        gmail_app_password: str = "",
        verify: bool = False,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        clean_email = gmail_imap_email.strip()
        clean_pw = "".join(gmail_app_password.split())
        if verify and clean_email and clean_pw:
            if len(clean_pw) != 16:
                raise ValueError(
                    "Google App Passwords are 16 letters (spaces optional). Your regular Gmail password won't work — create one at Google Account → Security → 2-Step Verification → App Passwords."
                )
            try:
                self._verify_imap_sync(clean_email, clean_pw)
            except Exception as exc:
                raise ValueError(
                    f"Gmail rejected login for {clean_email}: {exc}. Use a fresh 16-letter App Password from Google Account → Security → App Passwords."
                )
        with get_conn() as conn:
            if client_id.strip() and client_secret.strip():
                existing = self._get_stored_oauth()
                if existing:
                    conn.execute(
                        "UPDATE oauth_tokens SET client_id = ?, client_secret = ?, updated_at = ? WHERE provider = 'google'",
                        (client_id.strip(), client_secret.strip(), now),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO oauth_tokens (provider, client_id, client_secret, updated_at)
                        VALUES ('google', ?, ?, ?)
                        """,
                        (client_id.strip(), client_secret.strip(), now),
                    )
            if clean_email and clean_pw:
                conn.execute(
                    """
                    INSERT INTO user_profile (key, value_json, updated_at) VALUES ('gmail_imap_config', ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                    """,
                    (
                        json.dumps(
                            {
                                "email": clean_email,
                                "app_password": clean_pw,
                            }
                        ),
                        now,
                    ),
                )
        return self.get_status()

    @staticmethod
    def _verify_imap_sync(email_addr: str, app_password: str) -> None:
        mail = imaplib.IMAP4_SSL("imap.gmail.com", timeout=12)
        try:
            mail.login(email_addr, app_password)
        finally:
            try:
                mail.logout()
            except Exception:
                pass

    def build_auth_url(self) -> str:
        cid, csec = self._effective_client()
        if not cid or not csec:
            raise ValueError("Google OAuth Client ID and Secret are not configured yet.")
        state = secrets.token_urlsafe(24)
        self._pending_states.add(state)
        params = {
            "client_id": cid,
            "redirect_uri": get_settings().google_redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"

    async def exchange_code(self, code: str, state: str = "") -> dict[str, Any]:
        if state and self._pending_states and state not in self._pending_states:
            raise ValueError("Invalid OAuth state parameter.")
        self._pending_states.discard(state)

        cid, csec = self._effective_client()
        if not cid or not csec:
            raise ValueError("Google OAuth Client ID/Secret missing.")

        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": cid,
                    "client_secret": csec,
                    "redirect_uri": get_settings().google_redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            resp.raise_for_status()
            tok = resp.json()

            account_email = ""
            try:
                uinfo = await client.get(
                    "https://www.googleapis.com/oauth2/v2/userinfo",
                    headers={"Authorization": f"Bearer {tok['access_token']}"},
                )
                if uinfo.status_code == 200:
                    account_email = uinfo.json().get("email", "")
            except Exception:
                pass

        expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=int(tok.get("expires_in", 3600)))
        ).isoformat()
        now = utc_now_iso()
        with get_conn() as conn:
            existing = self._get_stored_oauth()
            refresh = tok.get("refresh_token") or existing.get("refresh_token", "")
            conn.execute(
                """
                INSERT INTO oauth_tokens (provider, access_token, refresh_token, expires_at, scopes, account_email, client_id, client_secret, updated_at)
                VALUES ('google', ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    access_token = excluded.access_token,
                    refresh_token = CASE WHEN excluded.refresh_token != '' THEN excluded.refresh_token ELSE oauth_tokens.refresh_token END,
                    expires_at = excluded.expires_at,
                    scopes = excluded.scopes,
                    account_email = CASE WHEN excluded.account_email != '' THEN excluded.account_email ELSE oauth_tokens.account_email END,
                    updated_at = excluded.updated_at
                """,
                (
                    tok["access_token"],
                    refresh,
                    expires_at,
                    tok.get("scope", " ".join(GOOGLE_SCOPES)),
                    account_email,
                    cid,
                    csec,
                    now,
                ),
            )
        return self.get_status()

    def disconnect(self) -> dict[str, Any]:
        with get_conn() as conn:
            conn.execute(
                "UPDATE oauth_tokens SET access_token = '', refresh_token = '', expires_at = '', account_email = '', updated_at = ? WHERE provider = 'google'",
                (utc_now_iso(),),
            )
            conn.execute("DELETE FROM user_profile WHERE key = 'gmail_imap_config'")
        return self.get_status()

    async def _get_access_token(self) -> str | None:
        stored = self._get_stored_oauth()
        token = stored.get("access_token", "")
        if not token:
            return None
        expires_at = stored.get("expires_at", "")
        if expires_at:
            try:
                exp_dt = datetime.fromisoformat(expires_at)
                if datetime.now(timezone.utc) + timedelta(minutes=2) < exp_dt:
                    return token
            except Exception:
                return token

        refresh = stored.get("refresh_token", "")
        cid, csec = self._effective_client()
        if not refresh or not cid or not csec:
            return token

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": cid,
                    "client_secret": csec,
                    "refresh_token": refresh,
                    "grant_type": "refresh_token",
                },
            )
            if resp.status_code != 200:
                return token
            data = resp.json()
        new_exp = (
            datetime.now(timezone.utc) + timedelta(seconds=int(data.get("expires_in", 3600)))
        ).isoformat()
        with get_conn() as conn:
            conn.execute(
                "UPDATE oauth_tokens SET access_token = ?, expires_at = ?, updated_at = ? WHERE provider = 'google'",
                (data["access_token"], new_exp, utc_now_iso()),
            )
        return data["access_token"]

    # --- Gmail ---
    async def list_recent_emails(self, limit: int = 8) -> dict[str, Any]:
        token = await self._get_access_token()
        if token:
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx.AsyncClient(timeout=15.0) as client:
                lst = await client.get(
                    "https://gmail.googleapis.com/gmail/v1/users/me/messages",
                    headers=headers,
                    params={"maxResults": limit},
                )
                lst.raise_for_status()
                msgs = lst.json().get("messages") or []
                emails: list[dict[str, str]] = []
                for m in msgs[:limit]:
                    detail = await client.get(
                        f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{m['id']}",
                        headers=headers,
                        params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
                    )
                    if detail.status_code == 200:
                        d = detail.json()
                        hdrs = {
                            h["name"]: h["value"]
                            for h in d.get("payload", {}).get("headers", [])
                        }
                        emails.append(
                            {
                                "id": m["id"],
                                "from": hdrs.get("From", ""),
                                "subject": hdrs.get("Subject", "(No Subject)"),
                                "date": hdrs.get("Date", ""),
                                "snippet": d.get("snippet", ""),
                            }
                        )
            return {"connected": True, "mode": "gmail_oauth", "emails": emails}

        imap_email, imap_pw = self._get_imap_config()
        if imap_email and imap_pw:
            try:
                emails = await asyncio.to_thread(self._fetch_imap_emails, imap_email, imap_pw, limit)
                return {"connected": True, "mode": "gmail_imap", "emails": emails}
            except Exception as exc:
                return {
                    "connected": False,
                    "mode": "gmail_imap_error",
                    "emails": [],
                    "message": f"Gmail login failed ({exc}). Reconnect with a 16-letter App Password in SKILLS → Communication Hub → Email.",
                }

        return {
            "connected": False,
            "mode": "not_configured",
            "emails": [],
            "message": "Connect Gmail App Password or Google OAuth2 in SKILLS → Communication Hub → Email.",
        }

    @staticmethod
    def _fetch_imap_emails(email_addr: str, app_password: str, limit: int) -> list[dict[str, str]]:
        mail = imaplib.IMAP4_SSL("imap.gmail.com")
        try:
            mail.login(email_addr, app_password)
            mail.select("INBOX")
            _, data = mail.search(None, "ALL")
            ids = (data[0] or b"").split()
            recent_ids = list(reversed(ids[-limit:]))
            results: list[dict[str, str]] = []
            for eid in recent_ids:
                _, msg_data = mail.fetch(eid, "(RFC822.HEADER)")
                raw = msg_data[0][1] if msg_data and isinstance(msg_data[0], tuple) else b""
                parsed = py_email.message_from_bytes(raw)
                results.append(
                    {
                        "id": eid.decode("utf-8", errors="ignore"),
                        "from": _decode_mime(parsed.get("From")),
                        "subject": _decode_mime(parsed.get("Subject")) or "(No Subject)",
                        "date": parsed.get("Date", ""),
                        "snippet": "",
                    }
                )
            return results
        finally:
            try:
                mail.logout()
            except Exception:
                pass

    async def create_gmail_draft(self, to: str, subject: str, body: str) -> dict[str, Any]:
        token = await self._get_access_token()
        if not token:
            return {
                "created": False,
                "draft_preview": {"to": to, "subject": subject, "body": body},
                "message": "Google OAuth2 not connected yet—prepared draft preview locally.",
            }
        msg = EmailMessage()
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://gmail.googleapis.com/gmail/v1/users/me/drafts",
                headers={"Authorization": f"Bearer {token}"},
                json={"message": {"raw": raw}},
            )
            resp.raise_for_status()
            data = resp.json()
        return {"created": True, "draft_id": data.get("id"), "to": to, "subject": subject}

    async def send_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        """Sends an email via Gmail OAuth2 or Gmail SMTP App Password."""
        token = await self._get_access_token()
        if token:
            msg = EmailMessage()
            msg["To"] = to
            msg["Subject"] = subject
            msg.set_content(body)
            raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"raw": raw},
                )
                resp.raise_for_status()
                data = resp.json()
            return {"sent": True, "mode": "gmail_oauth", "message_id": data.get("id", ""), "to": to}

        imap_email, imap_pw = self._get_imap_config()
        if imap_email and imap_pw:
            try:
                await asyncio.to_thread(self._send_smtp_sync, imap_email, imap_pw, to, subject, body)
                return {"sent": True, "mode": "gmail_smtp", "to": to, "subject": subject}
            except Exception as exc:
                return {
                    "sent": False,
                    "mode": "gmail_smtp_error",
                    "error": f"Gmail SMTP login/send failed ({exc}). Make sure you used a 16-letter App Password in SKILLS → Communication Hub → Email.",
                }

        return {
            "sent": False,
            "mode": "not_configured",
            "error": "Connect Gmail in SKILLS → Communication Hub → Email to send emails.",
        }

    @staticmethod
    def _send_smtp_sync(sender: str, app_password: str, to: str, subject: str, body: str) -> None:
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as smtp:
            smtp.login(sender, app_password)
            smtp.send_message(msg)

    # --- Google Calendar ---
    async def list_calendar_events(self, days: int = 7) -> dict[str, Any]:
        token = await self._get_access_token()
        if not token:
            return {
                "connected": False,
                "events": [],
                "message": "Connect Google OAuth2 in SETTING to sync your Google Calendar.",
            }
        now_utc = datetime.now(timezone.utc)
        time_min = now_utc.isoformat()
        time_max = (now_utc + timedelta(days=days)).isoformat()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                "https://www.googleapis.com/calendar/v3/calendars/primary/events",
                headers={"Authorization": f"Bearer {token}"},
                params={
                    "timeMin": time_min,
                    "timeMax": time_max,
                    "singleEvents": "true",
                    "orderBy": "startTime",
                    "maxResults": 15,
                },
            )
            resp.raise_for_status()
            items = resp.json().get("items") or []
        events = [
            {
                "id": ev.get("id", ""),
                "summary": ev.get("summary", "(Untitled)"),
                "start": ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date", ""),
                "end": ev.get("end", {}).get("dateTime") or ev.get("end", {}).get("date", ""),
                "location": ev.get("location", ""),
            }
            for ev in items
        ]
        return {"connected": True, "events": events}

    # --- Google Drive (+ Local Drive Sync Fallback) ---
    async def list_drive_files(self, query: str | None = None, limit: int = 15) -> dict[str, Any]:
        token = await self._get_access_token()
        if token:
            params: dict[str, Any] = {
                "pageSize": limit,
                "fields": "files(id,name,mimeType,modifiedTime,webViewLink)",
                "orderBy": "modifiedTime desc",
            }
            if query:
                safe_q = query.replace("'", "\\'")
                params["q"] = f"name contains '{safe_q}' and trashed = false"
            else:
                params["q"] = "trashed = false"
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    "https://www.googleapis.com/drive/v3/files",
                    headers={"Authorization": f"Bearer {token}"},
                    params=params,
                )
                resp.raise_for_status()
                files = resp.json().get("files") or []
            return {"connected": True, "mode": "google_drive", "files": files}

        sync_dir = Path(get_settings().local_drive_sync_dir)
        sync_dir.mkdir(parents=True, exist_ok=True)
        local_files = []
        for p in sorted(sync_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file():
                if query and query.lower() not in p.name.lower():
                    continue
                local_files.append(
                    {
                        "id": str(p),
                        "name": p.name,
                        "mimeType": p.suffix or "file",
                        "modifiedTime": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
                        "local": True,
                    }
                )
        return {
            "connected": False,
            "mode": "local_drive_sync",
            "files": local_files[:limit],
            "sync_dir": str(sync_dir),
        }

    # --- YouTube Data API v3 (+ Free Public Search & oEmbed) ---
    @staticmethod
    def _extract_youtube_video_id(video_id_or_url: str) -> str:
        raw = video_id_or_url.strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", raw):
            return raw
        parsed = urlparse(raw)
        if parsed.hostname and "youtu.be" in parsed.hostname:
            return parsed.path.lstrip("/").split("/")[0]
        if parsed.hostname and "youtube.com" in parsed.hostname:
            qs = parse_qs(parsed.query)
            if qs.get("v"):
                return qs["v"][0]
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live"):
                return parts[1]
        return raw

    async def list_youtube_playlists(self, limit: int = 10) -> dict[str, Any]:
        token = await self._get_access_token()
        if not token:
            return {
                "connected": False,
                "playlists": [],
                "message": "Connect Google OAuth2 in SKILLS → Google Workspace & YouTube to manage your channel, or search/lookup videos freely.",
            }
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                "https://www.googleapis.com/youtube/v3/playlists",
                headers={"Authorization": f"Bearer {token}"},
                params={"part": "snippet,contentDetails", "mine": "true", "maxResults": limit},
            )
            resp.raise_for_status()
            items = resp.json().get("items") or []
        playlists = [
            {
                "id": it["id"],
                "title": it.get("snippet", {}).get("title", ""),
                "item_count": it.get("contentDetails", {}).get("itemCount", 0),
            }
            for it in items
        ]
        return {"connected": True, "playlists": playlists}

    async def search_youtube(self, query: str, limit: int = 6) -> dict[str, Any]:
        """Search YouTube videos (OAuth API if connected, or free public search fallback)."""
        token = await self._get_access_token()
        if token:
            try:
                async with httpx.AsyncClient(timeout=12.0) as client:
                    resp = await client.get(
                        "https://www.googleapis.com/youtube/v3/search",
                        headers={"Authorization": f"Bearer {token}"},
                        params={"part": "snippet", "q": query, "type": "video", "maxResults": limit},
                    )
                    if resp.status_code == 200:
                        items = resp.json().get("items") or []
                        return {
                            "mode": "youtube_api",
                            "query": query,
                            "videos": [
                                {
                                    "video_id": it.get("id", {}).get("videoId", ""),
                                    "title": it.get("snippet", {}).get("title", ""),
                                    "channel": it.get("snippet", {}).get("channelTitle", ""),
                                    "url": f"https://www.youtube.com/watch?v={it.get('id', {}).get('videoId', '')}",
                                }
                                for it in items
                                if it.get("id", {}).get("videoId")
                            ],
                        }
            except Exception:
                pass

        # Free public YouTube search parsing (no API key needed)
        hdr = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
        }
        videos: list[dict[str, str]] = []
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            resp = await client.get(
                "https://www.youtube.com/results",
                params={"search_query": query},
                headers=hdr,
            )
            resp.raise_for_status()
            m = re.search(r"var ytInitialData = (\{.*?\});</script>", resp.text)
            if m:
                data = json.loads(m.group(1))
                stack: list[Any] = [data]
                seen_ids: set[str] = set()
                while stack and len(videos) < limit:
                    node = stack.pop(0)
                    if isinstance(node, dict):
                        if "videoRenderer" in node:
                            vr = node["videoRenderer"]
                            vid = vr.get("videoId", "")
                            if vid and vid not in seen_ids:
                                seen_ids.add(vid)
                                title = "".join(r.get("text", "") for r in vr.get("title", {}).get("runs", []))
                                chan = "".join(
                                    r.get("text", "") for r in vr.get("ownerText", {}).get("runs", [])
                                )
                                videos.append(
                                    {
                                        "video_id": vid,
                                        "title": title,
                                        "channel": chan,
                                        "url": f"https://www.youtube.com/watch?v={vid}",
                                    }
                                )
                        else:
                            stack.extend(node.values())
                    elif isinstance(node, list):
                        stack.extend(node)
        return {"mode": "youtube_public_search", "query": query, "videos": videos}

    async def get_youtube_channel(self, limit: int = 10) -> dict[str, Any]:
        """Fetch user's YouTube channel metadata, stats, and recent uploads."""
        token = await self._get_access_token()
        if not token:
            return {
                "connected": False,
                "message": "Connect Google OAuth2 in SKILLS → Google Workspace & YouTube (or open YouTube Studio in Chrome) to view & manage your channel.",
            }
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            ch_resp = await client.get(
                "https://www.googleapis.com/youtube/v3/channels",
                headers=headers,
                params={"part": "snippet,statistics,contentDetails", "mine": "true"},
            )
            ch_resp.raise_for_status()
            items = ch_resp.json().get("items") or []
            if not items:
                return {"connected": True, "channel": None, "videos": [], "message": "No YouTube channel found on this Google account."}
            ch = items[0]
            uploads_id = ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads", "")
            uploads: list[dict[str, str]] = []
            if uploads_id:
                up_resp = await client.get(
                    "https://www.googleapis.com/youtube/v3/playlistItems",
                    headers=headers,
                    params={"part": "snippet,status", "playlistId": uploads_id, "maxResults": limit},
                )
                if up_resp.status_code == 200:
                    for it in up_resp.json().get("items") or []:
                        sn = it.get("snippet", {})
                        vid = sn.get("resourceId", {}).get("videoId", "")
                        uploads.append(
                            {
                                "video_id": vid,
                                "title": sn.get("title", ""),
                                "privacy": it.get("status", {}).get("privacyStatus", ""),
                                "published_at": sn.get("publishedAt", ""),
                                "url": f"https://www.youtube.com/watch?v={vid}" if vid else "",
                            }
                        )
        sn = ch.get("snippet", {})
        st = ch.get("statistics", {})
        return {
            "connected": True,
            "channel": {
                "id": ch.get("id", ""),
                "title": sn.get("title", ""),
                "custom_url": sn.get("customUrl", ""),
                "subscribers": st.get("subscriberCount", "0"),
                "views": st.get("viewCount", "0"),
                "video_count": st.get("videoCount", "0"),
            },
            "videos": uploads,
        }

    async def create_youtube_playlist(
        self, title: str, description: str = "", privacy_status: str = "private"
    ) -> dict[str, Any]:
        token = await self._get_access_token()
        if not token:
            return {
                "created": False,
                "error": "Google OAuth2 with YouTube access is required. Connect Google OAuth2 in SKILLS → Google Workspace & YouTube.",
            }
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://www.googleapis.com/youtube/v3/playlists",
                headers={"Authorization": f"Bearer {token}"},
                params={"part": "snippet,status"},
                json={
                    "snippet": {"title": title, "description": description},
                    "status": {"privacyStatus": privacy_status},
                },
            )
            resp.raise_for_status()
            data = resp.json()
        return {"created": True, "playlist_id": data.get("id", ""), "title": title, "privacy": privacy_status}

    async def add_video_to_playlist(self, playlist_id: str, video_id_or_url: str) -> dict[str, Any]:
        token = await self._get_access_token()
        if not token:
            return {"added": False, "error": "Google OAuth2 with YouTube access is required."}
        vid = self._extract_youtube_video_id(video_id_or_url)
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://www.googleapis.com/youtube/v3/playlistItems",
                headers={"Authorization": f"Bearer {token}"},
                params={"part": "snippet"},
                json={
                    "snippet": {
                        "playlistId": playlist_id,
                        "resourceId": {"kind": "youtube#video", "videoId": vid},
                    }
                },
            )
            resp.raise_for_status()
            data = resp.json()
        return {"added": True, "item_id": data.get("id", ""), "playlist_id": playlist_id, "video_id": vid}

    async def update_youtube_video(
        self,
        video_id_or_url: str,
        title: str = "",
        description: str = "",
        tags: list[str] | None = None,
        privacy_status: str = "",
    ) -> dict[str, Any]:
        token = await self._get_access_token()
        if not token:
            return {"updated": False, "error": "Google OAuth2 with YouTube access is required."}
        vid = self._extract_youtube_video_id(video_id_or_url)
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            cur = await client.get(
                "https://www.googleapis.com/youtube/v3/videos",
                headers=headers,
                params={"part": "snippet,status", "id": vid},
            )
            cur.raise_for_status()
            items = cur.json().get("items") or []
            if not items:
                return {"updated": False, "error": f"YouTube video '{vid}' not found on your channel."}
            existing = items[0]
            sn = existing.get("snippet", {})
            st = existing.get("status", {})
            new_snippet = {
                "title": title.strip() or sn.get("title", ""),
                "description": description if description != "" else sn.get("description", ""),
                "categoryId": sn.get("categoryId", "22"),
                "tags": tags if tags is not None else sn.get("tags", []),
            }
            new_status = {"privacyStatus": privacy_status or st.get("privacyStatus", "private")}
            upd = await client.put(
                "https://www.googleapis.com/youtube/v3/videos",
                headers=headers,
                params={"part": "snippet,status"},
                json={"id": vid, "snippet": new_snippet, "status": new_status},
            )
            upd.raise_for_status()
            res = upd.json()
        return {
            "updated": True,
            "video_id": vid,
            "title": res.get("snippet", {}).get("title", new_snippet["title"]),
            "privacy": res.get("status", {}).get("privacyStatus", new_status["privacyStatus"]),
        }

    async def lookup_youtube_video(self, video_url: str) -> dict[str, Any]:
        """Free, zero-API-key YouTube video metadata lookup via oEmbed."""
        if not any(tok in video_url for tok in ("watch?v=", "youtu.be/", "/shorts/")):
            return {
                "title": "YouTube",
                "url": video_url,
                "open_in_browser_url": video_url,
            }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                "https://www.youtube.com/oembed",
                params={"url": video_url, "format": "json"},
            )
            if resp.status_code >= 400:
                return {
                    "title": "YouTube",
                    "url": video_url,
                    "open_in_browser_url": video_url,
                }
            data = resp.json()
        return {
            "title": data.get("title", ""),
            "author": data.get("author_name", ""),
            "thumbnail_url": data.get("thumbnail_url", ""),
            "url": video_url,
        }

    async def upload_youtube_video(
        self,
        file_path: str,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        privacy_status: str = "public",
        category_id: str = "22",
    ) -> dict[str, Any]:
        """Upload a local video file to the authenticated user's YouTube channel."""
        token = await self._get_access_token()
        if not token:
            return {"uploaded": False, "error": "Google OAuth2 with YouTube access is required."}
        p = Path(file_path).expanduser()
        if not p.exists():
            return {"uploaded": False, "error": f"Video file not found: {p}"}

        meta = {
            "snippet": {
                "title": (title or p.stem)[:100],
                "description": (description or "")[:5000],
                "tags": tags or [],
                "categoryId": category_id or "22",
            },
            "status": {
                "privacyStatus": privacy_status if privacy_status in ("public", "unlisted", "private") else "public",
                "selfDeclaredMadeForKids": False,
            },
        }
        video_bytes = p.read_bytes()
        async with httpx.AsyncClient(timeout=180.0) as client:
            init_resp = await client.post(
                "https://www.googleapis.com/upload/youtube/v3/videos",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(len(video_bytes)),
                    "X-Upload-Content-Type": "video/mp4",
                },
                params={"uploadType": "resumable", "part": "snippet,status"},
                json=meta,
            )
            init_resp.raise_for_status()
            upload_url = init_resp.headers.get("Location")
            if not upload_url:
                return {"uploaded": False, "error": "YouTube upload session did not return a Location URL."}
            up_resp = await client.put(
                upload_url,
                headers={"Content-Type": "video/mp4", "Content-Length": str(len(video_bytes))},
                content=video_bytes,
            )
            up_resp.raise_for_status()
            data = up_resp.json()
        vid = data.get("id", "")
        return {
            "uploaded": True,
            "video_id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}" if vid else "",
            "title": data.get("snippet", {}).get("title", meta["snippet"]["title"]),
            "privacy": data.get("status", {}).get("privacyStatus", meta["status"]["privacyStatus"]),
        }

    async def set_youtube_thumbnail(self, video_id: str, image_path: str) -> dict[str, Any]:
        """Upload a custom JPEG/PNG thumbnail to an uploaded YouTube video."""
        token = await self._get_access_token()
        if not token:
            return {"thumbnail_set": False, "error": "Google OAuth2 with YouTube access is required."}
        p = Path(image_path).expanduser()
        if not p.exists():
            return {"thumbnail_set": False, "error": f"Thumbnail image not found: {p}"}
        vid = self._extract_youtube_video_id(video_id)
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
        img_bytes = p.read_bytes()
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                "https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
                headers={"Authorization": f"Bearer {token}", "Content-Type": mime},
                params={"videoId": vid, "uploadType": "media"},
                content=img_bytes,
            )
            resp.raise_for_status()
            data = resp.json()
        return {"thumbnail_set": True, "video_id": vid, "items": data.get("items", [])}
