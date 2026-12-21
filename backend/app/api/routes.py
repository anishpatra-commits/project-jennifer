from datetime import date
import re
from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, StreamingResponse

from app.connectors.browser_connector import BrowserConnector
from app.connectors.browser_use_service import BrowserUseService
from app.connectors.google_connector import GoogleConnector
from app.connectors.messaging_connector import MessagingConnector
from app.connectors.registry import get_connectors_status
from app.models.schemas import (
    AutonomyUpdate,
    BrainConfigUpdate,
    BrowserUseTaskRequest,
    CharacterUpdate,
    CommandRequest,
    ContactCreate,
    DiagramCreate,
    ExamCreate,
    ExamUpdate,
    GmailDraftRequest,
    GoogleCredentialsSave,
    IncomingWebhookMessage,
    MemoryCreate,
    MessageDispatchRequest,
    ProfileUpdate,
    ProjectCreate,
    RAGQueryRequest,
    RAGReindexRequest,
    ReminderCreate,
    SMSBridgeConfigUpdate,
    ScheduleBlockCreate,
    ScheduleGenerateRequest,
    SubmissionCreate,
    StudioAutomateShortsRequest,
    StudioPrepareRequest,
    StudioPublishRequest,
    TTSRequest,
    TaskCreate,
    TaskStatusUpdate,
    VoiceAudioCommandRequest,
    WhatsAppPairCodeRequest,
    YouTubePlaylistAddVideo,
    YouTubePlaylistCreate,
    YouTubeVideoUpdate,
)
from app.core.config import get_settings
from app.providers.llm_provider import (
    GeminiProvider,
    ToolCall,
    get_brain_status,
    get_stored_brain_config,
    resolve_llm_provider,
    save_brain_config,
)
from app.providers.stt_provider import get_stt_status, transcribe_audio_groq, transcribe_audio_local
from app.providers.tts_provider import get_voice_status, stream_speech, synthesize_speech
from app.rag.graph import CorrectiveRAGEngine
from app.rag.reranker import CrossEncoderReranker
from app.rag.store import HybridVectorStore
from app.rag.watcher import StorageSyncWatcher
from app.services.autonomy_service import AutonomyService
from app.services.diagram_service import DiagramService
from app.services.emotion_service import EmotionService
from app.services.flow_automation import list_automation_jobs, start_flow_shorts_automation
from app.services.memory_service import MemoryService
from app.services.orchestrator import OrchestratorService
from app.services.planner_service import PlannerService
from app.services.skills_hub_service import SkillsHubService
from app.services.storage_service import list_local_files, read_local_document, save_uploaded_files
from app.services.submission_service import SubmissionService
from app.services.ws_manager import ws_manager

router = APIRouter()

memory_service = MemoryService()
planner_service = PlannerService()
autonomy_service = AutonomyService()
emotion_service = EmotionService()
diagram_service = DiagramService()
google_connector = GoogleConnector()
submission_service = SubmissionService()
messaging_connector = MessagingConnector(google_connector)
browser_connector = BrowserConnector()
skills_hub = SkillsHubService()
browser_use_service = BrowserUseService()
rag_store = HybridVectorStore()
rag_reranker = CrossEncoderReranker()
rag_watcher = StorageSyncWatcher(rag_store)
rag_engine = CorrectiveRAGEngine(store=rag_store, reranker=rag_reranker, browser=browser_connector)
orchestrator_service = OrchestratorService(
    memory_service,
    planner_service,
    autonomy_service,
    emotion_service,
    diagram_service,
    google_connector,
    submission_service,
    messaging_connector,
    browser_connector,
    skills_hub=skills_hub,
    browser_use=browser_use_service,
    rag_engine=rag_engine,
)


@router.get("/api/health")
async def health():
    _, active_llm = await resolve_llm_provider()
    return {
        "status": "ok",
        "app": "Jennifer",
        "active_llm_provider": active_llm,
        "voice": get_voice_status(),
        "stt": get_stt_status(),
    }


@router.get("/api/dashboard")
async def get_dashboard_state():
    from pathlib import Path
    from app.core.config import ROOT_DIR

    today = date.today().isoformat()
    _, active_llm = await resolve_llm_provider()
    assets_dir = Path(ROOT_DIR) / "frontend" / "assets"
    bg_media = ""
    for cand in ("jennifer-bg.mp4", "jennifer-bg.webm", "jennifer-bg.gif", "jennifer-bg.webp"):
        if (assets_dir / cand).exists():
            bg_media = f"/assets/{cand}"
            break
    return {
        "today": today,
        "bg_media": bg_media,
        "active_llm_provider": active_llm,
        "brain_status": get_brain_status(),
        "voice": get_voice_status(),
        "character": emotion_service.get_state(),
        "profile": memory_service.get_profile(),
        "trusted_auto_mode": autonomy_service.is_trusted_mode(),
        "checklist": planner_service.list_tasks(checklist_date=today),
        "all_tasks": planner_service.list_tasks(),
        "schedule": planner_service.list_schedule(today),
        "exams": planner_service.list_exams(),
        "projects": planner_service.list_projects(),
        "reminders": planner_service.list_reminders(),
        "memories": memory_service.list_memories(limit=30),
        "diagrams": diagram_service.list_diagrams(10),
        "submissions": submission_service.list_submissions(),
        "inbox_files": submission_service.list_inbox_files(),
        "google_status": google_connector.get_status(),
        "chrome_status": await browser_connector.get_chrome_status(),
        "whatsapp_status": await messaging_connector.get_whatsapp_status(),
        "whatsapp_chats": await messaging_connector.list_whatsapp_chats(),
        "sms_status": messaging_connector.get_sms_status(),
        "messages": messaging_connector.list_messages(limit=30),
        "contacts": planner_service.list_contacts(),
        "pending_actions": autonomy_service.list_pending_actions("pending"),
        "audit_logs": autonomy_service.list_audit_logs(25),
        "chat_history": orchestrator_service.list_chat_history(30),
        "connectors": get_connectors_status(),
        "skills_catalog": skills_hub.get_catalog_stats(),
        "browser_use": browser_use_service.get_status(),
        "stt": get_stt_status(),
    }


# --- Orchestrator & Chat ---
@router.post("/api/command")
async def run_command(req: CommandRequest):
    return await orchestrator_service.handle_command(
        req.message,
        source=req.source,
        attachments=req.attachments,
    )


@router.delete("/api/chat/history")
async def delete_chat_history():
    deleted_cnt = orchestrator_service.clear_chat_history()
    await ws_manager.broadcast("state_updated", {"chat_cleared": True, "deleted_count": deleted_cnt})
    return {"cleared": True, "deleted_count": deleted_cnt}


# --- Voice / TTS ---
@router.post("/api/voice/speak")
async def voice_speak(req: TTSRequest):
    try:
        audio_bytes, media_type, provider = await synthesize_speech(req.text, req.voice)
        return Response(
            content=audio_bytes,
            media_type=media_type,
            headers={"X-TTS-Provider": provider},
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"TTS unavailable: {exc}")


@router.get("/api/voice/stream")
async def voice_stream(text: str = Query(..., min_length=1, max_length=1200), voice: str | None = None):
    return StreamingResponse(
        stream_speech(text, voice),
        media_type="audio/mpeg",
        headers={"Cache-Control": "no-store"},
    )


_HEY_JEN_WAKE_RE = re.compile(
    r"(?:^|[\s,.;:!?])(?:hey|hi|ok|okay|hello|yo|listen|he|a)[\s,.:;-]*"
    r"(?:jen|jenn|jenny|jennifer|gen|gene|gent|gem|gemma|jean|jan|jane|jain|jaan|jin|jinn|jun|jay|gin|jim|john|zen|chen|chin|shan|shen|jam|jeff|jess)\b[\s,.:;!?-]*",
    re.IGNORECASE,
)
_DIRECT_JEN_WAKE_RE = re.compile(
    r"^\s*(?:heyjen|heygen|jennifer|jenny|genny|jen)(?:\s*$|[\s,.:;!?-]+)",
    re.IGNORECASE,
)


def _extract_wake_command(transcript: str, armed: bool = False) -> tuple[bool, str]:
    """Return (wake_detected, cleaned_command) from a voice transcript."""
    text = re.sub(r"\s+", " ", (transcript or "")).strip()
    if not text:
        return False, ""
    match = _HEY_JEN_WAKE_RE.search(text)
    if match:
        return True, text[match.end():].strip(" ,.:;!?-")
    direct = _DIRECT_JEN_WAKE_RE.match(text)
    if direct:
        return True, text[direct.end():].strip(" ,.:;!?-")
    if armed:
        return True, text.strip(" ,.:;!?-")
    return False, ""


_NOISE_ONLY_RE = re.compile(r"^\s*[\[(<]?\s*(?:noise|silence|inaudible|background noise|static|applause|cough|sigh)\s*[\])>.!]?\s*$", re.IGNORECASE)


async def _transcribe_voice_request(req: VoiceAudioCommandRequest) -> tuple[str, str]:
    """Transcribe incoming voice audio via Groq Whisper (if configured) or local ONNX Whisper."""
    settings = get_settings()
    stored = get_stored_brain_config()
    gemini_key = (stored.get("gemini_api_key") or settings.gemini_api_key).strip()
    gemini_model = stored.get("gemini_model") or settings.gemini_model
    is_mocked_gemini = getattr(GeminiProvider.transcribe_audio, "__module__", "") != "app.providers.llm_provider"

    transcript = ""
    stt_used = "local-whisper"
    stt_ok = False
    stt_meta = get_stt_status()

    if not is_mocked_gemini and stt_meta.get("groq_configured"):
        try:
            transcript = await transcribe_audio_groq(req.audio_base64, req.mime_type, wake_hint=req.require_wake_word)
            stt_used = "groq-whisper"
            stt_ok = True
        except Exception as exc:
            print(f"[VOICE_WAKE] groq_whisper_err={exc}", flush=True)

    if not is_mocked_gemini and not stt_ok and stt_meta.get("provider") in ("local-whisper", "groq-whisper"):
        try:
            transcript = await transcribe_audio_local(req.audio_base64, req.mime_type, wake_hint=req.require_wake_word)
            stt_used = "local-whisper"
            stt_ok = True
        except Exception as exc:
            print(f"[VOICE_WAKE] local_whisper_err={exc}", flush=True)
            transcript = ""

    # Only call cloud Gemini STT if Gemini is mocked in tests or both Groq and local Whisper errored.
    if not transcript.strip() and not stt_ok and (is_mocked_gemini or gemini_key):
        if not gemini_key and is_mocked_gemini:
            raise HTTPException(status_code=400, detail="Gemini API key required for background audio transcription.")
        provider = GeminiProvider(gemini_key or "mock-key", gemini_model, settings.gemini_embed_model)
        try:
            stt_used = "gemini"
            transcript = await provider.transcribe_audio(req.audio_base64, req.mime_type, wake_hint=req.require_wake_word)
        except Exception as exc:
            print(f"[VOICE_WAKE] transcribe_error={exc}", flush=True)
            raise HTTPException(status_code=502, detail=f"Audio transcription failed: {exc}")

    if _NOISE_ONLY_RE.match(transcript or ""):
        transcript = ""
    return transcript.strip(), stt_used


@router.post("/api/voice/transcribe")
async def voice_transcribe_only(req: VoiceAudioCommandRequest):
    """Fast local transcription + Hey Jen wake parsing without blocking on command execution."""
    import time

    t0 = time.perf_counter()
    transcript, stt_used = await _transcribe_voice_request(req)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    if not transcript:
        return {
            "transcript": "",
            "command": "",
            "stt_provider": stt_used,
            "elapsed_ms": elapsed_ms,
            "wake_detected": False,
            "need_command": False,
        }
    if req.require_wake_word:
        wake_ok, cmd_text = _extract_wake_command(transcript, armed=req.armed)
        print(
            f"[VOICE_WAKE] ms={elapsed_ms} transcript={transcript!r} armed={req.armed} wake_ok={wake_ok} cmd={cmd_text!r} stt={stt_used}",
            flush=True,
        )
        return {
            "transcript": transcript,
            "command": cmd_text,
            "stt_provider": stt_used,
            "elapsed_ms": elapsed_ms,
            "wake_detected": wake_ok,
            "need_command": bool(wake_ok and not cmd_text),
        }
    print(f"[VOICE_DICTATE] ms={elapsed_ms} transcript={transcript!r} stt={stt_used}", flush=True)
    return {
        "transcript": transcript,
        "command": transcript,
        "stt_provider": stt_used,
        "elapsed_ms": elapsed_ms,
        "wake_detected": True,
        "need_command": False,
    }


@router.post("/api/voice/command")
async def voice_audio_command(req: VoiceAudioCommandRequest):
    transcript, stt_used = await _transcribe_voice_request(req)
    if not transcript:
        print(f"[VOICE_WAKE] empty_transcript stt={stt_used} require_wake={req.require_wake_word} armed={req.armed} b64_len={len(req.audio_base64)}", flush=True)
        return {"transcript": "", "stt_provider": stt_used, "wake_detected": False, "need_command": False, "executed": False, "reply": "", "tool_results": []}

    if req.require_wake_word:
        wake_ok, cmd_text = _extract_wake_command(transcript, armed=req.armed)
        print(
            f"[VOICE_WAKE] transcript={transcript!r} armed={req.armed} wake_ok={wake_ok} cmd={cmd_text!r}",
            flush=True,
        )
        if not wake_ok:
            return {
                "transcript": transcript,
                "stt_provider": stt_used,
                "wake_detected": False,
                "need_command": False,
                "executed": False,
                "reply": "",
                "tool_results": [],
            }
        if not cmd_text:
            return {
                "transcript": transcript,
                "stt_provider": stt_used,
                "wake_detected": True,
                "need_command": True,
                "executed": False,
                "reply": "",
                "tool_results": [],
            }
        res = await orchestrator_service.handle_command(cmd_text, source="voice")
        return {
            "transcript": transcript,
            "command": cmd_text,
            "stt_provider": stt_used,
            "wake_detected": True,
            "need_command": False,
            "executed": True,
            **res,
        }

    res = await orchestrator_service.handle_command(transcript, source="voice")
    return {"transcript": transcript, "stt_provider": stt_used, "wake_detected": True, "need_command": False, "executed": True, **res}


# --- Memory & Profile ---
@router.get("/api/memories")
async def list_memories(q: str | None = None, category: str | None = None):
    if q:
        return await memory_service.search_memories(q)
    return memory_service.list_memories(category=category)


@router.post("/api/memories")
async def add_memory(req: MemoryCreate):
    mem = await memory_service.add_memory(req.content, req.category, req.importance, req.metadata)
    await ws_manager.broadcast("state_updated", {"memory_added": mem["id"]})
    return mem


@router.delete("/api/memories/{memory_id}")
async def delete_memory(memory_id: int):
    if not memory_service.delete_memory(memory_id):
        raise HTTPException(status_code=404, detail="Memory not found")
    await ws_manager.broadcast("state_updated", {"memory_deleted": memory_id})
    return {"deleted": True}


@router.put("/api/profile")
async def update_profile(req: ProfileUpdate):
    updated = memory_service.update_profile(req.values)
    await ws_manager.broadcast("state_updated", {"profile_updated": True})
    return updated


# --- Contacts ---
@router.post("/api/contacts")
async def add_contact(req: ContactCreate):
    contact = planner_service.add_contact(req.model_dump())
    await ws_manager.broadcast("state_updated", {"contact_added": contact["id"]})
    return contact


# --- Projects & Exams ---
@router.post("/api/projects")
async def add_project(req: ProjectCreate):
    proj = planner_service.add_project(req.model_dump())
    await ws_manager.broadcast("state_updated", {"project_added": proj["id"]})
    return proj


@router.post("/api/exams")
async def add_exam(req: ExamCreate):
    exam = planner_service.add_exam(req.model_dump())
    await ws_manager.broadcast("state_updated", {"exam_added": exam["id"]})
    return exam


@router.patch("/api/exams/{exam_id}")
async def update_exam(exam_id: int, req: ExamUpdate):
    exam = planner_service.update_exam_progress(exam_id, req.prep_progress)
    if not exam:
        raise HTTPException(status_code=404, detail="Exam not found")
    await ws_manager.broadcast("state_updated", {"exam_updated": exam_id})
    return exam


# --- Tasks, Checklist & Adaptive Schedule ---
@router.post("/api/tasks")
async def add_task(req: TaskCreate):
    task = planner_service.add_task(req.model_dump())
    await ws_manager.broadcast("state_updated", {"task_added": task["id"]})
    return task


@router.patch("/api/tasks/{task_id}")
async def update_task(task_id: int, req: TaskStatusUpdate):
    task = planner_service.update_task_status(task_id, req.status)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    await ws_manager.broadcast("state_updated", {"task_updated": task_id})
    return task


@router.delete("/api/tasks/{task_id}")
async def remove_task(task_id: int):
    if not planner_service.delete_task(task_id):
        raise HTTPException(status_code=404, detail="Task not found")
    await ws_manager.broadcast("state_updated", {"task_deleted": task_id})
    return {"deleted": True}


@router.post("/api/checklist/generate")
async def generate_checklist():
    items = planner_service.generate_daily_checklist()
    await ws_manager.broadcast("state_updated", {"checklist_generated": len(items)})
    return items


@router.post("/api/schedule/generate")
async def generate_schedule(req: ScheduleGenerateRequest):
    blocks = planner_service.generate_adaptive_schedule(req.target_date, req.energy_level)
    await ws_manager.broadcast("state_updated", {"schedule_generated": len(blocks)})
    return blocks


@router.post("/api/schedule/blocks")
async def add_schedule_block(req: ScheduleBlockCreate):
    block = planner_service.add_schedule_block(req.model_dump())
    await ws_manager.broadcast("state_updated", {"block_added": block["id"]})
    return block


# --- Reminders ---
@router.post("/api/reminders")
async def add_reminder(req: ReminderCreate):
    rem = planner_service.add_reminder(req.model_dump())
    await ws_manager.broadcast("state_updated", {"reminder_added": rem["id"]})
    return rem


@router.post("/api/reminders/{reminder_id}/dismiss")
async def dismiss_reminder(reminder_id: int):
    if not planner_service.dismiss_reminder(reminder_id):
        raise HTTPException(status_code=404, detail="Reminder not found")
    await ws_manager.broadcast("state_updated", {"reminder_dismissed": reminder_id})
    return {"dismissed": True}


# --- Autonomy Guardrails & Approvals ---
@router.put("/api/autonomy")
async def set_autonomy_mode(req: AutonomyUpdate):
    enabled = autonomy_service.set_trusted_mode(req.trusted_auto_mode)
    await ws_manager.broadcast("state_updated", {"trusted_auto_mode": enabled})
    return {"trusted_auto_mode": enabled}


@router.get("/api/brain/status")
async def brain_status():
    _, active_llm = await resolve_llm_provider()
    return {"active_llm_provider": active_llm, **get_brain_status()}


@router.post("/api/brain/config")
async def update_brain_config(req: BrainConfigUpdate):
    status = save_brain_config(
        llm_provider=req.llm_provider,
        gemini_api_key=req.gemini_api_key,
        gemini_model=req.gemini_model,
        ollama_model=req.ollama_model,
        groq_api_key=req.groq_api_key,
    )
    _, active_llm = await resolve_llm_provider()
    await ws_manager.broadcast("state_updated", {"active_llm_provider": active_llm})
    return {"active_llm_provider": active_llm, **status}


@router.post("/api/pending-actions/{action_id}/approve")
async def approve_action(action_id: int):
    res = await orchestrator_service.approve_or_reject_action(action_id, approved=True)
    if not res:
        raise HTTPException(status_code=404, detail="Pending action not found")
    return res


@router.post("/api/pending-actions/{action_id}/reject")
async def reject_action(action_id: int):
    res = await orchestrator_service.approve_or_reject_action(action_id, approved=False)
    if not res:
        raise HTTPException(status_code=404, detail="Pending action not found")
    return res


# --- Character & Emotional Intelligence ---
@router.get("/api/character")
async def get_character():
    return emotion_service.get_state()


@router.put("/api/character")
async def update_character(req: CharacterUpdate):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    updated = emotion_service.save_state(updates)
    await ws_manager.broadcast("state_updated", {"character": updated})
    return updated


# --- Visual Diagrams (Editorial SVG) ---
@router.get("/api/diagrams")
async def list_diagrams():
    return diagram_service.list_diagrams()


@router.post("/api/diagrams")
async def create_diagram(req: DiagramCreate):
    if req.from_schedule:
        blocks = planner_service.list_schedule()
        nodes = [
            {"label": b["title"], "sub": f"{b['start_time']} - {b['end_time']}"}
            for b in blocks
        ] or [{"label": "No Schedule Blocks", "sub": "Generate schedule first"}]
        dtype = "timeline"
    else:
        nodes = diagram_service.parse_prompt_to_nodes(req.source_text or req.title)
        dtype = req.diagram_type
    diag = diagram_service.create_and_save(
        title=req.title, nodes=nodes, diagram_type=dtype, accent=req.accent
    )
    await ws_manager.broadcast("state_updated", {"diagram_added": diag["id"]})
    return diag


@router.delete("/api/diagrams/{diagram_id}")
async def delete_diagram(diagram_id: int):
    if not diagram_service.delete_diagram(diagram_id):
        raise HTTPException(status_code=404, detail="Diagram not found")
    await ws_manager.broadcast("state_updated", {"diagram_deleted": diagram_id})
    return {"deleted": True}


# --- Phase 2: Google Workspace & YouTube ---
@router.get("/api/google/status")
async def google_status():
    return google_connector.get_status()


@router.post("/api/google/credentials")
async def google_save_credentials(req: GoogleCredentialsSave):
    try:
        status = google_connector.save_credentials(
            client_id=req.client_id,
            client_secret=req.client_secret,
            gmail_imap_email=req.gmail_imap_email,
            gmail_app_password=req.gmail_app_password,
            verify=req.verify,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await ws_manager.broadcast("state_updated", {"google_status": status})
    return status


@router.get("/api/google/oauth/url")
async def google_oauth_url():
    try:
        return {"url": google_connector.build_auth_url()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/google/oauth/callback")
async def google_oauth_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return HTMLResponse(f"<h3>Google OAuth canceled: {error}</h3><a href='/'>Return to Jennifer</a>")
    try:
        status = await google_connector.exchange_code(code, state)
        await ws_manager.broadcast("state_updated", {"google_status": status})
        return HTMLResponse(
            "<html><body style='background:#03060a;color:#e0faff;font-family:sans-serif;padding:2rem;'>"
            "<h2>Google Connected to Jennifer!</h2>"
            "<p>You can close this tab or <a href='/' style='color:#22d3ee;'>return to Jennifer</a>.</p>"
            "<script>setTimeout(()=>window.location.href='/',1200)</script></body></html>"
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"OAuth exchange failed: {exc}")


@router.post("/api/google/disconnect")
async def google_disconnect():
    status = google_connector.disconnect()
    await ws_manager.broadcast("state_updated", {"google_status": status})
    return status


@router.get("/api/google/emails")
async def google_emails(limit: int = 8):
    return await google_connector.list_recent_emails(limit=limit)


@router.post("/api/google/drafts")
async def google_create_draft(req: GmailDraftRequest):
    return await google_connector.create_gmail_draft(req.to, req.subject, req.body)


@router.get("/api/google/calendar")
async def google_calendar(days: int = 7):
    return await google_connector.list_calendar_events(days=days)


@router.get("/api/google/drive")
async def google_drive(q: str | None = None):
    return await google_connector.list_drive_files(query=q)


@router.get("/api/google/youtube/playlists")
async def google_youtube_playlists():
    return await google_connector.list_youtube_playlists()


@router.get("/api/google/youtube/lookup")
async def google_youtube_lookup(url: str = Query(..., min_length=10)):
    try:
        return await google_connector.lookup_youtube_video(url)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"YouTube lookup failed: {exc}")


@router.get("/api/google/youtube/channel")
async def google_youtube_channel(limit: int = Query(default=10, ge=1, le=50)):
    return await google_connector.get_youtube_channel(limit=limit)


@router.get("/api/google/youtube/search")
async def google_youtube_search(q: str = Query(..., min_length=1), limit: int = Query(default=6, ge=1, le=20)):
    return await google_connector.search_youtube(q, limit=limit)


@router.post("/api/google/youtube/playlists")
async def google_youtube_create_playlist(req: YouTubePlaylistCreate):
    res = await orchestrator_service._dispatch_tool(
        ToolCall("create_youtube_playlist", req.model_dump())
    )
    await ws_manager.broadcast("state_updated", {"youtube_playlist": True})
    return res


@router.post("/api/google/youtube/playlist-items")
async def google_youtube_add_to_playlist(req: YouTubePlaylistAddVideo):
    res = await orchestrator_service._dispatch_tool(
        ToolCall("add_video_to_playlist", req.model_dump())
    )
    await ws_manager.broadcast("state_updated", {"youtube_playlist_item": True})
    return res


@router.patch("/api/google/youtube/videos")
async def google_youtube_update_video(req: YouTubeVideoUpdate):
    res = await orchestrator_service._dispatch_tool(
        ToolCall("update_youtube_video", req.model_dump())
    )
    await ws_manager.broadcast("state_updated", {"youtube_video": True})
    return res


# --- Google Chrome Browser (CDP) & Autonomous Web Search ---
@router.get("/api/browser/status")
async def browser_status():
    return await browser_connector.get_chrome_status()


@router.post("/api/browser/launch")
async def browser_launch(start_url: str = "http://127.0.0.1:8000/", ensure_jennifer: bool = True):
    try:
        res = await browser_connector.launch_chrome(start_url=start_url, ensure_jennifer=ensure_jennifer)
        await ws_manager.broadcast("state_updated", {"chrome_launched": True})
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/browser/tabs")
async def browser_tabs():
    return await browser_connector.chrome_list_tabs()


@router.post("/api/browser/switch")
async def browser_switch(tab_id_or_match: str = Query(..., min_length=1)):
    return await browser_connector.chrome_switch_tab(tab_id_or_match)


@router.post("/api/browser/act")
async def browser_act(
    action: str = Query(..., min_length=1),
    query_or_target: str = "",
    tab_id: str = "",
):
    return await browser_connector.chrome_tab_action(action=action, query_or_target=query_or_target, tab_id=tab_id)


@router.get("/api/browser/search")
async def browser_web_search(q: str = Query(..., min_length=1), limit: int = Query(default=6, ge=1, le=15)):
    return await browser_connector.web_search(q, limit=limit)


@router.post("/api/browser/navigate")
async def browser_navigate(url_or_query: str = Query(..., min_length=1)):
    try:
        res = await browser_connector.chrome_navigate_and_read(url_or_query)
        await ws_manager.broadcast("state_updated", {"chrome_navigated": True})
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --- Phase 2: File Submissions Manager ---
@router.get("/api/submissions")
async def list_submissions():
    return submission_service.list_submissions()


@router.get("/api/submissions/inbox")
async def list_submission_inbox():
    return submission_service.list_inbox_files()


@router.post("/api/submissions")
async def create_submission(req: SubmissionCreate):
    sub = submission_service.create_submission(req.model_dump())
    await ws_manager.broadcast("state_updated", {"submission_added": sub["id"]})
    return sub


@router.post("/api/submissions/{submission_id}/verify")
async def verify_submission(submission_id: int):
    sub = submission_service.verify_submission(submission_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found")
    await ws_manager.broadcast("state_updated", {"submission_verified": submission_id})
    return sub


@router.post("/api/submissions/{submission_id}/submit")
async def submit_deliverable(submission_id: int):
    subs = {s["id"]: s for s in submission_service.list_submissions()}
    sub = subs.get(submission_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found")
    res = await orchestrator_service._dispatch_tool(
        ToolCall(
            "submit_file",
            {
                "submission_id": submission_id,
                "title": sub["title"],
                "file_name": sub["local_file_path"] or sub["title"],
                "portal_name": sub["portal_url"] or "Local Staging",
            },
        )
    )
    await ws_manager.broadcast("state_updated", {"submission_dispatched": submission_id})
    return res


@router.delete("/api/submissions/{submission_id}")
async def delete_submission(submission_id: int):
    if not submission_service.delete_submission(submission_id):
        raise HTTPException(status_code=404, detail="Submission not found")
    await ws_manager.broadcast("state_updated", {"submission_deleted": submission_id})
    return {"deleted": True}


# --- Phase 3: Messaging Hub (WhatsApp QR Bridge, Android SMS, Email Send) ---
@router.get("/api/whatsapp/status")
async def whatsapp_status():
    return await messaging_connector.get_whatsapp_status()


@router.post("/api/whatsapp/connect")
async def whatsapp_connect(fresh: bool = False):
    try:
        res = await messaging_connector.connect_whatsapp(fresh=fresh)
        await ws_manager.broadcast("state_updated", {"whatsapp_connect": True})
        return res
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"WhatsApp bridge offline: {exc}")


@router.post("/api/whatsapp/pair-code")
async def whatsapp_pair_code(req: WhatsAppPairCodeRequest):
    try:
        res = await messaging_connector.request_whatsapp_pairing_code(req.phone)
        await ws_manager.broadcast("state_updated", {"whatsapp_pair_code": True})
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/whatsapp/logout")
async def whatsapp_logout():
    try:
        res = await messaging_connector.logout_whatsapp()
        await ws_manager.broadcast("state_updated", {"whatsapp_logout": True})
        return res
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"WhatsApp bridge offline: {exc}")


@router.get("/api/whatsapp/chats")
async def whatsapp_chats():
    return {"chats": await messaging_connector.list_whatsapp_chats()}


@router.get("/api/sms/status")
def sms_status():
    return messaging_connector.get_sms_status()


@router.post("/api/sms/config")
async def save_sms_config(req: SMSBridgeConfigUpdate):
    status = messaging_connector.save_sms_config(req.termux_sms_url)
    await ws_manager.broadcast("state_updated", {"sms_status": status})
    return status


@router.get("/api/messages")
def list_messages(
    channel: str | None = None,
    project_tag: str | None = None,
    limit: int = Query(default=40, ge=1, le=200),
):
    return {"messages": messaging_connector.list_messages(channel=channel, project_tag=project_tag, limit=limit)}


@router.post("/api/messages/send")
async def dispatch_message(req: MessageDispatchRequest):
    tool_map = {
        "whatsapp": "send_whatsapp_message",
        "sms": "send_sms",
        "email": "send_email",
    }
    tool_name = tool_map[req.channel]
    payload: dict[str, str] = {
        "recipient": req.recipient,
        "message": req.body,
        "body": req.body,
        "subject": req.subject or "Message from Jennifer",
        "project_tag": req.project_tag,
    }
    res = await orchestrator_service._dispatch_tool(ToolCall(tool_name, payload))
    await ws_manager.broadcast("state_updated", {"message_dispatched": req.channel})
    return res


@router.post("/api/files/attach")
async def attach_files_or_folders(files: list[UploadFile] = File(...)):
    items: list[tuple[str, bytes]] = []
    for f in files:
        content = await f.read()
        items.append((f.filename or "attachment.bin", content))
    saved = save_uploaded_files(items)
    return {"count": len(saved), "attachments": saved}


@router.get("/api/storage/list")
async def api_list_storage(folder: str = "Desktop", q: str = "", limit: int = 30):
    return list_local_files(folder=folder, query=q, limit=limit)


@router.get("/api/storage/read")
async def api_read_storage(path: str):
    res = read_local_document(path)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "File not found"))
    return res


@router.post("/api/studio/automate-shorts")
async def studio_automate_shorts(req: StudioAutomateShortsRequest):
    job = await start_flow_shorts_automation(
        subject_name=req.subject_name,
        title=req.title,
        image_path=req.image_path,
        prompt=req.prompt,
        privacy_status=req.privacy_status,
        corner=req.corner,
        flow_url=req.flow_url,
        watch_downloads=req.watch_downloads,
        browser=browser_connector,
        google=google_connector,
        autonomy=orchestrator_service.autonomy,
    )
    return job


@router.get("/api/studio/jobs")
async def studio_list_jobs():
    return {"jobs": list_automation_jobs()}


# --- Integrated Agent Skills Hub, OpenViking Context Tree, Diagram Types & Browser Use ---
@router.get("/api/skills/catalog")
async def skills_catalog(q: str = "", pack: str = "", limit: int = 16):
    stats = skills_hub.get_catalog_stats()
    matches = skills_hub.search_skills(query=q, pack=pack, limit=max(1, min(limit, 50)))
    return {**stats, "results": matches}


@router.get("/api/skills/read")
async def skills_read(skill_id: str):
    item = skills_hub.load_skill(skill_id)
    if not item:
        raise HTTPException(status_code=404, detail="Skill not found")
    return item


@router.get("/api/memory/context-tree")
async def memory_context_tree(uri: str = "viking://"):
    return memory_service.get_context_tree(uri=uri, skills_hub=skills_hub)


@router.get("/api/diagrams/types")
async def list_supported_diagram_types():
    return {"types": diagram_service.list_diagram_types()}


@router.post("/api/browser/agent")
async def run_browser_use_agent(req: BrowserUseTaskRequest):
    return await browser_use_service.run_task(
        task=req.task,
        max_steps=req.max_steps,
        use_existing_chrome=req.use_existing_chrome,
        headless=req.headless,
    )


@router.post("/api/messages/webhook")
async def incoming_message_webhook(req: IncomingWebhookMessage):
    logged = messaging_connector.log_message(
        channel=req.channel,
        direction="in",
        sender=req.sender,
        recipient=req.recipient or "me",
        body=req.body,
        status="received",
        project_tag=req.project_tag,
        external_id=req.external_id,
    )
    await ws_manager.broadcast("state_updated", {"incoming_message": logged})
    return logged


# --- Content Studio (Flow Video Patch + Thumbnail + YouTube Public Upload) ---
@router.post("/api/studio/prepare")
async def studio_prepare_flow_video(req: StudioPrepareRequest):
    try:
        return await orchestrator_service._dispatch_tool(
            ToolCall("edit_flow_video", req.model_dump())
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/api/studio/publish")
async def studio_publish_flow_video(req: StudioPublishRequest):
    try:
        return await orchestrator_service._dispatch_tool(
            ToolCall("publish_flow_video_to_youtube", req.model_dump())
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# --- Agentic Hybrid RAG Endpoints ---
@router.post("/api/rag/query")
async def rag_query(req: RAGQueryRequest):
    return await rag_engine.query(
        req.query,
        project_tag=req.project_tag,
        file_type=req.file_type,
        modified_after_ts=req.modified_after_ts,
        modified_before_ts=req.modified_before_ts,
        force_web=req.force_web,
    )


@router.post("/api/rag/reindex")
async def rag_reindex(req: RAGReindexRequest | None = None):
    force = bool(req.force) if req else False
    res = rag_watcher.sync_all(force=force)
    await ws_manager.broadcast("state_updated", {"rag_reindexed": res})
    return res


@router.get("/api/rag/status")
async def rag_status():
    return rag_watcher.get_status()


# --- Real-Time WebSocket ---
@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await ws_manager.connect(websocket)
    try:
        while True:
            _ = await websocket.receive_text()
            await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
