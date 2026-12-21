"""Local offline Speech-to-Text provider inspired by HeroTools/open-whispr.

Uses ``onnx-asr`` (running Whisper ONNX directly on ``onnxruntime``) so speech
transcription runs locally on CPU without triggering Windows WDAC blocks on
``ctranslate2`` and avoids cloud STT mishearings for ``"Hey Jen"`` commands.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import threading
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from app.core.config import get_settings
from app.providers.llm_provider import get_stored_brain_config

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_VENDOR_OPEN_WHISPR = _PROJECT_ROOT / "vendor" / "open-whispr"
_DEFAULT_MODEL = "whisper-base"

_MODEL_LOCK = threading.Lock()
_CACHED_MODEL: Any = None
_MODEL_LOAD_ERROR: str | None = None

# Whisper occasionally hallucinates these phrases on pure silence or background hum.
_HALLUCINATION_RE = re.compile(
    r"^(?:"
    r"thank\s+you(?:\s+for\s+watching)?|"
    r"thanks\s+for\s+watching|"
    r"please\s+subscribe|"
    r"subtitles\s+by.*|"
    r"bye|shhh?|ha\s+ha\s+ha|"
    r"i'?m\s+going\s+to\s+go(?:\s+ahead\s+and\s+(?:get\s+it|put\s+it\s+in\s+the\s+middle)|\s+to\s+the\s+next\s+one)?|"
    r"you|"
    r"\.+|"
    r"\[.*?\]|"
    r"\(.*?\)"
    r")[\s.!?]*$",
    re.IGNORECASE,
)

# Normalize common Whisper near-homophones of the "Hey Jen" wake phrase.
_WAKE_HOMOPHONE_RE = re.compile(
    r"^(?:hey|hi|ok(?:ay)?|he|a)[\s,.:;-]*(?:gen|gene|gent|gem|jenny|jenn|jean|jane|jan|jin|jinn|chan|chin|shan)\b",
    re.IGNORECASE,
)


def _onnx_asr_available() -> bool:
    try:
        import onnx_asr  # noqa: F401

        return True
    except Exception:
        return False


def _get_groq_key_and_model() -> tuple[str, str]:
    settings = get_settings()
    stored = get_stored_brain_config()
    key = (stored.get("groq_api_key") or settings.groq_api_key).strip()
    return key, settings.groq_stt_model


def get_stt_status() -> dict[str, Any]:
    """Return STT readiness metadata for health and dashboard endpoints."""
    available = _onnx_asr_available()
    groq_key, groq_model = _get_groq_key_and_model()
    groq_on = bool(groq_key)
    return {
        "provider": "groq-whisper" if groq_on else ("local-whisper" if available else "gemini-fallback"),
        "engine": ("groq+onnx-asr" if available else "groq") if groq_on else ("onnx-asr" if available else "gemini"),
        "model": groq_model if groq_on else (_DEFAULT_MODEL if available else "gemini"),
        "groq_configured": groq_on,
        "loaded": _CACHED_MODEL is not None,
        "open_whispr_ref": _VENDOR_OPEN_WHISPR.exists(),
        **({"error": _MODEL_LOAD_ERROR} if _MODEL_LOAD_ERROR else {}),
    }


def _get_whisper_model() -> Any:
    """Lazy-load and cache the quantized ONNX Whisper model thread-safely."""
    global _CACHED_MODEL, _MODEL_LOAD_ERROR
    if _CACHED_MODEL is not None:
        return _CACHED_MODEL

    with _MODEL_LOCK:
        if _CACHED_MODEL is not None:
            return _CACHED_MODEL
        import onnx_asr

        try:
            _CACHED_MODEL = onnx_asr.load_model(
                _DEFAULT_MODEL,
                quantization="int8",
                providers=["CPUExecutionProvider"],
            )
            _MODEL_LOAD_ERROR = None
        except Exception:
            # Fallback to default precision/providers if int8 variant is unavailable.
            try:
                _CACHED_MODEL = onnx_asr.load_model(
                    _DEFAULT_MODEL,
                    providers=["CPUExecutionProvider"],
                )
                _MODEL_LOAD_ERROR = None
            except Exception as exc:
                _MODEL_LOAD_ERROR = str(exc)
                raise
        return _CACHED_MODEL


def warm_stt_model() -> dict[str, Any]:
    """Pre-load ONNX Whisper and compile runtime kernels with a tiny silent warm-up."""
    model = _get_whisper_model()
    try:
        model.recognize(np.zeros(8000, dtype=np.float32), sample_rate=16000, language="en")
    except Exception:
        pass
    return get_stt_status()


def _resample_16k(samples: np.ndarray, src_rate: int) -> np.ndarray:
    if src_rate == 16000 or samples.size == 0:
        return samples.astype(np.float32, copy=False)
    target_len = max(1, int(round(samples.size * 16000.0 / float(src_rate))))
    x_old = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def _decode_audio_to_float32(audio_bytes: bytes, mime_type: str) -> np.ndarray:
    """Decode WAV or container audio bytes into mono 16kHz float32 samples."""
    if len(audio_bytes) < 64:
        return np.zeros(0, dtype=np.float32)

    is_wav = audio_bytes[:4] == b"RIFF" or "wav" in (mime_type or "").lower()
    if is_wav:
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                channels = max(1, wf.getnchannels())
                sampwidth = wf.getsampwidth()
                framerate = wf.getframerate() or 16000
                frames = wf.readframes(wf.getnframes())
            if not frames:
                return np.zeros(0, dtype=np.float32)
            if sampwidth == 2:
                arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            elif sampwidth == 1:
                arr = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            elif sampwidth == 4:
                arr = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
            else:
                arr = np.zeros(0, dtype=np.float32)
            if channels > 1 and arr.size:
                usable = (arr.size // channels) * channels
                arr = arr[:usable].reshape(-1, channels).mean(axis=1)
            return _resample_16k(arr, framerate)
        except wave.Error:
            pass

    # Fallback container decode (webm/ogg/mp3/mp4) using PyAV (bundled with onnx-asr/faster pipelines).
    import av

    resampler = av.audio.resampler.AudioResampler(format="flt", layout="mono", rate=16000)
    chunks: list[np.ndarray] = []
    with av.open(io.BytesIO(audio_bytes)) as container:
        audio_streams = [s for s in container.streams if s.type == "audio"]
        if not audio_streams:
            return np.zeros(0, dtype=np.float32)
        for frame in container.decode(audio_streams[0]):
            for resampled in resampler.resample(frame):
                arr = resampled.to_ndarray().reshape(-1).astype(np.float32)
                if arr.size:
                    chunks.append(arr)
        for resampled in resampler.resample(None):
            arr = resampled.to_ndarray().reshape(-1).astype(np.float32)
            if arr.size:
                chunks.append(arr)
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)


def _normalize_transcript(raw_text: str, wake_hint: bool = False) -> str:
    text = re.sub(r"\s+", " ", (raw_text or "").strip())
    if not text or _HALLUCINATION_RE.match(text):
        return ""
    text = re.sub(r"\bopenchat\s*gpt\b", "open ChatGPT", text, flags=re.IGNORECASE)
    if wake_hint or _WAKE_HOMOPHONE_RE.match(text):
        text = _WAKE_HOMOPHONE_RE.sub("Hey Jen", text, count=1)
    return text


def _transcribe_sync(audio_base64: str, mime_type: str, wake_hint: bool) -> str:
    clean_b64 = audio_base64.split(",", 1)[1] if "," in audio_base64 else audio_base64
    audio_bytes = base64.b64decode(clean_b64)
    samples = _decode_audio_to_float32(audio_bytes, mime_type)
    # Require at least ~120ms of audio and non-silent RMS before invoking model.
    if samples.size < 1920:
        return ""
    rms = float(np.sqrt(np.mean(np.square(samples))))
    if rms < 0.0008:
        return ""

    model = _get_whisper_model()
    result = model.recognize(samples, sample_rate=16000, language="en")
    return _normalize_transcript(str(result or ""), wake_hint=wake_hint)


async def transcribe_audio_local(
    audio_base64: str,
    mime_type: str = "audio/wav",
    wake_hint: bool = False,
) -> str:
    """Transcribe base64-encoded audio locally using ONNX Whisper."""
    return await asyncio.to_thread(_transcribe_sync, audio_base64, mime_type, wake_hint)


async def transcribe_audio_groq(
    audio_base64: str,
    mime_type: str = "audio/wav",
    wake_hint: bool = False,
) -> str:
    """Transcribe base64-encoded audio using Groq's ultra-fast free-tier Whisper API."""
    groq_key, groq_model = _get_groq_key_and_model()
    if not groq_key:
        raise RuntimeError("Groq API key not configured")

    clean_b64 = audio_base64.split(",", 1)[1] if "," in audio_base64 else audio_base64
    audio_bytes = base64.b64decode(clean_b64)
    if len(audio_bytes) < 200:
        return ""

    clean_mime = (mime_type or "audio/wav").split(";")[0].strip() or "audio/wav"
    ext = "webm" if "webm" in clean_mime else ("mp3" if "mp3" in clean_mime else "wav")
    prompt_hint = (
        "Hey Jen, Jennifer, open YouTube, open ChatGPT, open Google Flow, pause, play, add task, remember."
        if wake_hint
        else "Jennifer, open YouTube, open ChatGPT, add task, remember, diagram, WhatsApp."
    )
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {groq_key}"},
            files={"file": (f"speech.{ext}", audio_bytes, clean_mime)},
            data={
                "model": groq_model,
                "language": "en",
                "response_format": "json",
                "temperature": "0",
                "prompt": prompt_hint,
            },
        )
        resp.raise_for_status()
        data = resp.json()
    return _normalize_transcript(str(data.get("text") or ""), wake_hint=wake_hint)
