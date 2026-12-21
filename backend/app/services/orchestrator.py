from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
from typing import Any

from app.connectors.browser_connector import BrowserConnector
from app.connectors.browser_use_service import BrowserUseService
from app.connectors.google_connector import GoogleConnector
from app.connectors.messaging_connector import MessagingConnector
from app.connectors.registry import execute_connector_stub
from app.core.database import get_conn, utc_now_iso
from app.providers.llm_provider import (
    GeminiProvider,
    ToolCall,
    mark_gemini_rate_limited,
    resolve_failover_provider,
    resolve_llm_provider,
)
from app.rag.intent import classify_intent, should_run_rag
from app.services.autonomy_service import AutonomyService
from app.services.content_pipeline import patch_flow_video, prepare_thumbnail
from app.services.diagram_service import DiagramService
from app.services.emotion_service import EmotionService
from app.services.flow_automation import start_flow_shorts_automation
from app.services.memory_service import MemoryService
from app.services.planner_service import PlannerService
from app.services.skills_hub_service import SkillsHubService
from app.services.storage_service import (
    list_local_files,
    manage_local_file,
    organize_local_folder,
    read_local_document,
)
from app.services.submission_service import SubmissionService
from app.services.ws_manager import ws_manager


TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "add_memory",
        "description": "Save a persistent personal memory, preference, contact note, or context.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "content": {"type": "STRING", "description": "Fact or preference to remember"},
                "category": {"type": "STRING", "description": "Category like personal, academic, project, contact"},
                "importance": {"type": "INTEGER", "description": "1 to 5"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "search_memory",
        "description": "Search Ultron's persistent personal memory store.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"query": {"type": "STRING", "description": "Search query"}},
            "required": ["query"],
        },
    },
    {
        "name": "create_task",
        "description": "Create a new task and optionally add it to today's daily checklist.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING"},
                "category": {"type": "STRING"},
                "priority": {"type": "INTEGER", "description": "1 (low) to 5 (urgent)"},
                "estimated_minutes": {"type": "INTEGER"},
                "due_date": {"type": "STRING", "description": "YYYY-MM-DD"},
                "is_daily_checklist": {"type": "BOOLEAN"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "list_local_files",
        "description": "List files and folders on the user's Windows Desktop, Downloads, Documents, Pictures, Videos, or attached folders.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "folder": {"type": "STRING", "description": "Desktop, Downloads, Documents, Pictures, Videos, attachments, or full folder path"},
                "query": {"type": "STRING", "description": "Optional filename filter like 'car' or 'bike'"},
                "limit": {"type": "INTEGER"},
            },
        },
    },
    {
        "name": "read_local_document",
        "description": "Read text from a local document (.pdf, .docx, .txt, .md, .csv, .json, .py) on Desktop, Downloads, or attachments.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"file_path": {"type": "STRING"}},
            "required": ["file_path"],
        },
    },
    {
        "name": "manage_local_file",
        "description": "Manage files/folders on Desktop, Downloads, Documents, Pictures, or any path: create_folder, move, rename, copy, or delete (delete asks 1-click confirmation if Trusted Auto-Mode is OFF).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "create_folder, move, rename, copy, or delete"},
                "source_path": {"type": "STRING", "description": "File/folder name on Desktop or full path"},
                "destination_path": {"type": "STRING", "description": "Target path or new name (for move, rename, copy)"},
            },
            "required": ["action", "source_path"],
        },
    },
    {
        "name": "organize_local_folder",
        "description": "Organize loose files in Desktop or Downloads into clean category subfolders (Images, Videos, Documents, Archives, Code, Other).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "folder": {"type": "STRING", "description": "Desktop, Downloads, Documents, or full folder path"},
            },
        },
    },
    {
        "name": "automate_flow_to_youtube_shorts",
        "description": "End-to-end Shorts automation: take an attached or Desktop image (e.g. car, bike), open Google Flow tool, attach image + 9:16 ASMR prompt, watch Downloads for the generated video, remove Flow watermark, and upload to YouTube Shorts (private/public).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "subject_name": {"type": "STRING", "description": "Subject/name like 'BMW Car' or 'Sports Bike'"},
                "title": {"type": "STRING", "description": "YouTube Short title"},
                "image_path": {"type": "STRING", "description": "Path or filename of attached/Desktop image"},
                "prompt": {"type": "STRING", "description": "Optional custom ASMR 9:16 video prompt"},
                "privacy_status": {"type": "STRING", "description": "private (default when requested), unlisted, or public"},
                "corner": {"type": "STRING", "description": "bottom-right, bottom-left, top-right, or top-left"},
            },
            "required": ["subject_name"],
        },
    },
    {
        "name": "complete_task",
        "description": "Mark an existing task ID as completed.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"task_id": {"type": "INTEGER"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "add_exam",
        "description": "Add an upcoming exam to track.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "course": {"type": "STRING"},
                "title": {"type": "STRING"},
                "exam_date": {"type": "STRING", "description": "YYYY-MM-DD or YYYY-MM-DDTHH:MM"},
                "days_from_now": {"type": "INTEGER"},
                "syllabus_notes": {"type": "STRING"},
            },
            "required": ["course", "title"],
        },
    },
    {
        "name": "add_project",
        "description": "Create a new project milestone tracker.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING"},
                "description": {"type": "STRING"},
                "deadline": {"type": "STRING", "description": "YYYY-MM-DD"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "generate_daily_checklist",
        "description": "Auto-generate today's prioritized daily checklist from tasks, exams, and projects.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "generate_schedule",
        "description": "Build an adaptive time-blocked schedule for today based on energy level.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "energy_level": {"type": "STRING", "description": "high, medium, or low"},
            },
        },
    },
    {
        "name": "create_reminder",
        "description": "Schedule an in-app reminder alert.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING"},
                "message": {"type": "STRING"},
                "remind_at": {"type": "STRING", "description": "Local ISO datetime YYYY-MM-DDTHH:MM"},
                "minutes_from_now": {"type": "INTEGER"},
                "priority": {"type": "STRING", "description": "low, normal, high, urgent"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "send_whatsapp_message",
        "description": "High-impact action: send a WhatsApp message to a person or group.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "recipient": {"type": "STRING"},
                "message": {"type": "STRING"},
            },
            "required": ["recipient", "message"],
        },
    },
    {
        "name": "send_sms",
        "description": "High-impact action: send an SMS message via Android bridge.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "recipient": {"type": "STRING"},
                "message": {"type": "STRING"},
            },
            "required": ["recipient", "message"],
        },
    },
    {
        "name": "send_email",
        "description": "High-impact action: send a real email via Gmail OAuth2 or SMTP.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "recipient": {"type": "STRING"},
                "subject": {"type": "STRING"},
                "body": {"type": "STRING"},
            },
            "required": ["recipient", "subject", "body"],
        },
    },
    {
        "name": "submit_file",
        "description": "High-impact action: verify and submit an assignment or deliverable file.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "file_name": {"type": "STRING"},
                "portal_name": {"type": "STRING"},
            },
            "required": ["file_name", "portal_name"],
        },
    },
    {
        "name": "generate_diagram",
        "description": "Create an editorial SVG flowchart or timeline diagram for study notes, schedules, or projects.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING"},
                "diagram_type": {"type": "STRING", "description": "flowchart or timeline"},
                "source_text": {"type": "STRING", "description": "Steps separated by -> or commas"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "read_emails",
        "description": "Read recent Gmail messages via Google OAuth2 or IMAP.",
        "parameters": {"type": "OBJECT", "properties": {"limit": {"type": "INTEGER"}}},
    },
    {
        "name": "read_whatsapp_messages",
        "description": "Read recent incoming and outgoing WhatsApp messages (optionally filtered by sender/contact name).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Optional contact name or keyword filter"},
                "limit": {"type": "INTEGER"},
            },
        },
    },
    {
        "name": "draft_email",
        "description": "Create a Gmail draft (does not send immediately).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "to": {"type": "STRING"},
                "subject": {"type": "STRING"},
                "body": {"type": "STRING"},
            },
            "required": ["to", "subject", "body"],
        },
    },
    {
        "name": "sync_calendar",
        "description": "Fetch upcoming Google Calendar events.",
        "parameters": {"type": "OBJECT", "properties": {"days": {"type": "INTEGER"}}},
    },
    {
        "name": "list_drive_files",
        "description": "List recent Google Drive files or local synced Drive files.",
        "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}},
    },
    {
        "name": "lookup_youtube",
        "description": "Search YouTube videos by topic, list user playlists, or look up metadata for a YouTube video URL.",
        "parameters": {"type": "OBJECT", "properties": {"query_or_url": {"type": "STRING"}}},
    },
    {
        "name": "get_youtube_channel",
        "description": "Fetch the user's YouTube channel stats (subscribers, views, video count) and recent uploaded videos.",
        "parameters": {"type": "OBJECT", "properties": {"limit": {"type": "INTEGER"}}},
    },
    {
        "name": "create_youtube_playlist",
        "description": "High-impact action: create a new YouTube playlist on the user's channel.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING"},
                "description": {"type": "STRING"},
                "privacy_status": {"type": "STRING", "description": "private, unlisted, or public"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "add_video_to_playlist",
        "description": "High-impact action: add a YouTube video ID or URL to one of the user's YouTube playlists.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "playlist_id": {"type": "STRING"},
                "video_id_or_url": {"type": "STRING"},
            },
            "required": ["playlist_id", "video_id_or_url"],
        },
    },
    {
        "name": "update_youtube_video",
        "description": "High-impact action: update title, description, tags, or privacy status of a video on the user's YouTube channel.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "video_id_or_url": {"type": "STRING"},
                "title": {"type": "STRING"},
                "description": {"type": "STRING"},
                "privacy_status": {"type": "STRING", "description": "private, unlisted, or public"},
            },
            "required": ["video_id_or_url"],
        },
    },
    {
        "name": "edit_flow_video",
        "description": "Remove corner watermark/thumbnail patch from the latest downloaded Google Flow AI video (or video_path) and prepare a 1280x720 YouTube thumbnail.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "video_path": {"type": "STRING", "description": "Optional path; defaults to newest video in Downloads"},
                "corner": {"type": "STRING", "description": "bottom-right, bottom-left, top-right, or top-left"},
                "title_text": {"type": "STRING", "description": "Optional thumbnail title overlay"},
                "thumbnail_path": {"type": "STRING", "description": "Optional custom thumbnail image path (e.g. from ChatGPT)"},
            },
        },
    },
    {
        "name": "publish_flow_video_to_youtube",
        "description": "High-impact action: patch watermark if needed, upload the video publicly to YouTube, and upload its custom 1280x720 thumbnail.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING"},
                "description": {"type": "STRING"},
                "video_path": {"type": "STRING", "description": "Optional path; defaults to newest edited/downloaded video"},
                "thumbnail_path": {"type": "STRING", "description": "Optional custom thumbnail image path"},
                "corner": {"type": "STRING", "description": "Watermark patch corner if patching raw download"},
                "privacy_status": {"type": "STRING", "description": "public (default), unlisted, or private"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "web_search",
        "description": "Autonomously search the live web/Google/Wikipedia for current facts, tutorials, or links.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING"},
                "limit": {"type": "INTEGER"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "fetch_webpage",
        "description": "Read the main text content of a specific http/https URL found during web search.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"url": {"type": "STRING"}},
            "required": ["url"],
        },
    },
    {
        "name": "open_in_chrome",
        "description": "Open a Chrome tab beside Jennifer with a URL, Google Search, or YouTube URL (reuses an existing tab for that site unless new_tab=true) and read its loaded content.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "url_or_query": {"type": "STRING"},
                "new_tab": {"type": "BOOLEAN", "description": "Set true only if user explicitly asked for a separate new tab"},
            },
            "required": ["url_or_query"],
        },
    },
    {
        "name": "chrome_list_tabs",
        "description": "List all currently open Google Chrome tabs (index, tab_id, title, url).",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "chrome_switch_tab",
        "description": "Switch focus in Google Chrome to an open tab matching a tab_id, index number, title, or URL.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"tab_id_or_match": {"type": "STRING"}},
            "required": ["tab_id_or_match"],
        },
    },
    {
        "name": "chrome_tab_action",
        "description": "Control an open Chrome tab: read clickable links/text, type & search in the page search box, click a link/button/video, scroll, pause/stop/play/mute/close media, or control YouTube (fullscreen, exit_fullscreen, like, dislike, subscribe, unsubscribe, next, previous, skip_ad, theater, captions, volume_up, volume_down, refresh, back, forward).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "read, search, click, scroll, pause, stop, play, resume, mute, unmute, fullscreen, exit_fullscreen, like, dislike, subscribe, unsubscribe, next, previous, skip_ad, theater, captions, volume_up, volume_down, refresh, back, forward, or close",
                },
                "query_or_target": {"type": "STRING", "description": "Search text, click target ('first video', link text), or scroll direction ('down'/'up')"},
                "tab_id": {"type": "STRING", "description": "Optional specific Chrome tab ID"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "verify_submission",
        "description": "Verify a tracked file submission's format, size, naming pattern, and deadline.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"submission_id": {"type": "INTEGER"}},
            "required": ["submission_id"],
        },
    },
    {
        "name": "search_skills_hub",
        "description": "Search Jennifer's integrated GitHub agent skills (177 Scientific skills, 818 Cybersecurity skills, 54 Diagram Design specs, Harness Engineering guides, OpenViking & AgentMemory docs).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING"},
                "pack": {"type": "STRING", "description": "Optional: scientific, cybersecurity, diagram, harness, agentmemory, or openviking"},
                "limit": {"type": "INTEGER"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "load_skill",
        "description": "Load full L2 instructions for a specific skill ID or viking:// URI returned by search_skills_hub.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"skill_id": {"type": "STRING"}},
            "required": ["skill_id"],
        },
    },
    {
        "name": "run_browser_agent",
        "description": "Execute a complex multi-step autonomous browser workflow using the browser-use AI agent inside Chrome.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "task": {"type": "STRING", "description": "Clear web task to perform in the browser"},
                "max_steps": {"type": "INTEGER"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "rag_search_and_answer",
        "description": "Agentic Hybrid RAG + External Web Search: query local Desktop/Documents/PDF/DOCX/code storage with Qdrant dense+BM25 RRF & cross-encoder reranking, falling back to live web search with exact file & URL citations.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Knowledge or research question about user files or live external facts"},
                "project_tag": {"type": "STRING", "description": "Optional folder/project metadata filter"},
                "force_web": {"type": "BOOLEAN", "description": "Force live web search alongside local files"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "clear_chat_history",
        "description": "Delete/clear all saved chat messages from Jennifer's conversation history.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
]


def clean_reply_text(text: str) -> str:
    """Removes internal thinking blocks, roleplay stage directions, and stray markdown asterisks."""
    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL)
    # Remove multi-word italicized stage directions / internal narration like *Whispers back:* or *Adjusts posture*
    def _handle_asterisk(match: re.Match) -> str:
        inner = match.group(1).strip()
        if ":" in inner or len(inner.split()) >= 3:
            return ""
        return inner

    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"\*([^*\n]+)\*", _handle_asterisk, cleaned)
    cleaned = cleaned.replace("*", "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


class OrchestratorService:
    """Central reasoning, verification harness, and tool-dispatch engine for Jennifer."""

    def __init__(
        self,
        memory: MemoryService,
        planner: PlannerService,
        autonomy: AutonomyService,
        emotion: EmotionService,
        diagram: DiagramService | None = None,
        google: GoogleConnector | None = None,
        submissions: SubmissionService | None = None,
        messaging: MessagingConnector | None = None,
        browser: BrowserConnector | None = None,
        skills_hub: SkillsHubService | None = None,
        browser_use: BrowserUseService | None = None,
        rag_engine: Any = None,
    ):
        self.memory = memory
        self.planner = planner
        self.autonomy = autonomy
        self.emotion = emotion
        self.diagram = diagram or DiagramService()
        self.google = google or GoogleConnector()
        self.submissions = submissions or SubmissionService()
        self.messaging = messaging or MessagingConnector(self.google)
        self.browser = browser or BrowserConnector()
        self.skills_hub = skills_hub or SkillsHubService()
        self.browser_use = browser_use or BrowserUseService()
        self.rag_engine = rag_engine

    def list_chat_history(self, limit: int = 30) -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM chat_messages ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in reversed(rows):
            out.append(
                {
                    "id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "tool_calls": json.loads(r["tool_calls_json"]),
                    "created_at": r["created_at"],
                }
            )
        return out

    def clear_chat_history(self) -> int:
        with get_conn() as conn:
            cur = conn.execute("DELETE FROM chat_messages")
            return int(cur.rowcount or 0)

    def _save_message(self, role: str, content: str, tool_calls: list[dict[str, Any]] | None = None) -> None:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO chat_messages (role, content, tool_calls_json, created_at) VALUES (?, ?, ?, ?)",
                (role, content, json.dumps(tool_calls or []), utc_now_iso()),
            )

    async def handle_command(
        self,
        message: str,
        source: str = "text",
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        char_state = self.emotion.analyze_and_update(message)
        self._save_message("user", message)

        effective_message = message
        if attachments:
            att_lines = [
                f"- {a.get('name', 'file')} ({a.get('kind', 'file')}): path={a.get('path', '')}"
                + (f" preview={a.get('preview', '')[:160]}" if a.get("preview") else "")
                for a in attachments[:12]
            ]
            effective_message = f"{message}\n\n[ATTACHED USER FILES]:\n" + "\n".join(att_lines)

        # Ultra-fast deterministic routing before any LLM/embedding/Ollama network calls
        fast_result = await self._try_fast_media_command(message, attachments=attachments)
        if fast_result is not None:
            reply_text, executed_tools = fast_result
            self._save_message("assistant", reply_text, executed_tools)
            await ws_manager.broadcast(
                "state_updated",
                {
                    "source": source,
                    "tools": executed_tools,
                    "character": char_state,
                    "auto_memories": 0,
                },
            )
            return {
                "reply": reply_text,
                "provider": "fast-media",
                "tool_results": executed_tools,
                "character": char_state,
                "auto_memories_saved": 0,
            }

        # Automatic Hybrid RAG + Corrective Web Search ONLY for knowledge, file, and current-fact questions
        if self.rag_engine is not None and not attachments and should_run_rag(message):
            try:
                rag_res = await self.rag_engine.query(message)
                if rag_res.get("route_mode") == "rag" and (
                    rag_res.get("local_citations") or rag_res.get("web_citations")
                ):
                    rag_reply = clean_reply_text(rag_res.get("reply") or "")
                    rag_tools = [
                        {
                            "tool": "rag_search_and_answer",
                            "status": "executed",
                            "result": rag_res,
                            "summary": (
                                f"Hybrid RAG ({rag_res.get('evidence_grade', 'rag')}): "
                                f"{len(rag_res.get('local_citations') or [])} local, "
                                f"{len(rag_res.get('web_citations') or [])} web citations"
                            ),
                        }
                    ]
                    self._save_message("assistant", rag_reply, rag_tools)
                    await ws_manager.broadcast(
                        "state_updated",
                        {"source": source, "tools": rag_tools, "character": char_state, "auto_memories": 0},
                    )
                    return {
                        "reply": rag_reply,
                        "provider": rag_res.get("provider", "rag"),
                        "tool_results": rag_tools,
                        "local_citations": rag_res.get("local_citations") or [],
                        "web_citations": rag_res.get("web_citations") or [],
                        "character": char_state,
                        "auto_memories_saved": 0,
                    }
            except Exception:
                pass

        provider, provider_name = await resolve_llm_provider()
        if isinstance(provider, GeminiProvider):
            self.memory.embed_fn = provider.embed
        else:
            self.memory.embed_fn = None

        auto_memories = await self.memory.extract_auto_memories(message)
        tiered_memory = await self.memory.build_tiered_context(message)
        matched_skills = self.skills_hub.match_relevant_skills_for_prompt(message, limit=2)
        today = date.today().isoformat()
        checklist = self.planner.list_tasks(checklist_date=today)
        exams = self.planner.list_exams()
        projects = self.planner.list_projects()
        profile = self.memory.get_profile()
        history = self.list_chat_history(limit=6)

        loaded_top_skill = (
            self.skills_hub.load_skill(matched_skills[0]["id"], max_chars=900)
            if matched_skills
            else None
        )
        context_snapshot = {
            "today": today,
            "trusted_auto_mode": self.autonomy.is_trusted_mode(),
            "character_state": {
                "mood": char_state["mood"],
                "affection": char_state["affection"],
                "user_sentiment": char_state["user_sentiment"],
            },
            "assistant_persona": profile.get("assistant_persona", "Jennifer"),
            "memory_tiers": tiered_memory,
            "today_checklist": [
                {"id": t["id"], "title": t["title"], "status": t["status"], "priority": t["priority"]}
                for t in checklist[:8]
            ],
            "upcoming_exams": [
                {"course": e["course"], "title": e["title"], "exam_date": e["exam_date"], "prep": e["prep_progress"]}
                for e in exams[:4]
            ],
            "active_projects": [
                {"id": p["id"], "title": p["title"], "status": p["status"], "deadline": p["deadline"]}
                for p in projects[:4]
            ],
            "matched_agent_skills": [
                {
                    "uri": s["uri"],
                    "name": s["name"],
                    "l0": s["l0"],
                    **({"guidance": (loaded_top_skill or {}).get("l2_content", "")[:700]} if idx == 0 and loaded_top_skill else {}),
                }
                for idx, s in enumerate(matched_skills)
            ],
        }
        # Harness context-budget trim to stay lean on free-tier token quotas
        context_json = json.dumps(context_snapshot, indent=2)[:4200]

        persona_prompt = self.emotion.build_persona_instructions(char_state)
        system_prompt = (
            f"{persona_prompt}\n"
            "You operate autonomously from natural user prompts without requiring the user to name tools or agents. "
            "Automatically pick the best built-in capability: "
            "`run_browser_agent` for multi-step live web tasks (comparing prices, scraping, filling forms, checking dynamic sites); "
            "`rag_search_and_answer` for knowledge questions spanning the user's private storage files (PDF, DOCX, notes, code) and live external web facts with exact citations; "
            "`open_in_chrome` / `chrome_tab_action` for opening, switching, closing, or controlling tabs/YouTube playback; "
            "`generate_diagram` whenever a visual flowchart, timeline, architecture stack, or state diagram makes an answer clearer; "
            "`search_skills_hub` / `load_skill` for specialized scientific, cybersecurity, diagram, or harness-engineering tasks; "
            "`add_memory` / `search_memory`, `create_task` / `generate_schedule`, `send_whatsapp_message` / `send_email` / `read_emails`, and `automate_flow_to_youtube_shorts`. "
            "To play a song/video on YouTube, call `lookup_youtube(query)` once and pass `top_video_url` to `open_in_chrome`. "
            "To stop/pause/resume/mute/close playing media, call `chrome_tab_action(action=...)`. "
            "IMPORTANT: You HAVE active tools attached (`web_search`, `fetch_webpage`, `send_email`, `open_in_chrome`, `manage_local_file`, etc.). "
            "NEVER claim you are unable to send emails, browse Wikipedia/the web, or access files—ALWAYS call the appropriate tool(s) immediately. "
            "For high-impact external actions, call the tool so the Autonomy layer enforces Confirm-Before-Act if Trusted Mode is off.\n\n"
            f"CURRENT CONTEXT (BUDGETED):\n{context_json}"
        )

        try:
            llm_resp = await provider.generate(
                system_prompt=system_prompt,
                user_message=effective_message,
                tools=TOOL_DECLARATIONS,
                history=[{"role": h["role"], "content": h["content"]} for h in history],
            )
        except Exception as exc:
            # Automatic failover: if Gemini hits rate/quota limits (429/403), switch to Ollama first
            if isinstance(provider, GeminiProvider):
                msg_str = str(exc)
                if "429" in msg_str or "quota" in msg_str.lower() or "RESOURCE_EXHAUSTED" in msg_str:
                    mark_gemini_rate_limited(120.0, "rate_limit_429")
                else:
                    mark_gemini_rate_limited(30.0, "gemini_error")
            failover, _ = await resolve_failover_provider()
            try:
                llm_resp = await failover.generate(
                    system_prompt=system_prompt,
                    user_message=effective_message,
                    tools=TOOL_DECLARATIONS,
                    history=[{"role": h["role"], "content": h["content"]} for h in history],
                )
            except Exception:
                from app.providers.llm_provider import LocalRuleProvider
                llm_resp = await LocalRuleProvider().generate(system_prompt, effective_message, TOOL_DECLARATIONS)

        executed_tools: list[dict[str, Any]] = []
        for tc in llm_resp.tool_calls:
            res = await self._dispatch_tool(tc)
            executed_tools.append(res)

        reply_text = llm_resp.text
        browser_tools = {"open_in_chrome", "chrome_list_tabs", "chrome_switch_tab", "chrome_tab_action", "web_search", "fetch_webpage", "lookup_youtube"}

        # Multi-step agentic browser loop + Harness Verification Pass
        if executed_tools and llm_resp.provider in ("gemini", "ollama"):
            fast_only = all(
                t["tool"] in ("chrome_tab_action", "lookup_youtube", "open_in_chrome")
                and (
                    t["tool"] == "chrome_tab_action"
                    and (t.get("result") or {}).get("action") in ("stop", "pause", "play", "resume", "mute", "unmute", "close")
                )
                for t in executed_tools
            )
            if fast_only:
                if not reply_text:
                    reply_text = "Done, love: " + "; ".join(t["summary"] for t in executed_tools)
            else:
                try:
                    is_browser_flow = any(t["tool"] in browser_tools for t in executed_tools)
                    max_passes = 8
                    once_tools = {
                        "send_email",
                        "send_whatsapp_message",
                        "send_sms",
                        "draft_email",
                        "publish_flow_video_to_youtube",
                        "create_youtube_playlist",
                        "add_video_to_playlist",
                        "update_youtube_video",
                    }
                    seen_once: set[str] = {
                        t["tool"] for t in executed_tools if t.get("tool") in once_tools
                    }
                    seen_exact: set[str] = {
                        f"{t.get('tool')}:{t.get('summary')}" for t in executed_tools
                    }
                    for step_idx in range(max_passes):
                        allow_more = step_idx < (max_passes - 1)
                        verify_prompt = (
                            f"User instruction: {message}\n\n"
                            f"VERIFIED TOOL RESULTS SO FAR:\n{json.dumps(executed_tools, default=str)[:2600]}\n\n"
                            + (
                                "NEVER re-call a tool that already succeeded above (especially send_email, send_whatsapp_message, send_sms). "
                                "If another distinct step from the user's instruction is still unfinished, call only the next needed tool; otherwise reply concisely in Jennifer's voice confirming what actually succeeded."
                                if allow_more
                                else "Summarize accurately in Jennifer's voice what succeeded or is awaiting approval. Do NOT claim you lack tools."
                            )
                        )
                        next_resp = await provider.generate(
                            system_prompt=system_prompt,
                            user_message=verify_prompt,
                            tools=TOOL_DECLARATIONS if allow_more else [],
                            history=[],
                        )
                        if next_resp.tool_calls and allow_more:
                            ran_new = False
                            for next_tc in next_resp.tool_calls:
                                exact_sig = f"{next_tc.name}:{json.dumps(next_tc.arguments, sort_keys=True, default=str)}"
                                if next_tc.name in seen_once or exact_sig in seen_exact:
                                    continue
                                res = await self._dispatch_tool(next_tc)
                                executed_tools.append(res)
                                seen_exact.add(exact_sig)
                                if next_tc.name in once_tools:
                                    seen_once.add(next_tc.name)
                                ran_new = True
                            if ran_new:
                                continue
                        if next_resp.text:
                            reply_text = next_resp.text
                        break
                except Exception:
                    pass

        summaries = [t["summary"] for t in executed_tools]

        last_assistant_reply = ""
        for h in reversed(history):
            if h.get("role") == "assistant":
                last_assistant_reply = h.get("content", "")
                break

        if llm_resp.provider == "local-rules":
            reply_text = self.emotion.craft_offline_reply(
                message,
                char_state,
                summaries,
                context=context_snapshot,
                last_assistant_reply=last_assistant_reply,
            )
        elif not reply_text and summaries:
            reply_text = "Done, love: " + "; ".join(summaries)

        reply_text = clean_reply_text(reply_text) or "I'm right here with you—tell me what you need."

        self._save_message("assistant", reply_text, executed_tools)
        if executed_tools:
            try:
                await self.memory.record_episode(
                    source=source,
                    user_message=message,
                    assistant_reply=reply_text,
                    tools_used=[t["tool"] for t in executed_tools],
                )
            except Exception:
                import logging
                logging.getLogger(__name__).warning(
                    "Auto-RAG hook failed; continuing with standard LLM turn",
                    exc_info=True,
                )
        await ws_manager.broadcast(
            "state_updated",
            {
                "source": source,
                "tools": executed_tools,
                "character": char_state,
                "auto_memories": len(auto_memories),
            },
        )

        local_citations: list[dict[str, Any]] = []
        web_citations: list[dict[str, Any]] = []
        for t in executed_tools:
            tr = t.get("result") or {}
            if isinstance(tr, dict):
                local_citations.extend(tr.get("local_citations") or [])
                web_citations.extend(tr.get("web_citations") or [])

        return {
            "reply": reply_text,
            "provider": llm_resp.provider,
            "tool_results": executed_tools,
            "local_citations": local_citations,
            "web_citations": web_citations,
            "character": char_state,
            "auto_memories_saved": len(auto_memories),
        }

    async def _try_fast_media_command(
        self,
        message: str,
        attachments: list[dict[str, Any]] | None = None,
    ) -> tuple[str, list[dict[str, Any]]] | None:
        """Zero-LLM-overhead fast path for playback controls, YouTube play, and Flow Shorts automation."""
        text = re.sub(r"\s+", " ", (message or "")).strip()
        if not text:
            return None
        if classify_intent(text) == "rag":
            return None
        lower = text.lower().strip(" .!?")

        # Fast-path: clear/delete chat history
        if re.match(r"^(?:please\s+|can you\s+)?(?:clear|delete|wipe|erase)\s+(?:all\s+|our\s+|my\s+)?chat(?:\s+history|\s+messages)?$", lower):
            deleted_cnt = self.clear_chat_history()
            return "Cleared our chat history for you.", [
                {"tool": "clear_chat_history", "status": "executed", "result": {"cleared": True, "deleted_count": deleted_cnt}}
            ]

        # Fast-path: toggle Trusted Auto-Mode / Confirm-Before-Act from chat
        if re.search(r"\b(turn on|enable|activate)\s+(trusted\s+auto[\s-]*mode|auto[\s-]*mode)\b", lower):
            self.autonomy.set_trusted_mode(True)
            return "Trusted Auto-Mode is now ON—I'll execute external actions automatically.", [
                {"tool": "autonomy_policy", "status": "executed", "result": {"trusted_auto_mode": True}}
            ]
        if re.search(r"\b(turn off|disable|enable confirm[\s-]*before[\s-]*act)\b.*\b(auto[\s-]*mode|trusted|confirm)\b", lower) or re.search(
            r"\b(turn on|enable)\s+confirm[\s-]*before[\s-]*act\b", lower
        ):
            self.autonomy.set_trusted_mode(False)
            return "Confirm-Before-Act is now ON—I'll ask for 1-click approval before public or external actions.", [
                {"tool": "autonomy_policy", "status": "executed", "result": {"trusted_auto_mode": False}}
            ]

        # Fast-path: inline visual diagram creation from natural chat
        m_diag = re.match(
            r"^(?:please\s+)?(?:draw|create|make|render|visualize)\s+(?:a\s+|an\s+)?(?:(flowchart|timeline|architecture|layers|sequence|state)\s+)?(?:diagram|flowchart|timeline|stack)\s+(?:of|for)\s+(.+)$",
            text,
            re.IGNORECASE,
        )
        if m_diag and not any(k in lower for k in ("flow tool", "google flow", "youtube", "shorts", "9:16")):
            dtype = (m_diag.group(1) or ("timeline" if "timeline" in lower else "flowchart")).lower()
            subj = m_diag.group(2).strip(" .!?")
            tool_res = await self._dispatch_tool(
                ToolCall("generate_diagram", {"title": subj[:48], "diagram_type": dtype, "source_text": subj, "accent": "cyan"})
            )
            return f"Here's your {dtype} diagram for '{subj[:48]}'.", [tool_res]

        # Fast-path: direct site/tab opening ("open chatgpt", "open flow", "open youtube studio", etc.)
        m_open = re.match(
            r"^(?:please\s+|can you\s+|could you\s+)?open\s+(.+?)(?:\s+tab|\s+in\s+chrome|\s+please)?$",
            lower,
        )
        if m_open:
            site_q = m_open.group(1).strip(" .!?\"'")
            known_sites = {
                "chatgpt": ("https://chatgpt.com/share/6b154261-9ef0-83ec-a2b1-47fbc8c3cde8?ogimg=plain", "ChatGPT"),
                "chat gpt": ("https://chatgpt.com/share/6b154261-9ef0-83ec-a2b1-47fbc8c3cde8?ogimg=plain", "ChatGPT"),
                "chatgpt home": ("https://chatgpt.com", "ChatGPT"),
                "flow": ("https://flow.google.com/shared/tool/2d5b9349-98f0-439e-8ccf-9ce90948b937", "Google Flow"),
                "google flow": ("https://flow.google.com/shared/tool/2d5b9349-98f0-439e-8ccf-9ce90948b937", "Google Flow"),
                "youtube studio": ("https://studio.youtube.com", "YouTube Studio"),
                "yt studio": ("https://studio.youtube.com", "YouTube Studio"),
                "youtube": ("https://www.youtube.com", "YouTube"),
                "gmail": ("https://mail.google.com", "Gmail"),
                "whatsapp": ("https://web.whatsapp.com", "WhatsApp"),
                "google": ("https://www.google.com", "Google"),
            }
            chosen = known_sites.get(site_q)
            if not chosen and (site_q.startswith(("http://", "https://")) or re.match(r"^[a-z0-9\-]+\.[a-z]{2,}(?:/.*)?$", site_q)):
                url_val = site_q if site_q.startswith(("http://", "https://")) else f"https://{site_q}"
                chosen = (url_val, site_q)
            if chosen:
                target_url, label = chosen
                tool_res = await self._dispatch_tool(
                    ToolCall("open_in_chrome", {"url_or_query": target_url, "read_content": False})
                )
                return f"Opened {label} in Chrome for you.", [tool_res]

        # Fast-path: close a specific Chrome tab ("close chatgpt tab", "close the youtube tab", etc.)
        m_close_tab = re.match(
            r"^(?:please\s+|can you\s+|could you\s+)?close\s+(?:the\s+)?(.+?)\s*(?:win\s+)?tab$",
            lower,
        ) or re.match(
            r"^(?:please\s+|can you\s+|could you\s+)?close\s+(?:the\s+)?(chatgpt|chat\s*gpt|flow|google\s*flow|youtube|gmail|whatsapp)$",
            lower,
        )
        if m_close_tab:
            target_q = m_close_tab.group(1).strip().replace("chat gpt", "chatgpt")
            tabs_res = await self.browser.chrome_list_tabs()
            tabs = tabs_res.get("tabs") or []
            matched = next(
                (
                    t
                    for t in tabs
                    if not t.get("is_jennifer")
                    and (target_q in (t.get("title") or "").lower() or target_q in (t.get("url") or "").lower())
                ),
                None,
            )
            if not matched:
                return f"I couldn't find an open '{target_q}' tab in Chrome.", []
            closed = await self.browser._close_cdp_tab(matched["id"])
            if closed:
                return f"Closed the {matched.get('title') or target_q} tab for you.", [
                    {"tool": "chrome_tab_action", "status": "executed", "result": {"closed": True, "tab_id": matched["id"]}}
                ]
            return f"Could not close the '{target_q}' tab right now.", []

        # Fast-path: Flow AI 9:16 Shorts automation (handles typos like 'floe')
        if any(k in lower for k in ("flow", "floe", "9:16", "watermark")) and any(
            k in lower for k in ("video", "short", "shorts", "asmr", "post", "publish", "upload", "generate")
        ):
            privacy = "public" if re.search(r"\bpublic\b", lower) else ("unlisted" if re.search(r"\bunlisted\b", lower) else "private")
            corner = (
                "bottom-left" if "bottom-left" in lower or "bottom left" in lower else
                ("top-right" if "top-right" in lower or "top right" in lower else
                 ("top-left" if "top-left" in lower or "top left" in lower else "bottom-right"))
            )
            img_att = next((a for a in (attachments or []) if a.get("kind") == "image"), None)
            img_path = (img_att or {}).get("path", "")
            m_sub = re.search(
                r"(?:video|short|asmr|showcase|unboxing)\s+(?:of|for)\s+(?:this\s+|the\s+|a\s+|an\s+)?(.+?)(?:\s+in\s+(?:google\s+)?(?:flow|floe)|\s+(?:flow|floe|9:16|remove|download)\b|\s+and\s+(?:post|publish|upload)|\s+on\s+youtube|\s+to\s+youtube|$)",
                text,
                re.IGNORECASE,
            )
            subject = m_sub.group(1).strip(" .!?\"'") if m_sub else ""
            if not subject:
                cleaned = re.sub(
                    r"\b(make|create|generate|ratio|asmr|unboxing|showcase|video|videos|short|shorts|9:16|16:9|"
                    r"in|on|to|of|for|and|then|it|with|as|the|this|my|a|an|please|its|"
                    r"google|flow|floe|tool|remove|watermark|download|hero|shot|post|publish|upload|"
                    r"youtube|channel|private|public|unlisted)\b",
                    " ",
                    text,
                    flags=re.IGNORECASE,
                )
                subject = re.sub(r"\s+", " ", re.sub(r"[^\w\s\-]+", " ", cleaned)).strip()
            if not subject:
                subject = Path(img_att["name"]).stem.replace("_", " ").replace("-", " ") if img_att else "ASMR Showcase"
            clean_title_subj = re.sub(r"\b(bike|bikes|superbike|motorcycle|motorbike|car|cars|vehicle)\b", " ", subject, flags=re.I)
            clean_title_subj = re.sub(r"\s+", " ", clean_title_subj).strip() or subject

            tool_res = await self._dispatch_tool(
                ToolCall(
                    "automate_flow_to_youtube_shorts",
                    {
                        "subject_name": subject,
                        "title": f"{clean_title_subj} ASMR",
                        "image_path": img_path,
                        "prompt": text,
                        "privacy_status": privacy,
                        "corner": corner,
                    },
                )
            )
            job = tool_res.get("result") or {}
            fp = job.get("flow_prep") or {}
            approval_note = (
                " (Trusted Auto-Mode is OFF, so public upload will ask 1-click confirmation in Jennifer — turn on Trusted Auto-Mode for hands-free public posting.)"
                if privacy == "public" and not self.autonomy.is_trusted_mode()
                else ""
            )
            if not fp.get("cdp_connected"):
                reply = (
                    f"Started Flow 9:16 ASMR -> YouTube Shorts ({privacy}) watcher for '{subject}' (Job {job.get('job_id')}), "
                    "but Chrome remote control isn't connected. Open Jennifer via start_jennifer.bat so I can attach the image in Flow directly; "
                    f"I'm watching Downloads to patch and upload it as soon as it downloads.{approval_note}"
                )
            else:
                veh_label = f"{fp.get('vehicle_type', 'vehicle')} ({fp.get('brand', '')} {fp.get('model', '')})".strip()
                steps = [
                    "image attached" if fp.get("file_attached") else "attach image in Flow tab",
                    veh_label if (fp.get("brand") or fp.get("model")) else "set vehicle",
                    "9:16 selected" if fp.get("ratio_selected") else "select 9:16",
                    "Generate clicked" if fp.get("generate_clicked") else "click Generate",
                ]
                reply = (
                    f"Opened your Flow tool for '{subject}' ({', '.join(steps)}). "
                    f"While Flow generates, I'm running your ChatGPT thread to download the 9:16 thumbnail and grab Title, Description & Hashtags, then I'll close both tabs, remove the watermark, and post to YouTube Shorts as {privacy}.{approval_note}"
                )
            return reply, [tool_res]

        media_map = {
            "stop": ("stop", "Stopped the music for you."),
            "pause": ("pause", "Paused the music for you."),
            "mute": ("mute", "Muted the player for you."),
            "unmute": ("unmute", "Unmuted the player for you."),
            "resume": ("resume", "Resumed playback for you."),
            "continue": ("resume", "Resumed playback for you."),
            "close": ("close", "Closed the music tab for you."),
        }
        m_ctrl = re.match(
            r"^(?:please\s+|can you\s+|could you\s+)?(stop|pause|mute|unmute|resume|continue|unpause|close)\s+"
            r"(?:the\s+|this\s+|that\s+)?(?:music|song|songs|audio|track|video|playback|youtube|player|it)(?:\s+now|\s+please)?$",
            lower,
        ) or re.match(
            r"^(?:please\s+)?(?:(stop|pause|mute|unmute|resume|unpause)|play(?:\s+(?:the\s+|this\s+|that\s+)?(?:music|song|video|track|audio|it|that|again))?)$",
            lower,
        )
        if m_ctrl:
            key = m_ctrl.group(1) or "resume"
            act, reply = media_map.get(key, ("resume", "Resumed playback for you."))
            tool_res = await self._dispatch_tool(ToolCall("chrome_tab_action", {"action": act}))
            tr = tool_res.get("result") or {}
            if tr.get("cdp_connected") or tr.get("os_media_key_sent"):
                return reply, [tool_res]
            return (
                "I cannot pause or close your YouTube tab from a regular browser window because Chrome blocks external tab control. Open Jennifer via start_jennifer.bat once and I will stop, pause, and reuse your YouTube tab directly.",
                [tool_res],
            )

        if re.match(r"^(?:please\s+|can you\s+)?open\s+(?:the\s+)?youtube(?:\s+app|\s+website|\s+please)?$", lower):
            open_res = await self._dispatch_tool(ToolCall("open_in_chrome", {"url_or_query": "https://www.youtube.com", "read_content": False}))
            return "Opened YouTube for you.", [open_res]

        if re.match(r"^(?:please\s+|can you\s+)?open\s+(?:my\s+|the\s+)?(?:google\s+)?flow(?:\s+ai|\s+tool|\s+please)?$", lower):
            open_res = await self._dispatch_tool(
                ToolCall("open_in_chrome", {"url_or_query": "https://flow.google.com/shared/tool/2d5b9349-98f0-439e-8ccf-9ce90948b937", "read_content": False})
            )
            return "Opened your Google Flow tool for you.", [open_res]

        m_play = re.match(
            r"^(?:please\s+|can you\s+)?(?:open\s+(?:the\s+)?(?:youtube|yotube)(?:\s*,\s*|\s+and\s+|\s+)?)?play\s+(?:the\s+)?(?:song\s+|music\s+|track\s+|video\s+)?(.+?)$",
            text,
            re.IGNORECASE,
        )
        if m_play:
            raw_play_body = m_play.group(1).strip()
            followup_pattern = re.compile(
                r"(?:,|\band\b|\bthen\b)\s*(?:please\s+)?(?:"
                r"(?:make|put|set|switch)\s+(?:it|this|the\s+video|video)?\s*(?:to\s+|in\s+)?full[\s-]*screen|"
                r"full[\s-]*screen(?:\s+it)?|"
                r"like(?:\s+it|\s+this|\s+the\s+video)?|"
                r"subscribe(?:\s+(?:to\s+)?(?:it|this|the\s+channel))?|"
                r"skip\s+ad|"
                r"mute(?:\s+it)?|unmute(?:\s+it)?|"
                r"theater\s+mode|theatre\s+mode"
                r")\b.*$",
                re.IGNORECASE,
            )
            followup_tail = ""
            m_tail = followup_pattern.search(raw_play_body)
            if m_tail:
                followup_tail = m_tail.group(0)
                raw_play_body = raw_play_body[: m_tail.start()].strip(" ,.!?")
            query = re.sub(
                r"\s+(?:on|in)\s+(?:the\s+)?(?:existing|same|current|this)?\s*(?:youtube\s+tab|youtube|chrome\s+tab|chrome|tab)\s*$",
                "",
                raw_play_body,
                flags=re.IGNORECASE,
            ).strip(" .!?\"'")
            if query and len(query) >= 2 and query.lower() not in (
                "it", "that", "again", "this", "music", "song", "video",
                "the video", "the song", "the music", "the track", "playback", "youtube",
            ):
                yt_res = await self._dispatch_tool(ToolCall("lookup_youtube", {"query_or_url": query}))
                vids = (yt_res.get("result") or {}).get("videos") or []
                top_url = (yt_res.get("result") or {}).get("top_video_url") or ""
                top_title = vids[0].get("title", query) if vids else query
                target_open = top_url or f"https://www.youtube.com/results?search_query={query.replace(' ', '+')}"
                open_res = await self._dispatch_tool(ToolCall("open_in_chrome", {"url_or_query": target_open, "read_content": False}))
                tools_ran = [yt_res, open_res]
                followup_notes: list[str] = []
                if followup_tail and (open_res.get("result") or {}).get("cdp_connected"):
                    import asyncio
                    await asyncio.sleep(1.4)
                    for clause in re.split(r"[,;]+|\s+(?:and|then)\s+", followup_tail.lower()):
                        act_spec = self._map_clause_to_tab_action(clause)
                        if act_spec:
                            act_name, act_target = act_spec
                            act_res = await self._dispatch_tool(
                                ToolCall("chrome_tab_action", {"action": act_name, "query_or_target": act_target})
                            )
                            tools_ran.append(act_res)
                            if (act_res.get("result") or {}).get("ok"):
                                followup_notes.append(act_name.replace("_", " "))
                if top_url:
                    extra = f" ({', '.join(followup_notes)})" if followup_notes else ""
                    return f"Playing {top_title} for you now{extra}.", tools_ran
                return f"Opened YouTube search for {query}.", tools_ran

        # Multi-action YouTube / Chrome tab controls (e.g. "make video full screen, like it and subscribe")
        clause_list = [c.strip() for c in re.split(r"[,;]+|\s+(?:and\s+then|and|then)\s+", lower) if c.strip()]
        if clause_list:
            mapped_actions: list[tuple[str, str]] = []
            all_mapped = True
            for cl in clause_list:
                act_spec = self._map_clause_to_tab_action(cl)
                if not act_spec:
                    all_mapped = False
                    break
                mapped_actions.append(act_spec)
            if all_mapped and mapped_actions:
                tab_tools: list[dict[str, Any]] = []
                ok_labels: list[str] = []
                err_labels: list[str] = []
                for act_name, act_target in mapped_actions:
                    tr_wrap = await self._dispatch_tool(
                        ToolCall("chrome_tab_action", {"action": act_name, "query_or_target": act_target})
                    )
                    tab_tools.append(tr_wrap)
                    tr = tr_wrap.get("result") or {}
                    if tr.get("ok"):
                        label = f"{act_name.replace('_', ' ')} (already active)" if tr.get("already") else act_name.replace("_", " ")
                        ok_labels.append(label)
                    else:
                        err_labels.append(tr.get("error") or f"{act_name} failed")
                if ok_labels and not err_labels:
                    return f"Done: {', '.join(ok_labels)}.", tab_tools
                if ok_labels and err_labels:
                    return f"Completed {', '.join(ok_labels)}; note: {'; '.join(err_labels)}.", tab_tools
                return err_labels[0], tab_tools

        return None

    @staticmethod
    def _map_clause_to_tab_action(clause: str) -> tuple[str, str] | None:
        c = re.sub(
            r"^(?:please|can you|could you|now|just|hey jen|jennifer)\s+",
            "",
            (clause or "").strip(" .!?"),
            flags=re.IGNORECASE,
        ).strip()
        if not c:
            return None
        if re.search(r"\b(?:exit|leave|close)\s+full[\s-]*screen\b", c):
            return ("exit_fullscreen", "")
        if re.search(r"(?:full[\s-]*screen)", c) and not re.search(r"\b(?:how|what|why|when)\b", c):
            return ("fullscreen", "")
        if re.match(r"^(?:hit\s+)?like(?:\s+(?:it|this|that|the\s+video|video))?$", c) or re.match(r"^like\s+(?:it|this|that|the\s+video|video)$", c):
            return ("like", "")
        if re.match(r"^(?:hit\s+)?dislike(?:\s+(?:it|this|that|the\s+video|video))?$", c):
            return ("dislike", "")
        if re.match(r"^unsubscribe(?:\s+(?:from\s+)?(?:it|this|the\s+channel|channel))?$", c):
            return ("unsubscribe", "")
        if re.match(r"^(?:hit\s+)?subscribe(?:\s+(?:to\s+)?(?:it|this|the\s+channel|channel))?$", c):
            return ("subscribe", "")
        if re.match(r"^skip(?:\s+(?:the\s+)?ad)?$", c):
            return ("skip_ad", "")
        if re.match(r"^(?:play\s+)?next(?:\s+(?:video|song|track))?$", c):
            return ("next", "")
        if re.match(r"^(?:play\s+)?(?:previous|prev)(?:\s+(?:video|song|track))?$", c):
            return ("previous", "")
        if re.search(r"\b(?:theater|theatre)\s+mode\b", c):
            return ("theater", "")
        if re.search(r"\b(?:captions|subtitles)\b", c):
            return ("captions", "")
        if re.match(r"^(?:volume\s+up|increase\s+volume|louder)$", c):
            return ("volume_up", "")
        if re.match(r"^(?:volume\s+down|decrease\s+volume|quieter)$", c):
            return ("volume_down", "")
        if re.match(r"^scroll\s+(up|down)$", c):
            return ("scroll", "up" if "up" in c else "down")
        if re.match(r"^(?:refresh|reload)(?:\s+(?:the\s+)?(?:page|tab))?$", c):
            return ("refresh", "")
        if re.match(r"^go\s+back$", c):
            return ("back", "")
        if re.match(r"^go\s+forward$", c):
            return ("forward", "")
        if re.match(r"^mute(?:\s+(?:it|this|video|youtube|tab|audio))?$", c):
            return ("mute", "")
        if re.match(r"^unmute(?:\s+(?:it|this|video|youtube|tab|audio))?$", c):
            return ("unmute", "")
        if re.match(r"^pause(?:\s+(?:it|this|video|youtube|tab))?$", c):
            return ("pause", "")
        if re.match(r"^stop(?:\s+(?:it|this|video|youtube|tab))?$", c):
            return ("stop", "")
        if re.match(r"^(?:resume|unpause|continue)(?:\s+(?:it|this|video|youtube|tab))?$", c):
            return ("resume", "")
        return None

    async def _dispatch_tool(self, tc: ToolCall) -> dict[str, Any]:
        name = tc.name
        args = dict(tc.arguments or {})

        # High-risk guardrail check
        if self.autonomy.requires_confirmation(name):
            summary = f"{name}({json.dumps(args)})"
            pending = self.autonomy.queue_pending_action(name, args, summary)
            await ws_manager.broadcast("pending_action_created", pending)
            return {
                "tool": name,
                "status": "awaiting_confirmation",
                "summary": f"Queued '{name}' for your approval (Confirm-Before-Act)",
                "result": pending,
            }

        result: Any = None
        summary = f"Executed {name}"

        if name == "add_memory":
            result = await self.memory.add_memory(
                content=args.get("content", ""),
                category=args.get("category", "general"),
                importance=int(args.get("importance", 3)),
            )
            summary = f"Saved memory: {result['content']}"
        elif name == "search_memory":
            result = await self.memory.search_memories(args.get("query", ""))
            summary = f"Found {len(result)} matching memories"
        elif name == "create_task":
            result = self.planner.add_task(
                {
                    "title": args.get("title", "Untitled Task"),
                    "category": args.get("category", "general"),
                    "priority": int(args.get("priority", 3)),
                    "estimated_minutes": int(args.get("estimated_minutes", 45)),
                    "due_date": args.get("due_date"),
                    "is_daily_checklist": bool(args.get("is_daily_checklist", True)),
                }
            )
            summary = f"Added task '{result['title']}'"
        elif name == "complete_task":
            result = self.planner.update_task_status(int(args["task_id"]), "completed")
            summary = f"Completed task #{args['task_id']}"
        elif name == "add_exam":
            exam_date = args.get("exam_date")
            if not exam_date:
                days = int(args.get("days_from_now", 7))
                exam_date = (date.today() + timedelta(days=days)).isoformat()
            result = self.planner.add_exam(
                {
                    "course": args.get("course", "Course"),
                    "title": args.get("title", "Exam"),
                    "exam_date": exam_date,
                    "syllabus_notes": args.get("syllabus_notes", ""),
                }
            )
            summary = f"Added exam '{result['course']}: {result['title']}' on {exam_date}"
        elif name == "add_project":
            result = self.planner.add_project(
                {
                    "title": args.get("title", "New Project"),
                    "description": args.get("description", ""),
                    "deadline": args.get("deadline"),
                }
            )
            summary = f"Created project '{result['title']}'"
        elif name == "generate_daily_checklist":
            result = self.planner.generate_daily_checklist()
            summary = f"Generated daily checklist ({len(result)} items)"
        elif name == "generate_schedule":
            energy = args.get("energy_level", "high")
            result = self.planner.generate_adaptive_schedule(energy_level=energy)
            summary = f"Built adaptive schedule ({len(result)} time blocks)"
        elif name == "create_reminder":
            remind_at = args.get("remind_at")
            if not remind_at:
                mins = int(args.get("minutes_from_now", 30))
                remind_at = (datetime.now() + timedelta(minutes=mins)).isoformat(timespec="minutes")
            result = self.planner.add_reminder(
                {
                    "title": args.get("title", "Reminder"),
                    "message": args.get("message", ""),
                    "remind_at": remind_at,
                    "priority": args.get("priority", "normal"),
                }
            )
            summary = f"Scheduled reminder '{result['title']}' at {remind_at}"
        elif name == "generate_diagram":
            title = args.get("title", "Study Diagram")
            dtype = args.get("diagram_type", "flowchart")
            source_text = args.get("source_text", "")
            if "schedule" in (title + " " + source_text).lower():
                blocks = self.planner.list_schedule()
                nodes = [
                    {"label": b["title"], "sub": f"{b['start_time']} - {b['end_time']}"}
                    for b in blocks
                ] or self.diagram.parse_prompt_to_nodes(source_text or title)
                dtype = "timeline"
            else:
                nodes = self.diagram.parse_prompt_to_nodes(source_text or title)
            result = self.diagram.create_and_save(title=title, nodes=nodes, diagram_type=dtype)
            summary = f"Generated {dtype} diagram '{title}'"
        elif name == "read_emails":
            result = await self.google.list_recent_emails(limit=int(args.get("limit", 5)))
            cnt = len(result.get("emails") or [])
            summary = f"Fetched {cnt} emails ({result.get('mode')})"
        elif name == "read_whatsapp_messages":
            result = await self.messaging.list_whatsapp_messages(
                query=str(args.get("query") or ""),
                limit=int(args.get("limit") or 15),
            )
            summary = f"Read {result.get('count', 0)} WhatsApp messages"
        elif name == "draft_email":
            result = await self.google.create_gmail_draft(
                to=args.get("to", ""),
                subject=args.get("subject", ""),
                body=args.get("body", ""),
            )
            summary = f"Prepared Gmail draft to {args.get('to', '')}"
        elif name == "sync_calendar":
            result = await self.google.list_calendar_events(days=int(args.get("days", 7)))
            summary = f"Synced {len(result.get('events') or [])} calendar events"
        elif name == "list_drive_files":
            result = await self.google.list_drive_files(query=args.get("query"))
            summary = f"Listed {len(result.get('files') or [])} Drive files ({result.get('mode')})"
        elif name == "lookup_youtube":
            q = args.get("query_or_url", "").strip()
            if "http" in q and any(tok in q for tok in ("watch?v=", "youtu.be/", "/shorts/")):
                result = await self.google.lookup_youtube_video(q)
                summary = f"Looked up YouTube video: {result.get('title')}"
            elif "http" in q and "youtube.com" in q:
                result = await self.browser.chrome_navigate_and_read(q)
                summary = f"Opened YouTube in Google Chrome"
            elif not q or "playlist" in q.lower():
                result = await self.google.list_youtube_playlists()
                summary = f"Fetched {len(result.get('playlists') or [])} YouTube playlists"
            else:
                result = await self.google.search_youtube(q)
                vids = result.get("videos") or []
                if vids:
                    result["top_video_url"] = vids[0].get("url", "")
                summary = f"Found {len(vids)} YouTube videos for '{q}'"
        elif name == "get_youtube_channel":
            result = await self.google.get_youtube_channel(limit=int(args.get("limit") or 10))
            ch = result.get("channel") or {}
            summary = (
                f"Fetched YouTube channel '{ch.get('title')}' ({ch.get('subscribers')} subs)"
                if ch
                else result.get("message", "YouTube channel checked")
            )
        elif name == "web_search":
            result = await self.browser.web_search(args.get("query", ""), limit=int(args.get("limit") or 6))
            summary = f"Searched web for '{args.get('query', '')}' ({result.get('count', 0)} results)"
        elif name == "fetch_webpage":
            result = await self.browser.fetch_webpage(args.get("url", ""))
            summary = f"Read webpage '{result.get('title') or args.get('url', '')}'"
        elif name == "open_in_chrome":
            wait_sec = 0.0 if args.get("read_content") is False else 2.5
            result = await self.browser.chrome_navigate_and_read(
                args.get("url_or_query", "https://www.google.com"),
                wait_seconds=wait_sec,
                reuse_tab=not bool(args.get("new_tab", False)),
            )
            summary = f"Opened '{args.get('url_or_query', '')}' in Google Chrome"
        elif name == "chrome_list_tabs":
            result = await self.browser.chrome_list_tabs()
            summary = f"Listed {result.get('count', 0)} open Chrome tabs"
        elif name == "chrome_switch_tab":
            result = await self.browser.chrome_switch_tab(args.get("tab_id_or_match", ""))
            summary = f"Switched Chrome to tab '{result.get('title') or args.get('tab_id_or_match', '')}'"
        elif name == "chrome_tab_action":
            result = await self.browser.chrome_tab_action(
                action=args.get("action", "read"),
                query_or_target=args.get("query_or_target", ""),
                tab_id=args.get("tab_id", ""),
            )
            summary = f"Chrome tab {args.get('action', 'read')}: {result.get('clicked') or result.get('title') or result.get('url') or result.get('error', '')}"
        elif name == "verify_submission":
            sid = int(args["submission_id"])
            result = self.submissions.verify_submission(sid)
            summary = (
                f"Submission #{sid} {result['verification_status']}: {result['verification_notes']}"
                if result
                else f"Submission #{sid} not found"
            )
        elif name == "edit_flow_video":
            patched = await patch_flow_video(
                video_path=args.get("video_path", ""),
                corner=args.get("corner", "bottom-right"),
            )
            thumb = await prepare_thumbnail(
                video_path=patched["edited_video"],
                title_text=args.get("title_text", ""),
                thumbnail_path=args.get("thumbnail_path", ""),
            )
            result = {**patched, **thumb}
            summary = f"Patched watermark ({patched['patch_box']['corner']}) & prepared thumbnail for {patched['edited_video']}"
        elif name == "list_local_files":
            result = list_local_files(
                folder=args.get("folder", "Desktop"),
                query=args.get("query", ""),
                limit=int(args.get("limit") or 30),
            )
            summary = f"Listed {result.get('count', 0)} items in {result.get('folder', 'Desktop')}"
        elif name == "read_local_document":
            result = read_local_document(args.get("file_path", ""))
            summary = f"Read local file '{result.get('name') or args.get('file_path', '')}'"
        elif name == "manage_local_file":
            act = str(args.get("action") or "").strip().lower()
            src = str(args.get("source_path") or "")
            dst = str(args.get("destination_path") or "")
            if act == "delete" and not self.autonomy.is_trusted_mode():
                pending = self.autonomy.queue_pending_action(
                    "manage_local_file",
                    {"action": act, "source_path": src, "destination_path": dst},
                    f"Delete local path: {src}",
                )
                return {
                    "tool": name,
                    "status": "awaiting_confirmation",
                    "result": pending,
                    "summary": f"Queued confirmation to delete '{src}'",
                }
            result = manage_local_file(act, src, dst)
            summary = f"File {act}: {result.get('destination') or result.get('path') or result.get('deleted') or result.get('error', src)}"
        elif name == "organize_local_folder":
            result = organize_local_folder(args.get("folder", "Desktop"))
            summary = f"Organized {result.get('moved_count', 0)} file(s) in {result.get('folder', 'Desktop')}"
        elif name == "search_skills_hub":
            hits = self.skills_hub.search_skills(
                query=args.get("query", ""),
                pack=args.get("pack", ""),
                limit=int(args.get("limit") or 8),
            )
            result = {"count": len(hits), "skills": hits}
            summary = f"Found {len(hits)} specialized skills for '{args.get('query', '')}'"
        elif name == "load_skill":
            loaded = self.skills_hub.load_skill(args.get("skill_id", ""))
            result = loaded or {"ok": False, "error": "Skill not found"}
            summary = f"Loaded skill '{loaded['name']}'" if loaded else "Skill not found"
        elif name == "run_browser_agent":
            result = await self.browser_use.run_task(
                task=args.get("task", ""),
                max_steps=int(args.get("max_steps") or 12),
            )
            summary = f"Browser Use task: {result.get('final_result') or result.get('error', 'done')}"
        elif name == "rag_search_and_answer":
            if self.rag_engine is None:
                from app.rag.graph import CorrectiveRAGEngine

                self.rag_engine = CorrectiveRAGEngine(browser=self.browser)
            result = await self.rag_engine.query(
                str(args.get("query") or ""),
                project_tag=args.get("project_tag"),
                force_web=bool(args.get("force_web", False)),
            )
            lc = len(result.get("local_citations") or [])
            wc = len(result.get("web_citations") or [])
            summary = f"Hybrid RAG ({result.get('evidence_grade', 'rag')}): {lc} local, {wc} web citations"
        elif name == "clear_chat_history":
            deleted_cnt = self.clear_chat_history()
            result = {"cleared": True, "deleted_count": deleted_cnt}
            summary = f"Cleared {deleted_cnt} chat message(s)"
        elif name == "automate_flow_to_youtube_shorts":
            result = await start_flow_shorts_automation(
                subject_name=args.get("subject_name", "AI Short"),
                title=args.get("title", ""),
                image_path=args.get("image_path", ""),
                prompt=args.get("prompt", ""),
                privacy_status=args.get("privacy_status", "private"),
                corner=args.get("corner", "bottom-right"),
                browser=self.browser,
                google=self.google,
                autonomy=self.autonomy,
            )
            summary = f"Started Flow 9:16 ASMR -> YouTube Shorts ({result['privacy_status']}) job {result['job_id']}"
        elif name in (
            "send_whatsapp_message",
            "send_sms",
            "send_email",
            "submit_file",
            "answer_phone_call",
            "create_youtube_playlist",
            "add_video_to_playlist",
            "update_youtube_video",
            "publish_flow_video_to_youtube",
        ):
            result = await self._execute_external_tool(name, args)
            if name == "submit_file" and "submission_id" in args:
                summary = f"Submitted deliverable #{args['submission_id']} (Trusted Auto-Mode)"
            elif result.get("sent"):
                summary = f"Sent {name.replace('send_', '').replace('_message', '')} to {args.get('recipient', '')}"
            elif name in ("send_whatsapp_message", "send_sms", "send_email"):
                summary = f"{name} could not deliver: {result.get('error', 'not configured')}"
            else:
                summary = f"Executed {name}"
        else:
            summary = f"Unknown tool '{name}'"

        self.autonomy.log_action(
            actor="jennifer",
            action=summary,
            tool_name=name,
            risk_level=self.autonomy.get_risk_level(name),
            status="executed",
            detail=args,
        )
        return {"tool": name, "status": "executed", "summary": summary, "result": result}

    async def _execute_external_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Dispatch high-risk external actions uniformly across Trusted Auto-Mode and approvals."""
        if name == "send_whatsapp_message":
            return await self.messaging.send_whatsapp(
                recipient=args.get("recipient", ""),
                message=args.get("message", ""),
                project_tag=args.get("project_tag", ""),
            )
        if name == "send_sms":
            return await self.messaging.send_sms(
                recipient=args.get("recipient", ""),
                message=args.get("message", ""),
                project_tag=args.get("project_tag", ""),
            )
        if name == "send_email":
            return await self.messaging.send_email(
                recipient=args.get("recipient", ""),
                subject=args.get("subject", "Message from Jennifer"),
                body=args.get("body") or args.get("message", ""),
                project_tag=args.get("project_tag", ""),
            )
        if name == "create_youtube_playlist":
            return await self.google.create_youtube_playlist(
                title=args.get("title", "Jennifer Playlist"),
                description=args.get("description", ""),
                privacy_status=args.get("privacy_status", "private"),
            )
        if name == "add_video_to_playlist":
            return await self.google.add_video_to_playlist(
                playlist_id=args.get("playlist_id", ""),
                video_id_or_url=args.get("video_id_or_url", ""),
            )
        if name == "update_youtube_video":
            return await self.google.update_youtube_video(
                video_id_or_url=args.get("video_id_or_url", ""),
                title=args.get("title", ""),
                description=args.get("description", ""),
                tags=args.get("tags"),
                privacy_status=args.get("privacy_status", ""),
            )
        if name == "publish_flow_video_to_youtube":
            vpath = (args.get("video_path") or "").strip()
            if not vpath or "_clean" not in vpath.lower():
                patched = await patch_flow_video(video_path=vpath, corner=args.get("corner", "bottom-right"))
                vpath = patched["edited_video"]
            tpath = (args.get("thumbnail_path") or "").strip()
            if not tpath:
                thumb = await prepare_thumbnail(
                    video_path=vpath,
                    title_text=args.get("title", ""),
                    thumbnail_path="",
                )
                tpath = thumb["thumbnail_path"]
            up = await self.google.upload_youtube_video(
                file_path=vpath,
                title=args.get("title", "AI Short"),
                description=args.get("description", ""),
                tags=args.get("tags"),
                privacy_status=args.get("privacy_status", "public"),
            )
            if up.get("uploaded") and up.get("video_id") and tpath:
                try:
                    th_res = await self.google.set_youtube_thumbnail(up["video_id"], tpath)
                    up["thumbnail"] = th_res
                except Exception as exc:
                    up["thumbnail_error"] = str(exc)
            up["edited_video"] = vpath
            up["thumbnail_path"] = tpath
            return up
        if name == "submit_file" and "submission_id" in args:
            return self.submissions.mark_submitted(int(args["submission_id"]))
        if name == "manage_local_file":
            return manage_local_file(
                str(args.get("action") or ""),
                str(args.get("source_path") or ""),
                str(args.get("destination_path") or ""),
            )
        return execute_connector_stub(name, args)

    async def approve_or_reject_action(self, action_id: int, approved: bool) -> dict[str, Any] | None:
        resolved = self.autonomy.resolve_pending_action(action_id, approved)
        if not resolved:
            return None
        if approved:
            exec_res = await self._execute_external_tool(resolved["tool_name"], resolved["payload"])
            resolved["execution"] = exec_res
        await ws_manager.broadcast("state_updated", {"action_resolved": resolved})
        return resolved
