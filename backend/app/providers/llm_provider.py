import asyncio
from dataclasses import dataclass, field
import json
import re
import time
from typing import Any
import httpx

from app.core.config import get_settings
from app.core.database import get_conn, utc_now_iso


_OLLAMA_CACHE: dict[str, Any] = {"checked_at": 0.0, "available": False}
_GEMINI_COOLDOWN: dict[str, Any] = {"until": 0.0, "reason": ""}


def mark_gemini_rate_limited(seconds: float = 120.0, reason: str = "quota_limit") -> None:
    _GEMINI_COOLDOWN["until"] = time.monotonic() + seconds
    _GEMINI_COOLDOWN["reason"] = reason


def clear_gemini_cooldown() -> None:
    _GEMINI_COOLDOWN["until"] = 0.0
    _GEMINI_COOLDOWN["reason"] = ""


def gemini_cooldown_remaining() -> int:
    rem = _GEMINI_COOLDOWN["until"] - time.monotonic()
    return max(0, int(rem))


def get_stored_brain_config() -> dict[str, Any]:
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT value_json FROM user_profile WHERE key = 'brain_config'"
            ).fetchone()
        if row:
            return json.loads(row["value_json"])
    except Exception:
        pass
    return {}


def save_brain_config(
    llm_provider: str = "auto",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.5-flash-lite",
    ollama_model: str = "qwen2.5:7b",
    groq_api_key: str = "",
) -> dict[str, Any]:
    existing = get_stored_brain_config()
    cfg = {
        "llm_provider": llm_provider,
        "gemini_api_key": gemini_api_key.strip() or existing.get("gemini_api_key", ""),
        "gemini_model": gemini_model.strip() or "gemini-3.5-flash-lite",
        "ollama_model": ollama_model.strip() or "qwen2.5:7b",
        "groq_api_key": groq_api_key.strip() or existing.get("groq_api_key", ""),
    }
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO user_profile (key, value_json, updated_at) VALUES ('brain_config', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
            """,
            (json.dumps(cfg), utc_now_iso()),
        )
    clear_gemini_cooldown()
    return get_brain_status()


def get_brain_status() -> dict[str, Any]:
    settings = get_settings()
    stored = get_stored_brain_config()
    effective_key = (stored.get("gemini_api_key") or settings.gemini_api_key).strip()
    effective_groq = (stored.get("groq_api_key") or settings.groq_api_key).strip()
    return {
        "llm_provider": stored.get("llm_provider") or settings.llm_provider,
        "gemini_configured": bool(effective_key),
        "groq_configured": bool(effective_groq),
        "gemini_model": stored.get("gemini_model") or settings.gemini_model,
        "ollama_model": stored.get("ollama_model") or settings.ollama_model,
        "ollama_available": bool(_OLLAMA_CACHE.get("available")),
        "gemini_cooldown_seconds": gemini_cooldown_remaining(),
        "gemini_cooldown_reason": _GEMINI_COOLDOWN.get("reason", ""),
    }


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    provider: str = "local"


class GeminiProvider:
    """Google Gemini API provider (supports free-tier Google AI Studio API keys)."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, api_key: str, model: str, embed_model: str):
        self.api_key = api_key
        self.model = model
        self.embed_model = embed_model

    async def generate(
        self,
        system_prompt: str,
        user_message: str,
        tools: list[dict[str, Any]],
        history: list[dict[str, str]] | None = None,
    ) -> LLMResponse:
        contents: list[dict[str, Any]] = []
        for item in (history or [])[-8:]:
            role = "model" if item["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": item["content"]}]})
        contents.append({"role": "user", "parts": [{"text": user_message}]})

        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.3},
        }
        if tools:
            payload["tools"] = [{"function_declarations": tools}]

        url = f"{self.BASE_URL}/models/{self.model}:generateContent"
        data: dict[str, Any] = {}
        async with httpx.AsyncClient(timeout=30.0) as client:
            for attempt in range(2):
                resp = await client.post(url, params={"key": self.api_key}, json=payload)
                if resp.status_code in (429, 503) and attempt == 0:
                    await asyncio.sleep(1.2)
                    continue
                resp.raise_for_status()
                data = resp.json()
                break

        candidates = data.get("candidates") or []
        if not candidates:
            return LLMResponse(text="I could not generate a response right now.", provider="gemini")

        parts = candidates[0].get("content", {}).get("parts", [])
        text_chunks: list[str] = []
        tool_calls: list[ToolCall] = []
        for part in parts:
            if "text" in part:
                text_chunks.append(part["text"])
            if "functionCall" in part:
                fc = part["functionCall"]
                tool_calls.append(
                    ToolCall(name=fc.get("name", ""), arguments=fc.get("args") or {})
                )
        return LLMResponse(
            text="\n".join(text_chunks).strip(),
            tool_calls=tool_calls,
            provider="gemini",
        )

    async def embed(self, text: str) -> list[float]:
        url = f"{self.BASE_URL}/models/{self.embed_model}:embedContent"
        payload = {"content": {"parts": [{"text": text}]}}
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, params={"key": self.api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
        return data.get("embedding", {}).get("values", [])

    async def transcribe_audio(self, audio_base64: str, mime_type: str = "audio/webm", wake_hint: bool = False) -> str:
        """Transcribe short spoken audio clip using Gemini multimodal input."""
        clean_mime = (mime_type or "audio/webm").split(";")[0].strip() or "audio/webm"
        url = f"{self.BASE_URL}/models/{self.model}:generateContent"
        prompt = (
            "Transcribe the user's spoken words verbatim in English. "
            "Output ONLY the plain English transcript text with no quotes or commentary. "
            "If the clip is silent, background music, noise, or unintelligible mumbles, output an empty string."
        )
        if wake_hint:
            prompt += " Note: the speaker may start with 'Hey Jen' or 'Jennifer' followed by a command."
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        {"inlineData": {"mimeType": clean_mime, "data": audio_base64}},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0},
        }
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(url, params={"key": self.api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return ""
        parts = candidates[0].get("content", {}).get("parts", [])
        return " ".join(p.get("text", "") for p in parts if "text" in p).strip()


class OllamaProvider:
    """Local Ollama provider for zero-key offline inference."""

    def __init__(self, base_url: str, model: str):
        self.base_url = base_url.rstrip("/")
        self.model = model

    async def is_available(self) -> bool:
        now = time.monotonic()
        if now - _OLLAMA_CACHE["checked_at"] < 30.0:
            return bool(_OLLAMA_CACHE["available"])
        try:
            async with httpx.AsyncClient(timeout=0.8) as client:
                r = await client.get(f"{self.base_url}/api/tags")
                ok = r.status_code == 200
                if ok:
                    models = [m.get("name", "") for m in r.json().get("models", [])]
                    _OLLAMA_CACHE["models"] = models
                    if models and self.model not in models:
                        # Prefer fast non-thinking instruct models if available
                        preferred = next(
                            (m for m in models if "instruct" in m or "qwen2.5" in m or "llama3" in m),
                            models[0],
                        )
                        self.model = preferred
                    ok = len(models) > 0
        except Exception:
            ok = False
        _OLLAMA_CACHE["checked_at"] = now
        _OLLAMA_CACHE["available"] = ok
        return ok

    async def generate(
        self,
        system_prompt: str,
        user_message: str,
        tools: list[dict[str, Any]],
        history: list[dict[str, str]] | None = None,
    ) -> LLMResponse:
        messages = [{"role": "system", "content": system_prompt}]
        for item in (history or [])[-6:]:
            messages.append({"role": item["role"], "content": item["content"]})
        messages.append({"role": "user", "content": user_message})

        def _norm_schema(node: Any) -> Any:
            if isinstance(node, dict):
                return {
                    k: (v.lower() if k == "type" and isinstance(v, str) else _norm_schema(v))
                    for k, v in node.items()
                }
            if isinstance(node, list):
                return [_norm_schema(item) for item in node]
            return node

        ollama_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": _norm_schema(t["parameters"]),
                },
            }
            for t in tools
        ]
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": False,
            "keep_alive": "15m",
            "options": {"num_predict": 260},
        }
        if ollama_tools:
            payload["tools"] = ollama_tools

        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()

        msg = data.get("message", {})
        raw_text = (msg.get("content") or "").strip()
        raw_text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
        if re.match(r"^(?:okay|let's see|looking at|first,? i need to|the user wants)\b", raw_text, re.I) and any(
            k in raw_text.lower() for k in ("available functions", "tools provided", "function called", "parameters for")
        ):
            raw_text = "I can't do that directly with my current tools, babe—tell me what you'd like me to open, search, or run."
        tool_calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                args = json.loads(args)
            tool_calls.append(ToolCall(name=fn.get("name", ""), arguments=args))
        return LLMResponse(
            text=raw_text,
            tool_calls=tool_calls,
            provider="ollama",
        )


class LocalRuleProvider:
    """Zero-dependency offline command parser so Ultron works immediately without any key."""

    async def generate(
        self,
        system_prompt: str,
        user_message: str,
        tools: list[dict[str, Any]],
        history: list[dict[str, str]] | None = None,
    ) -> LLMResponse:
        text = user_message.strip()
        lower = text.lower()
        calls: list[ToolCall] = []

        if lower.startswith(("remember ", "note that ", "save memory ")):
            content = re.sub(r"^(remember|note that|save memory)\s+", "", text, flags=re.I).strip()
            calls.append(ToolCall("add_memory", {"content": content, "category": "personal", "importance": 4}))
        elif "checklist" in lower:
            calls.append(ToolCall("generate_daily_checklist", {}))
        elif "schedule" in lower or "time block" in lower or "plan my day" in lower:
            energy = "low" if "tired" in lower or "low energy" in lower else "high"
            calls.append(ToolCall("generate_schedule", {"energy_level": energy}))
        elif lower.startswith(("add task ", "task:", "todo ")):
            title = re.sub(r"^(add task|task:|todo)\s+", "", text, flags=re.I).strip()
            calls.append(ToolCall("create_task", {"title": title, "is_daily_checklist": True, "priority": 4}))
        elif lower.startswith(("remind me ", "reminder ")):
            title = re.sub(r"^(remind me to|remind me|reminder)\s+", "", text, flags=re.I).strip()
            calls.append(ToolCall("create_reminder", {"title": title, "minutes_from_now": 30}))
        elif "whatsapp" in lower and any(
            k in lower for k in ("read", "check", "inbox", "what", "show", "recent", "from ", "messaged")
        ) and not lower.startswith("send "):
            calls.append(ToolCall("read_whatsapp_messages", {"query": "", "limit": 10}))
        elif "whatsapp" in lower:
            calls.append(
                ToolCall(
                    "send_whatsapp_message",
                    {"recipient": "Project Group", "message": text},
                )
            )
        elif "sms" in lower or "text " in lower:
            calls.append(
                ToolCall("send_sms", {"recipient": "Primary Contact", "message": text})
            )
        elif "exam" in lower and ("add" in lower or "new" in lower):
            calls.append(
                ToolCall(
                    "add_exam",
                    {"course": "General", "title": text, "days_from_now": 7},
                )
            )
        elif any(k in lower for k in ("diagram", "flowchart", "timeline", "visualize")):
            dtype = "timeline" if "timeline" in lower else "flowchart"
            calls.append(
                ToolCall(
                    "generate_diagram",
                    {"title": text[:48], "diagram_type": dtype, "source_text": text},
                )
            )
        elif "send email" in lower or "email to " in lower:
            calls.append(
                ToolCall(
                    "send_email",
                    {"recipient": "Primary Contact", "subject": "Message from Jennifer", "body": text},
                )
            )
        elif any(k in lower for k in ("email", "gmail", "inbox")):
            calls.append(ToolCall("read_emails", {"limit": 5}))
        elif "calendar" in lower:
            calls.append(ToolCall("sync_calendar", {"days": 7}))
        elif "drive" in lower:
            calls.append(ToolCall("list_drive_files", {}))
        elif any(k in lower for k in ("stop music", "stop the music", "stop song", "stop playing", "pause music", "pause the music", "pause song", "close youtube")):
            act = "stop" if "stop" in lower else ("close" if "close" in lower else "pause")
            calls.append(ToolCall("chrome_tab_action", {"action": act}))
        elif "full screen" in lower or "fullscreen" in lower:
            calls.append(ToolCall("chrome_tab_action", {"action": "fullscreen"}))
        elif re.search(r"\blike\s+(?:it|this|the\s+video|video)\b", lower):
            calls.append(ToolCall("chrome_tab_action", {"action": "like"}))
        elif "subscribe" in lower:
            calls.append(ToolCall("chrome_tab_action", {"action": "subscribe"}))
        elif "skip ad" in lower:
            calls.append(ToolCall("chrome_tab_action", {"action": "skip_ad"}))
        elif any(k in lower for k in ("scroll down", "scroll up")):
            calls.append(ToolCall("chrome_tab_action", {"action": "scroll", "query_or_target": "up" if "up" in lower else "down"}))
        elif any(k in lower for k in ("flow", "floe", "9:16", "watermark")) and any(k in lower for k in ("video", "short", "shorts", "asmr", "post", "publish")):
            privacy = "public" if "public" in lower else ("unlisted" if "unlisted" in lower else "private")
            calls.append(ToolCall("automate_flow_to_youtube_shorts", {"subject_name": text[:40], "privacy_status": privacy}))
        elif "youtube" in lower and "channel" in lower:
            calls.append(ToolCall("get_youtube_channel", {"limit": 10}))
        elif "youtube" in lower:
            calls.append(ToolCall("lookup_youtube", {"query_or_url": text}))
        elif lower.startswith(("open chrome", "open browser", "open google")):
            q = re.sub(r"^(open chrome|open browser|open google)\s*", "", text, flags=re.I).strip()
            calls.append(ToolCall("open_in_chrome", {"url_or_query": q or "https://www.google.com"}))
        elif any(k in lower for k in ("search google", "search web", "search on google", "google ", "look up ")):
            q = re.sub(r"^(search google for|search web for|search on google|search google|google|look up)\s*", "", text, flags=re.I).strip()
            calls.append(ToolCall("web_search", {"query": q or text, "limit": 6}))
        elif "submit" in lower and ("file" in lower or "assignment" in lower or "lab" in lower):
            calls.append(ToolCall("submit_file", {"file_name": text, "portal_name": "Course Portal"}))
        elif any(k in lower for k in ("what do you remember", "recall", "find memory", "search memory")):
            calls.append(ToolCall("search_memory", {"query": text}))

        return LLMResponse(
            text="",
            tool_calls=calls,
            provider="local-rules",
        )


async def resolve_llm_provider() -> tuple[Any, str]:
    settings = get_settings()
    stored = get_stored_brain_config()
    choice = (stored.get("llm_provider") or settings.llm_provider).lower()
    gemini_key = (stored.get("gemini_api_key") or settings.gemini_api_key).strip()
    gemini_model = stored.get("gemini_model") or settings.gemini_model
    ollama_model = stored.get("ollama_model") or settings.ollama_model

    if choice in ("auto", "gemini") and gemini_key and gemini_cooldown_remaining() == 0:
        return (
            GeminiProvider(
                gemini_key,
                gemini_model,
                settings.gemini_embed_model,
            ),
            "gemini",
        )

    if choice in ("auto", "ollama"):
        ollama = OllamaProvider(settings.ollama_base_url, ollama_model)
        if await ollama.is_available():
            return ollama, "ollama"

    return LocalRuleProvider(), "local-rules"


async def resolve_failover_provider() -> tuple[Any, str]:
    """Failover chain when Gemini hits rate/quota limits: Ollama first, then LocalRuleProvider."""
    settings = get_settings()
    stored = get_stored_brain_config()
    ollama_model = stored.get("ollama_model") or settings.ollama_model
    ollama = OllamaProvider(settings.ollama_base_url, ollama_model)
    _OLLAMA_CACHE["checked_at"] = 0.0  # force fresh check during failover
    if await ollama.is_available():
        return ollama, "ollama"
    return LocalRuleProvider(), "local-rules"
