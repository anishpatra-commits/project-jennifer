from typing import Any, Literal
from pydantic import BaseModel, Field


class MemoryCreate(BaseModel):
    category: str = "general"
    content: str = Field(..., min_length=1)
    importance: int = Field(default=3, ge=1, le=5)
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryOut(BaseModel):
    id: int
    category: str
    content: str
    importance: int
    metadata: dict[str, Any]
    created_at: str
    score: float | None = None


class ContactCreate(BaseModel):
    name: str = Field(..., min_length=1)
    relation: str = ""
    email: str = ""
    phone: str = ""
    whatsapp_id: str = ""
    notes: str = ""


class ProjectCreate(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = ""
    status: Literal["active", "paused", "completed"] = "active"
    deadline: str | None = None
    workspace_link: str = ""


class ExamCreate(BaseModel):
    course: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    exam_date: str = Field(..., min_length=1)
    location: str = ""
    syllabus_notes: str = ""
    prep_progress: int = Field(default=0, ge=0, le=100)


class ExamUpdate(BaseModel):
    prep_progress: int = Field(..., ge=0, le=100)


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1)
    category: str = "general"
    project_id: int | None = None
    priority: int = Field(default=3, ge=1, le=5)
    estimated_minutes: int = Field(default=45, ge=5, le=480)
    due_date: str | None = None
    is_daily_checklist: bool = False
    checklist_date: str | None = None


class TaskStatusUpdate(BaseModel):
    status: Literal["pending", "in_progress", "completed"]


class ScheduleBlockCreate(BaseModel):
    block_date: str
    start_time: str
    end_time: str
    title: str
    block_type: str = "focus"
    task_id: int | None = None
    energy_level: Literal["high", "medium", "low"] = "medium"


class ScheduleGenerateRequest(BaseModel):
    target_date: str | None = None
    energy_level: Literal["high", "medium", "low"] = "high"


class ReminderCreate(BaseModel):
    title: str = Field(..., min_length=1)
    message: str = ""
    remind_at: str = Field(..., min_length=1)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"


class CommandRequest(BaseModel):
    message: str = Field(..., min_length=1)
    source: Literal["text", "voice"] = "text"
    attachments: list[dict[str, Any]] = Field(default_factory=list)


class AutonomyUpdate(BaseModel):
    trusted_auto_mode: bool


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    voice: str | None = None


class ProfileUpdate(BaseModel):
    values: dict[str, Any]


class CharacterUpdate(BaseModel):
    clinginess: int | None = Field(default=None, ge=0, le=100)
    possessiveness: int | None = Field(default=None, ge=0, le=100)
    empathy: int | None = Field(default=None, ge=0, le=100)
    affection: int | None = Field(default=None, ge=0, le=100)
    mood: str | None = None


class DiagramCreate(BaseModel):
    title: str = Field(..., min_length=1)
    diagram_type: Literal["flowchart", "timeline", "architecture", "layers", "sequence", "state"] = "flowchart"
    accent: Literal["cyan", "emerald", "rose", "editorial"] = "cyan"
    source_text: str = ""
    from_schedule: bool = False


class GoogleCredentialsSave(BaseModel):
    client_id: str = ""
    client_secret: str = ""
    gmail_imap_email: str = ""
    gmail_app_password: str = ""
    verify: bool = False


class GmailDraftRequest(BaseModel):
    to: str = Field(..., min_length=3)
    subject: str = Field(..., min_length=1)
    body: str = Field(..., min_length=1)


class SubmissionCreate(BaseModel):
    title: str = Field(..., min_length=1)
    course: str = "General"
    portal_url: str = ""
    required_format: str = ".pdf"
    naming_pattern: str = ""
    deadline: str | None = None
    local_file_path: str = ""


class BrainConfigUpdate(BaseModel):
    llm_provider: Literal["auto", "gemini", "ollama", "local"] = "auto"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    ollama_model: str = "qwen3:4b"
    groq_api_key: str = ""


class MessageDispatchRequest(BaseModel):
    channel: Literal["whatsapp", "sms", "email"]
    recipient: str = Field(..., min_length=1)
    subject: str = ""
    body: str = Field(..., min_length=1)
    project_tag: str = ""


class IncomingWebhookMessage(BaseModel):
    channel: Literal["whatsapp", "sms"] = "whatsapp"
    sender: str
    recipient: str = "me"
    body: str
    project_tag: str = ""
    external_id: str = ""


class WhatsAppPairCodeRequest(BaseModel):
    phone: str = Field(..., min_length=6, max_length=30)


class SMSBridgeConfigUpdate(BaseModel):
    termux_sms_url: str = ""


class YouTubePlaylistCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=150)
    description: str = ""
    privacy_status: Literal["private", "unlisted", "public"] = "private"


class YouTubePlaylistAddVideo(BaseModel):
    playlist_id: str = Field(..., min_length=2)
    video_id_or_url: str = Field(..., min_length=5)


class YouTubeVideoUpdate(BaseModel):
    video_id_or_url: str = Field(..., min_length=5)
    title: str = ""
    description: str = ""
    tags: list[str] | None = None
    privacy_status: str = ""


class VoiceAudioCommandRequest(BaseModel):
    audio_base64: str = Field(..., min_length=16)
    mime_type: str = "audio/webm"
    require_wake_word: bool = False
    armed: bool = False


class StudioPrepareRequest(BaseModel):
    video_path: str = ""
    corner: str = "bottom-right"
    title_text: str = ""
    thumbnail_path: str = ""


class StudioPublishRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)
    description: str = ""
    video_path: str = ""
    thumbnail_path: str = ""
    corner: str = "bottom-right"
    tags: list[str] | None = None
    privacy_status: Literal["public", "unlisted", "private"] = "public"


class StudioAutomateShortsRequest(BaseModel):
    subject_name: str = Field(..., min_length=1, max_length=100)
    title: str = ""
    image_path: str = ""
    prompt: str = ""
    privacy_status: Literal["public", "unlisted", "private"] = "private"
    corner: str = "bottom-right"
    flow_url: str = "https://flow.google.com/shared/tool/2d5b9349-98f0-439e-8ccf-9ce90948b937"
    watch_downloads: bool = True


class BrowserUseTaskRequest(BaseModel):
    task: str = Field(..., min_length=3, max_length=1000)
    max_steps: int = 12
    use_existing_chrome: bool = True
    headless: bool = False


class RAGQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    project_tag: str | None = None
    file_type: str | None = None
    modified_after_ts: float | None = None
    modified_before_ts: float | None = None
    force_web: bool = False


class RAGReindexRequest(BaseModel):
    force: bool = False
