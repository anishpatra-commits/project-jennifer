from typing import Any


CONNECTOR_CATALOG: list[dict[str, Any]] = [
    {
        "id": "google_workspace",
        "name": "Google Workspace (Gmail, Calendar, Drive, Docs, Tasks)",
        "phase": 2,
        "status": "active",
        "auth_type": "OAuth2 (Free Google Cloud Project) or App Password IMAP",
        "capabilities": ["read_emails", "draft_email", "sync_calendar", "organize_drive"],
    },
    {
        "id": "youtube",
        "name": "YouTube Channel Manager",
        "phase": 3,
        "status": "active",
        "auth_type": "YouTube Data API v3 (Free OAuth2) / Public Search & oEmbed",
        "capabilities": ["search_youtube", "channel_stats", "manage_playlists", "update_videos"],
    },
    {
        "id": "google_browser",
        "name": "Google Chrome & Autonomous Search",
        "phase": 3,
        "status": "active",
        "auth_type": "Google Chrome CDP + Free Web Search",
        "capabilities": ["web_search", "fetch_webpage", "open_in_chrome"],
    },
    {
        "id": "file_submissions",
        "name": "File Submission Manager",
        "phase": 2,
        "status": "active",
        "auth_type": "Local Watch Inbox + Format/Deadline Verifier + Confirm-Before-Act",
        "capabilities": ["verify_format", "check_deadline", "submit_file"],
    },
    {
        "id": "whatsapp",
        "name": "WhatsApp Bridge",
        "phase": 3,
        "status": "active",
        "auth_type": "Local Baileys QR Bridge (Zero API Fee)",
        "capabilities": ["track_project_threads", "send_whatsapp_message"],
    },
    {
        "id": "sms_bridge",
        "name": "Android SMS Gateway",
        "phase": 3,
        "status": "active",
        "auth_type": "Termux HTTP / KDE Connect Bridge (Zero API Fee)",
        "capabilities": ["read_sms", "send_sms"],
    },
    {
        "id": "voice_telephony",
        "name": "Voice & Call Handling",
        "phase": 4,
        "status": "scaffolded",
        "auth_type": "WebRTC + Bluetooth HFP / ADB Bridge (Zero API Fee)",
        "capabilities": ["answer_phone_call", "screen_call", "voice_command"],
    },
]


def get_connectors_status() -> list[dict[str, Any]]:
    return CONNECTOR_CATALOG


def execute_connector_stub(tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Executes Phase 2-4 external actions in safe sandbox mode once approved in Phase 1."""
    return {
        "sandbox_mode": True,
        "tool": tool_name,
        "executed_payload": payload,
        "note": f"Action '{tool_name}' approved and logged in Phase 1 sandbox. Connect the corresponding Phase 2/3 adapter to dispatch externally.",
    }
