import asyncio
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any
import uuid

import httpx

from app.connectors.browser_connector import BrowserConnector
from app.connectors.google_connector import GoogleConnector
from app.services.autonomy_service import AutonomyService
from app.services.content_pipeline import patch_flow_video, prepare_thumbnail
from app.services.storage_service import find_local_file
from app.services.ws_manager import ws_manager

DEFAULT_FLOW_TOOL_URL = "https://flow.google.com/shared/tool/2d5b9349-98f0-439e-8ccf-9ce90948b937"

_JOBS: dict[str, dict[str, Any]] = {}


def list_automation_jobs() -> list[dict[str, Any]]:
    return sorted(_JOBS.values(), key=lambda j: j.get("created_at", ""), reverse=True)[:15]


async def _download_video_url(url: str, subject_name: str = "Flow_ASMR") -> Path | None:
    if not url or not url.startswith("http"):
        return None
    dl = Path.home() / "Downloads"
    dl.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in (subject_name or "Flow_ASMR"))[:36].strip("_") or "Flow_ASMR"
    dest = dl / f"{safe}_{int(time.time())}.mp4"
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and len(resp.content) > 10_000:
                dest.write_bytes(resp.content)
                return dest
    except Exception:
        return None
    return None


async def _wait_for_new_download(
    baseline_ts: float,
    timeout_seconds: int = 240,
    browser: BrowserConnector | None = None,
    prev_video_src: str = "",
    subject_name: str = "Flow_ASMR",
) -> Path | None:
    dl = Path.home() / "Downloads"
    deadline = time.monotonic() + timeout_seconds
    seen_size: dict[Path, int] = {}
    dl_clicked = False
    dl_clicked_at: float | None = None
    last_video_url = ""
    while time.monotonic() < deadline:
        if browser:
            try:
                video_url, dl_ready = await browser.get_flow_video_status(prev_video_src=prev_video_src)
                if video_url:
                    last_video_url = video_url
                if not dl_clicked and (dl_ready or video_url):
                    dl_clicked = await browser.click_flow_download_if_ready()
                    if dl_clicked or video_url:
                        dl_clicked = True
                        dl_clicked_at = time.monotonic()
            except Exception:
                pass
        if dl.exists():
            for p in dl.iterdir():
                if not p.is_file() or p.suffix.lower() not in (".mp4", ".mov", ".webm", ".mkv"):
                    continue
                if "_clean" in p.stem.lower() or p.name.endswith(".crdownload"):
                    continue
                try:
                    st = p.stat()
                    if st.st_mtime >= baseline_ts - 1.0 and st.st_size > 10_000:
                        prev = seen_size.get(p)
                        if prev is not None and prev == st.st_size:
                            return p
                        seen_size[p] = st.st_size
                except Exception:
                    continue
        if dl_clicked and dl_clicked_at is not None and last_video_url and (time.monotonic() - dl_clicked_at >= 10.0):
            direct = await _download_video_url(last_video_url, subject_name=subject_name)
            if direct:
                return direct
            dl_clicked_at = time.monotonic()
        await asyncio.sleep(2.5)
    return None


async def _run_watcher_job(
    job_id: str,
    baseline_ts: float,
    title: str,
    description: str,
    corner: str,
    privacy_status: str,
    image_path: str,
    browser: BrowserConnector,
    google: GoogleConnector,
    autonomy: AutonomyService,
    prev_video_src: str = "",
    subject_name: str = "Flow_ASMR",
    flow_tab_id: str = "",
    use_chatgpt_seo: bool = True,
    chatgpt_url: str = "",
) -> None:
    try:
        _JOBS[job_id]["stage"] = "waiting_for_flow_and_chatgpt" if use_chatgpt_seo else "waiting_for_flow_download"
        await ws_manager.broadcast("studio_job_updated", _JOBS[job_id])

        async def _safe_chatgpt() -> dict[str, Any]:
            if not use_chatgpt_seo:
                return {"ok": False}
            try:
                return await browser.chrome_run_chatgpt_thumbnail_and_seo(
                    chatgpt_url=chatgpt_url or BrowserConnector.DEFAULT_CHATGPT_SHARE_URL,
                    subject_name=subject_name,
                    image_path=image_path,
                )
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        downloaded, chatgpt_res = await asyncio.gather(
            _wait_for_new_download(
                baseline_ts,
                timeout_seconds=240,
                browser=browser,
                prev_video_src=prev_video_src,
                subject_name=subject_name,
            ),
            _safe_chatgpt(),
        )
        _JOBS[job_id]["chatgpt_result"] = chatgpt_res
        if chatgpt_res.get("pinned_comment"):
            _JOBS[job_id]["pinned_comment"] = chatgpt_res["pinned_comment"]
        if not downloaded:
            _JOBS[job_id]["status"] = "timed_out"
            _JOBS[job_id]["stage"] = "no_new_video_in_downloads"
            _JOBS[job_id]["message"] = "Timed out waiting for a new Flow video in Downloads. Once downloaded, click Publish Public or say 'patch and publish my latest video'."
            await ws_manager.broadcast("studio_job_updated", _JOBS[job_id])
            return

        _JOBS[job_id]["downloaded_video"] = str(downloaded)
        try:
            _JOBS[job_id]["flow_tab_closed"] = await browser.close_flow_tab(flow_tab_id)
        except Exception:
            _JOBS[job_id]["flow_tab_closed"] = False
        _JOBS[job_id]["stage"] = "removing_watermark_9_16"
        await ws_manager.broadcast("studio_job_updated", _JOBS[job_id])

        patched = await patch_flow_video(
            video_path=str(downloaded),
            corner=corner,
            shorts_9_16=True,
        )
        edited_path = patched["edited_video"]
        _JOBS[job_id]["edited_video"] = edited_path

        if chatgpt_res.get("ok") and chatgpt_res.get("title"):
            final_title = chatgpt_res["title"]
            final_desc = chatgpt_res.get("description") or f"{final_title}\n\n#Shorts #ASMR"
            final_tags = chatgpt_res.get("tags") or ["Shorts", "ASMR"]
        else:
            final_title = title if "#shorts" in title.lower() else f"{title[:90]} #Shorts"
            final_desc = description or f"{title}\n\n#Shorts #ASMR"
            if "#shorts" not in final_desc.lower():
                final_desc = f"{final_desc}\n\n#Shorts"
            final_tags = ["Shorts", "ASMR"]

        _JOBS[job_id]["title"] = final_title
        thumb_path = ""
        if not use_chatgpt_seo:
            thumb_info = await prepare_thumbnail(
                video_path=edited_path,
                title_text=final_title,
                thumbnail_path=image_path,
            )
            thumb_path = thumb_info.get("thumbnail_path", "")
            _JOBS[job_id]["thumbnail_path"] = thumb_path

        if privacy_status == "public" and not autonomy.is_trusted_mode():
            pending = autonomy.queue_pending_action(
                "publish_flow_video_to_youtube",
                {
                    "title": final_title,
                    "description": final_desc,
                    "tags": final_tags,
                    "video_path": edited_path,
                    "thumbnail_path": thumb_path,
                    "privacy_status": "public",
                },
                f"Publish Short '{final_title}' publicly on YouTube",
            )
            _JOBS[job_id]["status"] = "awaiting_confirmation"
            _JOBS[job_id]["stage"] = "queued_for_approval"
            _JOBS[job_id]["pending_action_id"] = pending["id"]
            await ws_manager.broadcast("pending_action_created", pending)
            await ws_manager.broadcast("studio_job_updated", _JOBS[job_id])
            return

        _JOBS[job_id]["stage"] = "uploading_to_youtube_shorts"
        await ws_manager.broadcast("studio_job_updated", _JOBS[job_id])

        up = await google.upload_youtube_video(
            file_path=edited_path,
            title=final_title,
            description=final_desc,
            tags=final_tags,
            privacy_status=privacy_status,
        )
        if up.get("uploaded") and up.get("video_id") and thumb_path:
            try:
                up["thumbnail"] = await google.set_youtube_thumbnail(up["video_id"], thumb_path)
            except Exception as exc:
                up["thumbnail_error"] = str(exc)

        _JOBS[job_id]["status"] = "completed" if up.get("uploaded") else "failed"
        _JOBS[job_id]["stage"] = "published_shorts" if up.get("uploaded") else "upload_failed"
        _JOBS[job_id]["upload_result"] = up
        _JOBS[job_id]["youtube_url"] = up.get("url", "")
        autonomy.log_action(
            actor="jennifer",
            action=f"Published Short '{final_title}' ({privacy_status}): {up.get('url', up.get('error', ''))}",
            tool_name="automate_flow_to_youtube_shorts",
            risk_level="high",
            status="executed" if up.get("uploaded") else "failed",
            detail={"job_id": job_id, "video": edited_path, "privacy": privacy_status},
        )
        await ws_manager.broadcast("studio_job_updated", _JOBS[job_id])
    except Exception as exc:
        _JOBS[job_id]["status"] = "failed"
        _JOBS[job_id]["stage"] = "error"
        _JOBS[job_id]["error"] = str(exc)
        await ws_manager.broadcast("studio_job_updated", _JOBS[job_id])


async def start_flow_shorts_automation(
    subject_name: str,
    title: str = "",
    image_path: str = "",
    prompt: str = "",
    privacy_status: str = "private",
    corner: str = "bottom-right",
    flow_url: str = DEFAULT_FLOW_TOOL_URL,
    watch_downloads: bool = True,
    use_chatgpt_seo: bool = True,
    chatgpt_url: str = "",
    browser: BrowserConnector | None = None,
    google: GoogleConnector | None = None,
    autonomy: AutonomyService | None = None,
) -> dict[str, Any]:
    browser = browser or BrowserConnector()
    google = google or GoogleConnector()
    autonomy = autonomy or AutonomyService()

    resolved_img = ""
    if image_path.strip():
        found = find_local_file(image_path, (".png", ".jpg", ".jpeg", ".webp"))
        resolved_img = str(found) if found else image_path.strip()
    elif subject_name.strip():
        found = find_local_file(subject_name, (".png", ".jpg", ".jpeg", ".webp"))
        if found:
            resolved_img = str(found)

    final_title = (title or f"{subject_name.strip().title()} ASMR" or "AI ASMR Short").strip()
    final_prompt = (
        prompt.strip()
        or f"Satisfying realistic ASMR 9:16 vertical video of {subject_name or final_title}, crisp immersive ASMR sound effects, smooth cinematic motion."
    )
    baseline_ts = time.time()

    flow_prep = await browser.chrome_prepare_flow_tool(
        flow_url=flow_url or DEFAULT_FLOW_TOOL_URL,
        image_path=resolved_img,
        prompt_text=final_prompt,
        aspect_ratio="9:16",
        subject_name=subject_name,
    )

    job_id = uuid.uuid4().hex[:10]
    job = {
        "job_id": job_id,
        "status": "running" if watch_downloads else "prepared",
        "stage": "flow_tool_opened",
        "subject_name": subject_name,
        "title": final_title,
        "privacy_status": privacy_status,
        "aspect_ratio": "9:16",
        "corner": corner,
        "source_image": resolved_img,
        "prompt": final_prompt,
        "flow_prep": flow_prep,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _JOBS[job_id] = job
    if watch_downloads:
        asyncio.create_task(
            _run_watcher_job(
                job_id=job_id,
                baseline_ts=baseline_ts,
                title=final_title,
                description=f"{final_title} - Generated with Flow AI #Shorts #ASMR",
                corner=corner,
                privacy_status=privacy_status,
                image_path=resolved_img,
                browser=browser,
                google=google,
                autonomy=autonomy,
                prev_video_src=str(flow_prep.get("prev_video_src") or ""),
                subject_name=subject_name or final_title,
                flow_tab_id=str(flow_prep.get("tab_id") or ""),
                use_chatgpt_seo=use_chatgpt_seo and bool(flow_prep.get("cdp_connected")),
                chatgpt_url=chatgpt_url,
            )
        )
    return job
