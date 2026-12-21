import asyncio
import os
from pathlib import Path
import re
import subprocess
from typing import Any

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont


def _studio_dir() -> Path:
    d = Path(__file__).resolve().parents[3] / "data" / "studio_exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_latest_download(extensions: tuple[str, ...]) -> Path | None:
    dl = Path.home() / "Downloads"
    if not dl.exists():
        return None
    candidates = [
        p
        for p in dl.iterdir()
        if p.is_file()
        and p.suffix.lower() in extensions
        and "_clean" not in p.stem.lower()
        and "_thumb" not in p.stem.lower()
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _probe_video_info(ffmpeg_exe: str, video_path: Path) -> tuple[int, int, float]:
    """Return (width, height, duration_seconds) by parsing ffmpeg stderr."""
    proc = subprocess.run(
        [ffmpeg_exe, "-i", str(video_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    err = proc.stderr or ""
    w, h = 1280, 720
    dur = 8.0
    m_res = re.search(r",\s*(\d{3,4})x(\d{3,4})(?:\s|,|\[)", err)
    if m_res:
        w, h = int(m_res.group(1)), int(m_res.group(2))
    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m_dur:
        dur = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))
    return w, h, max(1.0, dur)


def _compute_patch_box(
    w: int,
    h: int,
    corner: str = "bottom-right",
    width_pct: float = 0.16,
    height_pct: float = 0.09,
    custom_box: dict[str, int] | None = None,
) -> tuple[int, int, int, int]:
    if custom_box and all(k in custom_box for k in ("x", "y", "w", "h")):
        bx = max(1, min(w - 4, int(custom_box["x"])))
        by = max(1, min(h - 4, int(custom_box["y"])))
        bw = max(4, min(w - bx - 1, int(custom_box["w"])))
        bh = max(4, min(h - by - 1, int(custom_box["h"])))
        return bx, by, bw, bh

    bw = max(24, min(w - 16, int(w * max(0.05, min(0.45, width_pct)))))
    bh = max(16, min(h - 16, int(h * max(0.04, min(0.35, height_pct)))))
    margin_x = max(8, int(w * 0.015))
    margin_y = max(8, int(h * 0.015))
    c = (corner or "bottom-right").lower().strip()
    if c == "top-left":
        bx, by = margin_x, margin_y
    elif c == "top-right":
        bx, by = w - bw - margin_x, margin_y
    elif c == "bottom-left":
        bx, by = margin_x, h - bh - margin_y
    else:
        bx, by = w - bw - margin_x, h - bh - margin_y

    bx = max(1, min(w - bw - 1, bx))
    by = max(1, min(h - bh - 1, by))
    return bx, by, bw, bh


def _patch_sync(
    input_path: Path,
    corner: str = "bottom-right",
    width_pct: float = 0.16,
    height_pct: float = 0.09,
    custom_box: dict[str, int] | None = None,
    shorts_9_16: bool = False,
) -> dict[str, Any]:
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    w, h, dur = _probe_video_info(ffmpeg_exe, input_path)
    bx, by, bw, bh = _compute_patch_box(w, h, corner, width_pct, height_pct, custom_box)

    suffix = "_shorts_clean.mp4" if shorts_9_16 else "_clean.mp4"
    out_path = _studio_dir() / f"{input_path.stem}{suffix}"
    vf = f"delogo=x={bx}:y={by}:w={bw}:h={bh}:show=0"
    if shorts_9_16:
        # Remove watermark first in source pixel coordinates, then ensure 9:16 vertical Shorts framing (1080x1920)
        vf += ",crop='min(iw,ih*9/16)':'min(ih,iw*16/9)',scale=1080:1920:flags=lanczos"
    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(input_path),
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "copy",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0 or not out_path.exists():
        raise RuntimeError(f"FFmpeg patch failed: {(res.stderr or '')[-400:]}")
    return {
        "patched": True,
        "source_video": str(input_path),
        "edited_video": str(out_path),
        "resolution": f"{w}x{h}",
        "duration_seconds": round(dur, 2),
        "patch_box": {"x": bx, "y": by, "w": bw, "h": bh, "corner": corner},
    }


def _thumbnail_sync(
    video_path: Path,
    title_text: str = "",
    source_image_path: Path | None = None,
) -> dict[str, Any]:
    out_thumb = _studio_dir() / f"{video_path.stem}_thumb.jpg"

    if source_image_path and source_image_path.exists():
        img = Image.open(source_image_path).convert("RGB")
        img = _fit_cover_1280x720(img)
        img.save(out_thumb, format="JPEG", quality=92, optimize=True)
        return {"thumbnail_path": str(out_thumb), "source": "custom_image", "size": "1280x720"}

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    _, _, dur = _probe_video_info(ffmpeg_exe, video_path)
    seek_t = round(max(0.2, min(dur - 0.3, dur * 0.35)), 2)
    raw_frame = _studio_dir() / f"{video_path.stem}_frame.png"
    subprocess.run(
        [ffmpeg_exe, "-y", "-ss", str(seek_t), "-i", str(video_path), "-frames:v", "1", str(raw_frame)],
        capture_output=True,
        check=True,
    )
    img = Image.open(raw_frame).convert("RGB")
    img = _fit_cover_1280x720(img)
    try:
        raw_frame.unlink(missing_ok=True)
    except Exception:
        pass

    clean_title = (title_text or "").strip()
    if clean_title:
        overlay = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        for y in range(420, 720):
            alpha = int(195 * ((y - 420) / 300))
            draw.line([(0, y), (1280, y)], fill=(6, 10, 18, alpha))
        font = None
        for fp in (r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"):
            if os.path.exists(fp):
                font = ImageFont.truetype(fp, 56)
                break
        if font is None:
            font = ImageFont.load_default()
        short_title = clean_title[:68]
        draw.text((54, 598), short_title, font=font, fill=(255, 255, 255, 250))
        img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    img.save(out_thumb, format="JPEG", quality=92, optimize=True)
    return {"thumbnail_path": str(out_thumb), "source": "auto_frame", "size": "1280x720"}


def _fit_cover_1280x720(img: Image.Image) -> Image.Image:
    tw, th = 1280, 720
    iw, ih = img.size
    scale = max(tw / iw, th / ih)
    nw, nh = int(iw * scale), int(ih * scale)
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = max(0, (nw - tw) // 2)
    top = max(0, (nh - th) // 2)
    return resized.crop((left, top, left + tw, top + th))


async def patch_flow_video(
    video_path: str = "",
    corner: str = "bottom-right",
    width_pct: float = 0.16,
    height_pct: float = 0.09,
    custom_box: dict[str, int] | None = None,
    shorts_9_16: bool = False,
) -> dict[str, Any]:
    src = Path(video_path).expanduser() if video_path.strip() else find_latest_download((".mp4", ".mov", ".webm", ".mkv"))
    if not src or not src.exists():
        raise FileNotFoundError("No downloaded video found in Downloads. Download your Google Flow video first or pass video_path.")
    return await asyncio.to_thread(_patch_sync, src, corner, width_pct, height_pct, custom_box, shorts_9_16)


async def prepare_thumbnail(
    video_path: str,
    title_text: str = "",
    thumbnail_path: str = "",
) -> dict[str, Any]:
    vpath = Path(video_path).expanduser()
    if not vpath.exists():
        raise FileNotFoundError(f"Video not found: {vpath}")
    tpath = Path(thumbnail_path).expanduser() if thumbnail_path.strip() else find_latest_download((".png", ".jpg", ".jpeg", ".webp"))
    # Only auto-pick a Downloads image if explicitly provided or modified recently (within 30 mins)
    if not thumbnail_path.strip() and tpath:
        import time

        if time.time() - tpath.stat().st_mtime > 1800:
            tpath = None
    return await asyncio.to_thread(_thumbnail_sync, vpath, title_text, tpath)
