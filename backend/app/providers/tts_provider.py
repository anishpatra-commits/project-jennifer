from collections import OrderedDict
import io
import re
from typing import AsyncIterator
import edge_tts
import httpx

from app.core.config import get_settings


def _clean_tts_text(text: str) -> str:
    """Strips URLs, markdown symbols, and emojis so edge-tts reads only clean natural speech."""
    t = re.sub(r"https?://\S+|www\.\S+", "", text or "")
    t = re.sub(r"[*_`#]", "", t)
    t = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf]", "", t)
    return re.sub(r"\s+", " ", t).strip()


_TTS_CACHE: OrderedDict[tuple[str, str, str, str], bytes] = OrderedDict()
_TTS_CACHE_MAX = 40

VOICE_PRESET_TUNING: dict[str, tuple[str, str]] = {
    "en-US-AnaNeural": ("-2%", "+2Hz"),
    "en-US-AvaNeural": ("-2%", "+10Hz"),
    "en-US-EmmaNeural": ("-1%", "+8Hz"),
    "en-US-JennyNeural": ("-2%", "+8Hz"),
}


def _resolve_voice_params(voice_override: str | None) -> tuple[str, str, str]:
    settings = get_settings()
    voice = voice_override or settings.edge_tts_voice
    if voice in VOICE_PRESET_TUNING:
        rate, pitch = VOICE_PRESET_TUNING[voice]
    else:
        rate, pitch = settings.edge_tts_rate, settings.edge_tts_pitch
    return voice, rate, pitch


def _cache_get(key: tuple[str, str, str, str]) -> bytes | None:
    if key in _TTS_CACHE:
        _TTS_CACHE.move_to_end(key)
        return _TTS_CACHE[key]
    return None


def _cache_put(key: tuple[str, str, str, str], data: bytes) -> None:
    if not data:
        return
    _TTS_CACHE[key] = data
    _TTS_CACHE.move_to_end(key)
    while len(_TTS_CACHE) > _TTS_CACHE_MAX:
        _TTS_CACHE.popitem(last=False)


async def synthesize_speech(text: str, voice_override: str | None = None) -> tuple[bytes, str, str]:
    """
    Synthesizes soft, youthful female speech using free edge-tts by default
    (cached in-memory for instant replay), or ElevenLabs if explicitly configured in .env.
    """
    settings = get_settings()
    provider = settings.tts_provider.lower()

    if provider == "elevenlabs" and settings.elevenlabs_api_key.strip() and settings.elevenlabs_voice_id.strip():
        voice_id = voice_override or settings.elevenlabs_voice_id.strip()
        cache_key = ("elevenlabs", voice_id, "", text)
        cached = _cache_get(cache_key)
        if cached:
            return cached, "audio/mpeg", "elevenlabs-cache"
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
        headers = {
            "xi-api-key": settings.elevenlabs_api_key.strip(),
            "Content-Type": "application/json",
        }
        payload = {"text": text, "model_id": "eleven_multilingual_v2"}
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            _cache_put(cache_key, resp.content)
            return resp.content, "audio/mpeg", "elevenlabs"

    voice, rate, pitch = _resolve_voice_params(voice_override)
    spoken = _clean_tts_text(text) or "Hey love."
    cache_key = (voice, rate, pitch, spoken)
    cached = _cache_get(cache_key)
    if cached:
        return cached, "audio/mpeg", "edge-tts-cache"

    communicate = edge_tts.Communicate(spoken, voice, rate=rate, pitch=pitch)
    buf = io.BytesIO()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            buf.write(chunk["data"])
    audio_bytes = buf.getvalue()
    _cache_put(cache_key, audio_bytes)
    return audio_bytes, "audio/mpeg", "edge-tts"


async def stream_speech(text: str, voice_override: str | None = None) -> AsyncIterator[bytes]:
    """Streams MP3 audio chunks immediately as they arrive from edge-tts (or cache)."""
    settings = get_settings()
    voice, rate, pitch = _resolve_voice_params(voice_override)
    spoken = _clean_tts_text(text) or "Hey love."
    cache_key = (voice, rate, pitch, spoken)

    cached = _cache_get(cache_key)
    if cached:
        yield cached
        return

    if settings.tts_provider.lower() == "elevenlabs" and settings.elevenlabs_api_key.strip() and settings.elevenlabs_voice_id.strip():
        audio_bytes, _, _ = await synthesize_speech(spoken, voice_override)
        yield audio_bytes
        return

    communicate = edge_tts.Communicate(spoken, voice, rate=rate, pitch=pitch)
    buf = io.BytesIO()
    try:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                data = chunk["data"]
                buf.write(data)
                yield data
        if buf.tell() > 0:
            _cache_put(cache_key, buf.getvalue())
    except Exception:
        return


def get_voice_status() -> dict:
    settings = get_settings()
    elevenlabs_ready = bool(settings.elevenlabs_api_key.strip() and settings.elevenlabs_voice_id.strip())
    return {
        "active_provider": "elevenlabs" if (settings.tts_provider == "elevenlabs" and elevenlabs_ready) else "edge-tts",
        "edge_voice": settings.edge_tts_voice,
        "edge_rate": settings.edge_tts_rate,
        "edge_pitch": settings.edge_tts_pitch,
        "elevenlabs_configured": elevenlabs_ready,
        "requires_paid_key": False,
    }
