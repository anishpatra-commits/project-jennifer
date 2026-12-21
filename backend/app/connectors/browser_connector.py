import asyncio
import ctypes
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import quote, quote_plus, urlparse
import xml.etree.ElementTree as ET

import httpx
import websockets

from app.core.config import get_settings


class _VisibleTextParser(HTMLParser):
    """Lightweight stdlib HTML text extractor that skips scripts/styles."""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in ("script", "style", "noscript", "svg"):
            self._skip_depth += 1
        elif low == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in ("script", "style", "noscript", "svg") and self._skip_depth > 0:
            self._skip_depth -= 1
        elif low == "title":
            self._in_title = False
        elif low in ("p", "div", "li", "h1", "h2", "h3", "br", "tr"):
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif self._skip_depth == 0:
            clean = " ".join(data.split())
            if clean:
                self.text_parts.append(clean + " ")


class BrowserConnector:
    """Autonomous Web Search, Page Reader, and Google Chrome (CDP) Controller."""

    @staticmethod
    def _find_chrome_executable() -> str | None:
        for name in ("chrome", "google-chrome", "chrome.exe"):
            found = shutil.which(name)
            if found:
                return found
        candidates = [
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
        for p in candidates:
            if p.exists():
                return str(p)
        return None

    @staticmethod
    def _is_isolated_windows_desktop() -> bool:
        """Detect if server is running in an isolated hidden Windows desktop (e.g. IDE exebox)."""
        if os.name != "nt":
            return False
        try:
            k32 = ctypes.windll.kernel32
            u32 = ctypes.windll.user32
            buf = ctypes.create_unicode_buffer(128)
            h_desk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
            if h_desk and u32.GetUserObjectInformationW(h_desk, 2, buf, 256, None):
                return "exebox" in buf.value.lower()
        except Exception:
            pass
        return False

    _cdp_offline_until: float = 0.0

    async def get_chrome_status(self) -> dict[str, Any]:
        settings = get_settings()
        chrome_path = self._find_chrome_executable()
        port = settings.chrome_debug_port
        tabs: list[dict[str, str]] = []
        cdp_online = False
        now = time.monotonic()
        if now >= self._cdp_offline_until:
            try:
                async with httpx.AsyncClient(timeout=0.45) as client:
                    r = await client.get(f"http://127.0.0.1:{port}/json/list")
                    if r.status_code == 200:
                        cdp_online = True
                        self._cdp_offline_until = 0.0
                        for t in r.json():
                            if t.get("type") == "page":
                                tabs.append(
                                    {
                                        "id": t.get("id", ""),
                                        "title": t.get("title", "")[:80],
                                        "url": t.get("url", "")[:180],
                                    }
                                )
            except Exception:
                self._cdp_offline_until = now + 8.0
        return {
            "chrome_installed": bool(chrome_path),
            "chrome_path": chrome_path or "",
            "cdp_online": cdp_online,
            "sandbox_desktop": self._is_isolated_windows_desktop(),
            "debug_port": port,
            "profile_dir": settings.chrome_profile_dir,
            "tabs_count": len(tabs),
            "tabs": tabs[:12],
        }

    async def launch_chrome(
        self, start_url: str = "http://127.0.0.1:8000/", ensure_jennifer: bool = False, reuse_tab: bool = True
    ) -> dict[str, Any]:
        settings = get_settings()
        port = settings.chrome_debug_port
        status = await self.get_chrome_status()
        if status["cdp_online"]:
            opened_tab = None
            has_jen = any("127.0.0.1:8000" in (t.get("url") or "") or "localhost:8000" in (t.get("url") or "") for t in status.get("tabs", []))
            if ensure_jennifer and not has_jen:
                await self._open_cdp_tab("http://127.0.0.1:8000/")
            if start_url and not (ensure_jennifer and "127.0.0.1:8000" in start_url and has_jen):
                reused = None
                if reuse_tab:
                    pages = await self._get_cdp_pages()
                    reused = self._find_reusable_tab(pages, start_url)
                if reused and reused.get("webSocketDebuggerUrl"):
                    await self._activate_tab(reused["id"])
                    await self._cdp_eval(reused["webSocketDebuggerUrl"], f"window.location.href = {json.dumps(start_url)}; true")
                    opened_tab = reused
                else:
                    opened_tab = await self._open_cdp_tab(start_url)
            status = await self.get_chrome_status()
            return {"launched": True, "already_running": True, "opened_tab": opened_tab, **status}

        if status.get("sandbox_desktop"):
            return {
                "launched": False,
                "already_running": False,
                "open_in_browser_url": start_url or "http://127.0.0.1:8000/",
                "note": "Running inside IDE sandbox desktop. Double-click start_jennifer.bat in ultron-assistant to launch visible Chrome with full tab control.",
                **status,
            }

        chrome_path = status["chrome_path"]
        if not chrome_path:
            raise RuntimeError("Google Chrome was not found on this PC.")

        profile_dir = Path(settings.chrome_profile_dir)
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            chrome_path,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--new-window",
        ]
        if ensure_jennifer and start_url and "127.0.0.1:8000" not in start_url:
            cmd.append("http://127.0.0.1:8000/")
        cmd.append(start_url or "http://127.0.0.1:8000/")
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        for _ in range(18):
            await asyncio.sleep(0.25)
            st = await self.get_chrome_status()
            if st["cdp_online"]:
                return {"launched": True, "already_running": False, **st}
        st = await self.get_chrome_status()
        return {
            "launched": True,
            "already_running": False,
            **st,
            "note": "Chrome launched, but debug port 9222 did not respond (if another Chrome instance used this profile, close it or re-launch via Launch Chrome).",
        }

    async def _get_cdp_pages(self) -> list[dict[str, Any]]:
        port = get_settings().chrome_debug_port
        now = time.monotonic()
        if now < self._cdp_offline_until:
            return []
        try:
            async with httpx.AsyncClient(timeout=0.45) as client:
                tabs = (await client.get(f"http://127.0.0.1:{port}/json/list")).json()
            self._cdp_offline_until = 0.0
            return [t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
        except Exception:
            self._cdp_offline_until = now + 8.0
            return []

    async def _activate_tab(self, tab_id: str) -> None:
        port = get_settings().chrome_debug_port
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                await client.get(f"http://127.0.0.1:{port}/json/activate/{tab_id}")
        except Exception:
            pass

    @staticmethod
    def _site_key(url: str) -> str:
        host = (urlparse(url).hostname or "").lower()
        for prefix in ("www.", "m.", "music."):
            if host.startswith(prefix):
                host = host[len(prefix):]
        if host in ("youtu.be", "youtube.com"):
            return "youtube.com"
        return host

    def _find_reusable_tab(self, pages: list[dict[str, Any]], target_url: str) -> dict[str, Any] | None:
        key = self._site_key(target_url)
        if not key:
            return None
        for p in pages:
            u = p.get("url") or ""
            if "127.0.0.1:8000" in u or "localhost:8000" in u:
                continue
            if self._site_key(u) == key:
                return p
        return None

    async def _close_cdp_tab(self, tab_id: str) -> bool:
        port = get_settings().chrome_debug_port
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"http://127.0.0.1:{port}/json/close/{tab_id}")
            return r.status_code == 200
        except Exception:
            return False

    async def _open_cdp_tab(self, target_url: str) -> dict[str, Any]:
        port = get_settings().chrome_debug_port
        encoded = quote(target_url, safe=":/?&=+#%,")
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.put(f"http://127.0.0.1:{port}/json/new?{encoded}")
            if resp.status_code == 405:
                resp = await client.get(f"http://127.0.0.1:{port}/json/new?{encoded}")
            resp.raise_for_status()
            tab = resp.json()
        if tab.get("id"):
            await self._activate_tab(tab["id"])
        return tab

    async def _cdp_eval(self, ws_url: str, expression: str, user_gesture: bool = False) -> Any:
        async with websockets.connect(ws_url, open_timeout=4.0) as ws:
            await ws.send(
                json.dumps(
                    {
                        "id": 1,
                        "method": "Runtime.evaluate",
                        "params": {
                            "expression": expression,
                            "returnByValue": True,
                            "awaitPromise": True,
                            "userGesture": user_gesture,
                        },
                    }
                )
            )
            for _ in range(8):
                raw_msg = await asyncio.wait_for(ws.recv(), timeout=5.0)
                msg = json.loads(raw_msg)
                if msg.get("id") == 1:
                    return msg.get("result", {}).get("result", {}).get("value")
        return None

    async def _read_tab_snapshot(self, ws_url: str) -> dict[str, Any]:
        js = """(() => {
          const items = [];
          const seen = new Set();
          const els = document.querySelectorAll('a#video-title, h3, a[href], button, [role="button"], input[type="submit"]');
          for (const el of els) {
            if (items.length >= 20) break;
            const r = el.getBoundingClientRect();
            if (!r.width || !r.height) continue;
            const label = (el.innerText || el.getAttribute('aria-label') || el.value || '').trim().replace(/\\s+/g, ' ');
            if (!label || label.length < 2 || seen.has(label.toLowerCase())) continue;
            seen.add(label.toLowerCase());
            const a = el.closest('a') || (el.tagName === 'A' ? el : null);
            items.push({ text: label.slice(0, 90), href: a ? (a.href || '') : '', tag: el.tagName.toLowerCase() });
          }
          return JSON.stringify({
            ready: document.readyState,
            title: document.title || '',
            url: location.href || '',
            text: (document.body ? document.body.innerText : '').slice(0, 3000),
            clickable_items: items
          });
        })()"""
        raw = await self._cdp_eval(ws_url, js)
        return json.loads(raw or "{}")

    async def chrome_list_tabs(self) -> dict[str, Any]:
        status = await self.get_chrome_status()
        tabs = []
        for idx, t in enumerate(status.get("tabs", []), start=1):
            url = t.get("url") or ""
            tabs.append(
                {
                    "index": idx,
                    "id": t.get("id", ""),
                    "title": t.get("title", ""),
                    "url": url,
                    "is_jennifer": "127.0.0.1:8000" in url or "localhost:8000" in url,
                }
            )
        return {"cdp_online": status["cdp_online"], "count": len(tabs), "tabs": tabs}

    async def _pick_tab(self, tab_id_or_match: str = "", exclude_jennifer: bool = True) -> dict[str, Any] | None:
        pages = await self._get_cdp_pages()
        if not pages:
            return None
        q = tab_id_or_match.strip().lower()
        if q:
            if q.isdigit():
                idx = int(q) - 1
                if 0 <= idx < len(pages):
                    return pages[idx]
            for p in pages:
                if p.get("id", "").lower() == q or q in (p.get("title") or "").lower() or q in (p.get("url") or "").lower():
                    return p
        external = [p for p in pages if "127.0.0.1:8000" not in (p.get("url") or "") and "localhost:8000" not in (p.get("url") or "")]
        if exclude_jennifer and external:
            return external[0]
        return pages[0]

    async def chrome_switch_tab(self, tab_id_or_match: str) -> dict[str, Any]:
        tab = await self._pick_tab(tab_id_or_match, exclude_jennifer=False)
        if not tab:
            return {"switched": False, "error": "No open Chrome tabs found. Launch Chrome first."}
        await self._activate_tab(tab["id"])
        try:
            snap = await self._read_tab_snapshot(tab["webSocketDebuggerUrl"])
        except Exception:
            snap = {}
        return {
            "switched": True,
            "tab_id": tab["id"],
            "title": snap.get("title") or tab.get("title", ""),
            "url": snap.get("url") or tab.get("url", ""),
            "clickable_items": snap.get("clickable_items", [])[:10],
        }

    async def _cdp_click_point(self, ws_url: str, x: float, y: float) -> None:
        """Dispatch a trusted left mouse click at viewport coordinates via CDP."""
        async with websockets.connect(ws_url, open_timeout=4.0) as ws:
            for step_id, etype in enumerate(("mouseMoved", "mousePressed", "mouseReleased"), start=1):
                params: dict[str, Any] = {"type": etype, "x": float(x), "y": float(y)}
                if etype != "mouseMoved":
                    params["button"] = "left"
                    params["clickCount"] = 1
                await ws.send(json.dumps({"id": step_id, "method": "Input.dispatchMouseEvent", "params": params}))
                await asyncio.wait_for(ws.recv(), timeout=3.0)

    async def _cdp_click_selectors(
        self,
        ws_url: str,
        selectors: list[str],
        skip_if_label_contains: tuple[str, ...] = (),
        skip_if_pressed: bool = False,
    ) -> dict[str, Any]:
        """Find first visible matching element and perform a trusted CDP mouse click."""
        locate_js = f"""(() => {{
          const sels = {json.dumps(selectors)};
          const skipWords = {json.dumps([w.lower() for w in skip_if_label_contains])};
          const checkPressed = {json.dumps(bool(skip_if_pressed))};
          for (const sel of sels) {{
            for (const el of document.querySelectorAll(sel)) {{
              const r = el.getBoundingClientRect();
              if (!r.width || !r.height) continue;
              const txt = (el.innerText || el.getAttribute('aria-label') || el.title || '').trim();
              const low = txt.toLowerCase();
              if (checkPressed && el.getAttribute('aria-pressed') === 'true') {{
                return JSON.stringify({{found: true, already: true, label: txt}});
              }}
              if (skipWords.length && skipWords.some(w => low.includes(w))) {{
                return JSON.stringify({{found: true, already: true, label: txt}});
              }}
              el.scrollIntoView({{block: 'center'}});
              const cr = el.getBoundingClientRect();
              return JSON.stringify({{found: true, already: false, label: txt, x: cr.left + cr.width / 2, y: cr.top + cr.height / 2}});
            }}
          }}
          return JSON.stringify({{found: false}});
        }})()"""
        raw = await self._cdp_eval(ws_url, locate_js)
        info = json.loads(raw or "{}")
        if not info.get("found"):
            return {"found": False, "clicked": False}
        if info.get("already"):
            return {"found": True, "already": True, "clicked": False, "label": info.get("label", "")}
        await self._cdp_click_point(ws_url, info["x"], info["y"])
        return {"found": True, "already": False, "clicked": True, "label": info.get("label", "")}

    async def chrome_tab_action(
        self,
        action: str,
        query_or_target: str = "",
        value: str = "",
        tab_id: str = "",
    ) -> dict[str, Any]:
        """Interact with an open Chrome tab beside Jennifer: read, search, click, scroll, media, or YouTube player/engagement controls."""
        act_aliases = {
            "full_screen": "fullscreen",
            "full screen": "fullscreen",
            "exit_full_screen": "exit_fullscreen",
            "theatre": "theater",
            "subtitles": "captions",
            "prev": "previous",
            "skip": "skip_ad",
            "reload": "refresh",
        }
        act = act_aliases.get(action.strip().lower(), action.strip().lower())
        yt_media_actions = {
            "pause", "stop", "play", "resume", "mute", "unmute", "close",
            "fullscreen", "exit_fullscreen", "theater", "captions",
            "like", "dislike", "subscribe", "unsubscribe", "next", "previous",
            "skip_ad", "volume_up", "volume_down",
        }
        pick_hint = tab_id
        if not pick_hint and act in yt_media_actions:
            pick_hint = "youtube"
        tab = await self._pick_tab(pick_hint, exclude_jennifer=True)
        if not tab and pick_hint and not tab_id:
            tab = await self._pick_tab("", exclude_jennifer=True)

        if act in ("pause", "stop", "play", "resume", "mute", "unmute", "close"):
            if not tab:
                if os.name == "nt" and not self._is_isolated_windows_desktop() and act in ("pause", "stop", "play", "resume", "mute", "unmute"):
                    vk = 0xAD if act in ("mute", "unmute") else (0xB2 if act == "stop" else 0xB3)
                    try:
                        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
                        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
                        return {
                            "ok": True,
                            "cdp_connected": False,
                            "os_media_key_sent": True,
                            "action": act,
                            "message": f"Sent Windows media key ({act}) to active desktop media session.",
                        }
                    except Exception:
                        pass
                return {
                    "ok": False,
                    "cdp_connected": False,
                    "action": act,
                    "error": "Chrome remote control is not connected in this regular browser window. Double-click start_jennifer.bat so Jennifer can control, reuse, pause, and stop your YouTube tabs directly.",
                }
            ws_url = tab["webSocketDebuggerUrl"]
            if act == "close":
                closed = await self._close_cdp_tab(tab["id"])
                return {"ok": closed, "cdp_connected": True, "action": "close", "tab_id": tab["id"], "title": tab.get("title", "")}
            media_js = {
                "pause": "(() => { const ms = document.querySelectorAll('video, audio'); ms.forEach(m => { try { m.pause(); } catch {} }); return ms.length; })()",
                "stop": "(() => { const ms = document.querySelectorAll('video, audio'); ms.forEach(m => { try { m.pause(); m.currentTime = 0; } catch {} }); return ms.length; })()",
                "play": "(() => { const ms = document.querySelectorAll('video, audio'); ms.forEach(m => { try { m.play(); } catch {} }); return ms.length; })()",
                "resume": "(() => { const ms = document.querySelectorAll('video, audio'); ms.forEach(m => { try { m.play(); } catch {} }); return ms.length; })()",
                "mute": "(() => { const ms = document.querySelectorAll('video, audio'); ms.forEach(m => { try { m.muted = true; } catch {} }); return ms.length; })()",
                "unmute": "(() => { const ms = document.querySelectorAll('video, audio'); ms.forEach(m => { try { m.muted = false; } catch {} }); return ms.length; })()",
            }[act]
            affected = await self._cdp_eval(ws_url, media_js)
            return {
                "ok": True,
                "cdp_connected": True,
                "action": act,
                "tab_id": tab["id"],
                "title": tab.get("title", ""),
                "url": tab.get("url", ""),
                "media_elements": affected or 0,
            }

        if not tab:
            return {"ok": False, "error": "No external Chrome tab is open. Call open_in_chrome first."}

        await self._activate_tab(tab["id"])
        ws_url = tab["webSocketDebuggerUrl"]

        if act == "read":
            snap = await self._read_tab_snapshot(ws_url)
            return {
                "ok": True,
                "action": "read",
                "tab_id": tab["id"],
                "title": snap.get("title", ""),
                "url": snap.get("url", ""),
                "clickable_items": snap.get("clickable_items", []),
                "text_preview": snap.get("text", ""),
            }

        if act == "scroll":
            dy = -650 if "up" in (query_or_target or value).lower() else 650
            await self._cdp_eval(ws_url, f"window.scrollBy({{top: {dy}, behavior: 'smooth'}}); true")
            await asyncio.sleep(0.5)
            snap = await self._read_tab_snapshot(ws_url)
            return {"ok": True, "action": "scroll", "tab_id": tab["id"], "url": snap.get("url", ""), "clickable_items": snap.get("clickable_items", [])[:12]}

        if act == "search":
            text_val = (value or query_or_target).strip()
            if not text_val:
                return {"ok": False, "error": "Provide a search query."}
            focus_js = """(() => {
              const sel = 'input[name="search_query"], input.ytSearchboxComponentInput, input#search, textarea[name="q"], input[name="q"], input[type="search"], input[role="combobox"], input[type="text"]';
              for (const el of document.querySelectorAll(sel)) {
                const r = el.getBoundingClientRect();
                if (r.width > 40 && r.height > 15) {
                  el.click();
                  el.focus();
                  el.value = '';
                  return true;
                }
              }
              return false;
            })()"""
            focused = await self._cdp_eval(ws_url, focus_js)
            if not focused:
                return {"ok": False, "error": "Could not find a visible search box on this tab."}
            async with websockets.connect(ws_url, open_timeout=4.0) as ws:
                await ws.send(json.dumps({"id": 1, "method": "Input.insertText", "params": {"text": text_val}}))
                await asyncio.wait_for(ws.recv(), timeout=3.0)
                await ws.send(
                    json.dumps(
                        {
                            "id": 2,
                            "method": "Input.dispatchKeyEvent",
                            "params": {"type": "rawKeyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
                        }
                    )
                )
                await asyncio.wait_for(ws.recv(), timeout=3.0)
                await ws.send(
                    json.dumps(
                        {
                            "id": 3,
                            "method": "Input.dispatchKeyEvent",
                            "params": {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
                        }
                    )
                )
                await asyncio.wait_for(ws.recv(), timeout=3.0)
            submit_js = """(() => {
              const btn = document.querySelector('button.ytSearchboxComponentSearchButton, button#search-icon-legacy, button[aria-label="Search"], button[type="submit"], input[type="submit"]');
              if (btn) { btn.click(); return true; }
              const inp = document.activeElement;
              if (inp && inp.form) { inp.form.requestSubmit ? inp.form.requestSubmit() : inp.form.submit(); return true; }
              return false;
            })()"""
            await asyncio.sleep(0.35)
            await self._cdp_eval(ws_url, submit_js)
            await asyncio.sleep(2.2)
            snap = await self._read_tab_snapshot(ws_url)
            return {
                "ok": True,
                "action": "search",
                "tab_id": tab["id"],
                "title": snap.get("title", ""),
                "url": snap.get("url", ""),
                "clickable_items": snap.get("clickable_items", [])[:15],
                "text_preview": snap.get("text", ""),
            }

        if act == "click":
            target = (query_or_target or value).strip()
            if not target:
                return {"ok": False, "error": "Specify which button, link, or video to click."}
            locate_js = f"""(() => {{
              const q = {json.dumps(target.lower())};
              const nthMatch = /^(?:first|1st|1|top)\\b/.test(q) ? 0 : (/^(?:second|2nd|2)\\b/.test(q) ? 1 : (/^(?:third|3rd|3)\\b/.test(q) ? 2 : -1));
              if (nthMatch >= 0 && (q.includes('video') || q.includes('result') || q.includes('link') || /^\\d+$/.test(q))) {{
                const candidates = Array.from(document.querySelectorAll('ytd-video-renderer a#video-title, #search a h3, a#video-title, main a[href]')).filter(el => {{
                  const r = el.getBoundingClientRect();
                  return r.width > 10 && r.height > 10 && (el.innerText || '').trim().length > 2;
                }});
                const picked = candidates[nthMatch];
                if (picked) {{
                  const clk = picked.closest('a') || picked;
                  clk.scrollIntoView({{block: 'center'}});
                  const r = clk.getBoundingClientRect();
                  return JSON.stringify({{found: true, text: (picked.innerText || '').trim().slice(0, 100), x: r.left + r.width/2, y: r.top + r.height/2}});
                }}
              }}
              const all = Array.from(document.querySelectorAll('a#video-title, a, button, [role="button"], input[type="submit"], h3'));
              for (const el of all) {{
                const r = el.getBoundingClientRect();
                if (!r.width || !r.height) continue;
                const label = (el.innerText || el.getAttribute('aria-label') || el.title || el.value || '').trim().toLowerCase();
                if (label && label.includes(q)) {{
                  const clk = el.closest('a, button') || el;
                  clk.scrollIntoView({{block: 'center'}});
                  const cr = clk.getBoundingClientRect();
                  return JSON.stringify({{found: true, text: label.slice(0, 100), x: cr.left + cr.width/2, y: cr.top + cr.height/2}});
                }}
              }}
              return JSON.stringify({{found: false}});
            }})()"""
            found_raw = await self._cdp_eval(ws_url, locate_js)
            info = json.loads(found_raw or "{}")
            if not info.get("found"):
                return {"ok": False, "error": f"Could not find clickable element matching '{target}' on this tab."}
            x, y = float(info["x"]), float(info["y"])
            await self._cdp_click_point(ws_url, x, y)
            await asyncio.sleep(1.8)
            snap = await self._read_tab_snapshot(ws_url)
            return {
                "ok": True,
                "action": "click",
                "clicked": info.get("text", target),
                "tab_id": tab["id"],
                "title": snap.get("title", ""),
                "url": snap.get("url", ""),
                "text_preview": snap.get("text", ""),
            }

        if act == "fullscreen":
            is_fs = await self._cdp_eval(ws_url, "Boolean(document.fullscreenElement)")
            if is_fs:
                return {"ok": True, "cdp_connected": True, "action": "fullscreen", "already": True, "tab_id": tab["id"], "title": tab.get("title", "")}
            btn = await self._cdp_click_selectors(
                ws_url,
                [
                    "button.ytp-fullscreen-button",
                    "button[aria-label*='Full screen' i]",
                    "button[title*='Full screen' i]",
                    "button[aria-label*='Fullscreen' i]",
                ],
            )
            if not btn.get("found"):
                await self._cdp_eval(
                    ws_url,
                    "(() => { const v = document.querySelector('video'); if (v && v.requestFullscreen) { v.requestFullscreen().catch(()=>{}); return true; } return false; })()",
                )
            return {"ok": True, "cdp_connected": True, "action": "fullscreen", "clicked": btn.get("label") or "fullscreen", "tab_id": tab["id"], "title": tab.get("title", "")}

        if act == "exit_fullscreen":
            is_fs = await self._cdp_eval(ws_url, "Boolean(document.fullscreenElement)")
            if is_fs:
                btn = await self._cdp_click_selectors(
                    ws_url,
                    ["button.ytp-fullscreen-button", "button[aria-label*='Exit full screen' i]"],
                )
                if not btn.get("found"):
                    await self._cdp_eval(ws_url, "document.exitFullscreen && document.exitFullscreen().catch(()=>{})")
            return {"ok": True, "cdp_connected": True, "action": "exit_fullscreen", "tab_id": tab["id"], "title": tab.get("title", "")}

        if act == "like":
            btn = await self._cdp_click_selectors(
                ws_url,
                [
                    "like-button-view-model button",
                    "#segmented-like-button button",
                    "button[aria-label*='like this video' i]",
                    "ytd-toggle-button-renderer button[aria-label*='like' i]",
                ],
                skip_if_pressed=True,
            )
            if not btn.get("found"):
                return {"ok": False, "cdp_connected": True, "action": "like", "error": "Could not find the Like button on this tab."}
            return {
                "ok": True,
                "cdp_connected": True,
                "action": "like",
                "already": bool(btn.get("already")),
                "clicked": btn.get("label") or "Like",
                "tab_id": tab["id"],
                "title": tab.get("title", ""),
            }

        if act == "dislike":
            btn = await self._cdp_click_selectors(
                ws_url,
                [
                    "dislike-button-view-model button",
                    "#segmented-dislike-button button",
                    "button[aria-label*='Dislike this video' i]",
                ],
                skip_if_pressed=True,
            )
            if not btn.get("found"):
                return {"ok": False, "cdp_connected": True, "action": "dislike", "error": "Could not find the Dislike button on this tab."}
            return {"ok": True, "cdp_connected": True, "action": "dislike", "already": bool(btn.get("already")), "clicked": btn.get("label") or "Dislike", "tab_id": tab["id"]}

        if act == "subscribe":
            btn = await self._cdp_click_selectors(
                ws_url,
                [
                    "#subscribe-button button",
                    "ytd-subscribe-button-renderer button",
                    "button[aria-label*='Subscribe to' i]",
                ],
                skip_if_label_contains=("subscribed", "unsubscribe"),
            )
            if not btn.get("found"):
                return {"ok": False, "cdp_connected": True, "action": "subscribe", "error": "Could not find the Subscribe button on this tab."}
            return {
                "ok": True,
                "cdp_connected": True,
                "action": "subscribe",
                "already": bool(btn.get("already")),
                "clicked": btn.get("label") or "Subscribe",
                "tab_id": tab["id"],
                "title": tab.get("title", ""),
            }

        if act == "unsubscribe":
            btn = await self._cdp_click_selectors(
                ws_url,
                [
                    "#subscribe-button button[aria-label*='Unsubscribe' i]",
                    "ytd-subscribe-button-renderer button[aria-label*='Unsubscribe' i]",
                ],
            )
            if not btn.get("found"):
                return {"ok": False, "cdp_connected": True, "action": "unsubscribe", "error": "Channel does not appear to be subscribed on this tab."}
            return {"ok": True, "cdp_connected": True, "action": "unsubscribe", "clicked": btn.get("label") or "Unsubscribe", "tab_id": tab["id"]}

        if act == "next":
            btn = await self._cdp_click_selectors(ws_url, ["a.ytp-next-button", "button.ytp-next-button", "[aria-label*='Next' i]"])
            if not btn.get("found"):
                return {"ok": False, "cdp_connected": True, "action": "next", "error": "No Next video button found on this tab."}
            return {"ok": True, "cdp_connected": True, "action": "next", "clicked": btn.get("label") or "Next", "tab_id": tab["id"]}

        if act == "previous":
            btn = await self._cdp_click_selectors(ws_url, ["a.ytp-prev-button", "button.ytp-prev-button", "[aria-label*='Previous' i]"])
            if not btn.get("found"):
                await self._cdp_eval(ws_url, "window.history.back(); true")
            return {"ok": True, "cdp_connected": True, "action": "previous", "tab_id": tab["id"]}

        if act == "skip_ad":
            btn = await self._cdp_click_selectors(ws_url, ["button.ytp-skip-ad-button", "button.ytp-ad-skip-button", "button.ytp-ad-skip-button-modern"])
            if not btn.get("found"):
                return {"ok": False, "cdp_connected": True, "action": "skip_ad", "error": "No skippable ad button is currently visible."}
            return {"ok": True, "cdp_connected": True, "action": "skip_ad", "clicked": btn.get("label") or "Skip Ad", "tab_id": tab["id"]}

        if act == "theater":
            btn = await self._cdp_click_selectors(ws_url, ["button.ytp-size-button"])
            if not btn.get("found"):
                return {"ok": False, "cdp_connected": True, "action": "theater", "error": "Theater mode button not found on this tab."}
            return {"ok": True, "cdp_connected": True, "action": "theater", "clicked": btn.get("label") or "Theater mode", "tab_id": tab["id"]}

        if act == "captions":
            btn = await self._cdp_click_selectors(ws_url, ["button.ytp-subtitles-button"])
            if not btn.get("found"):
                return {"ok": False, "cdp_connected": True, "action": "captions", "error": "Captions button not found on this tab."}
            return {"ok": True, "cdp_connected": True, "action": "captions", "clicked": btn.get("label") or "Captions", "tab_id": tab["id"]}

        if act in ("volume_up", "volume_down"):
            delta = 0.15 if act == "volume_up" else -0.15
            vol = await self._cdp_eval(
                ws_url,
                f"(() => {{ const ms = document.querySelectorAll('video, audio'); let last = null; ms.forEach(m => {{ if ({str(act == 'volume_up').lower()}) m.muted = false; m.volume = Math.max(0, Math.min(1, (m.volume ?? 1) + ({delta}))); last = Math.round(m.volume * 100); }}); return last; }})()",
            )
            return {"ok": True, "cdp_connected": True, "action": act, "volume_percent": vol, "tab_id": tab["id"]}

        if act == "refresh":
            await self._cdp_eval(ws_url, "window.location.reload(); true")
            return {"ok": True, "cdp_connected": True, "action": "refresh", "tab_id": tab["id"]}

        if act == "back":
            await self._cdp_eval(ws_url, "window.history.back(); true")
            return {"ok": True, "cdp_connected": True, "action": "back", "tab_id": tab["id"]}

        if act == "forward":
            await self._cdp_eval(ws_url, "window.history.forward(); true")
            return {"ok": True, "cdp_connected": True, "action": "forward", "tab_id": tab["id"]}

        return {
            "ok": False,
            "error": (
                f"Unknown action '{action}'. Use read, search, click, scroll, pause, stop, play, resume, mute, unmute, "
                "fullscreen, exit_fullscreen, like, dislike, subscribe, unsubscribe, next, previous, skip_ad, theater, captions, "
                "volume_up, volume_down, refresh, back, forward, or close."
            ),
        }

    async def chrome_navigate_and_read(
        self, url_or_query: str, wait_seconds: float = 2.5, reuse_tab: bool = True
    ) -> dict[str, Any]:
        raw = url_or_query.strip()
        if raw.startswith(("http://", "https://")):
            target_url = raw
        else:
            target_url = f"https://www.google.com/search?q={quote_plus(raw)}"

        launch_info = await self.launch_chrome(start_url=target_url, ensure_jennifer=True, reuse_tab=reuse_tab)
        if not launch_info.get("cdp_online"):
            return {
                "opened_in_chrome": False,
                "cdp_connected": False,
                "open_in_browser_url": target_url,
                "url": target_url,
                "message": launch_info.get("note") or "Open this link in your browser, or run start_jennifer.bat for full Chrome tab control.",
            }

        tab = launch_info.get("opened_tab")
        if not tab or not tab.get("webSocketDebuggerUrl"):
            pages = await self._get_cdp_pages()
            for p in pages:
                if target_url.split("?")[0] in (p.get("url") or ""):
                    tab = p
                    break
            if not tab:
                external = [p for p in pages if "127.0.0.1:8000" not in (p.get("url") or "")]
                tab = external[0] if external else (pages[0] if pages else None)

        if not tab or not tab.get("webSocketDebuggerUrl"):
            return {"opened_in_chrome": True, "cdp_connected": False, "url": target_url}

        if tab.get("id"):
            await self._activate_tab(tab["id"])

        if wait_seconds <= 0:
            return {
                "opened_in_chrome": True,
                "cdp_connected": True,
                "tab_id": tab.get("id", ""),
                "title": tab.get("title", ""),
                "url": tab.get("url") or target_url,
                "clickable_items": [],
                "text_preview": "",
                "needs_user_action": False,
            }

        ws_url = tab["webSocketDebuggerUrl"]
        snap: dict[str, Any] = {}
        deadline = asyncio.get_running_loop().time() + max(2.0, wait_seconds)
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.5)
            try:
                snap = await self._read_tab_snapshot(ws_url)
                cur_url = snap.get("url") or ""
                if cur_url and cur_url != "about:blank" and snap.get("ready") in ("interactive", "complete"):
                    break
            except Exception:
                pass

        lower_txt = (snap.get("text") or "").lower()
        blocked = any(
            k in lower_txt
            for k in ("unusual traffic", "verify you are human", "sign in to continue")
        )
        return {
            "opened_in_chrome": True,
            "cdp_connected": True,
            "tab_id": tab.get("id", ""),
            "title": snap.get("title", ""),
            "url": snap.get("url") or target_url,
            "clickable_items": snap.get("clickable_items", [])[:12],
            "text_preview": snap.get("text", ""),
            "needs_user_action": blocked,
        }

    @staticmethod
    def _parse_vehicle_details(subject_name: str, prompt_text: str = "") -> tuple[str, str, str]:
        """Return (vehicle_kind: 'bike'|'car', brand, model) from subject/prompt."""
        combined = f"{subject_name} {prompt_text}".lower()
        is_bike = bool(
            re.search(
                r"\b(bike|bikes|superbike|motorcycle|motorbike|ducati|kawasaki|yamaha|ktm|harley|triumph|aprilia|hayabusa|ninja|r15|f450\w*|s1000\w*|panigale|cbr\w*)\b",
                combined,
            )
        )
        noise_re = re.compile(
            r"\b(make|create|generate|ratio|asmr|unboxing|showcase|video|videos|short|shorts|9:16|16:9|"
            r"bike|bikes|superbike|motorcycle|motorbike|car|cars|luxury|vehicle|"
            r"in|on|to|of|for|and|with|as|the|this|my|a|an|please|"
            r"google|flow|floe|tool|remove|watermark|download|hero|shot|post|publish|upload|"
            r"youtube|channel|private|public|unlisted)\b",
            re.I,
        )

        def _extract_parts(raw: str) -> list[str]:
            cleaned = noise_re.sub(" ", raw or "")
            cleaned = re.sub(r"[^\w\s\-]+", " ", cleaned)
            return [p for p in cleaned.split() if p]

        parts = _extract_parts(subject_name)
        if len(parts) < 2 and prompt_text:
            prompt_parts = _extract_parts(prompt_text)
            if len(prompt_parts) >= 2:
                parts = prompt_parts
        brand = parts[0] if parts else ("BMW" if "bmw" in combined else "Custom")
        model = " ".join(parts[1:]) if len(parts) > 1 else brand
        return ("bike" if is_bike else "car"), brand, model

    async def _find_flow_app_iframe(self) -> dict[str, Any] | None:
        port = get_settings().chrome_debug_port
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                targets = (await client.get(f"http://127.0.0.1:{port}/json/list")).json()
        except Exception:
            return None
        for t in targets:
            if t.get("type") != "iframe" or "scf.usercontent.goog" not in (t.get("url") or ""):
                continue
            ws_url = t.get("webSocketDebuggerUrl")
            if not ws_url:
                continue
            try:
                has_form = await self._cdp_eval(
                    ws_url,
                    "Boolean(document.querySelector('input[placeholder=\"Brand\"], button') && /Generate ASMR|Workflow Style|Vehicle Configuration/i.test(document.body?.innerText || ''))",
                )
                if has_form:
                    return t
            except Exception:
                continue
        return None

    async def get_flow_video_status(self, prev_video_src: str = "") -> tuple[str, bool]:
        """Return (new_video_src_if_ready, download_button_ready) from the active Flow app iframe."""
        try:
            iframe = await self._find_flow_app_iframe()
            if not iframe or not iframe.get("webSocketDebuggerUrl"):
                return "", False
            raw = await self._cdp_eval(
                iframe["webSocketDebuggerUrl"],
                """(() => {
                  const v = document.querySelector('video');
                  const src = (v && (v.src || v.currentSrc)) || '';
                  const btns = Array.from(document.querySelectorAll('button, a[download], a, [role="button"]'));
                  const generating = btns.some(el => el.disabled && /generat/i.test(el.innerText || ''));
                  const dlBtn = btns.find(el => {
                    if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                    const r = el.getBoundingClientRect();
                    if (!r.width || !r.height) return false;
                    const norm = (el.innerText || el.getAttribute('aria-label') || el.title || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                    return (
                      norm.includes('download hero shot') ||
                      norm.includes('download video') ||
                      norm === 'download' ||
                      norm.startsWith('download ')
                    );
                  });
                  return JSON.stringify({ src, dlReady: Boolean(dlBtn), generating });
                })()""",
            )
            info = json.loads(raw or "{}")
            src = (info.get("src") or "").strip()
            generating = bool(info.get("generating"))
            is_new_src = bool(src and src.startswith("http") and src != (prev_video_src or ""))
            dl_ready = bool(info.get("dlReady")) and not generating and (not prev_video_src or is_new_src)
            return (src if is_new_src else ""), dl_ready
        except Exception:
            return "", False

    DEFAULT_CHATGPT_SHARE_URL = "https://chatgpt.com/share/6b154261-9ef0-83ec-a2b1-47fbc8c3cde8?ogimg=plain"


    @staticmethod
    def parse_chatgpt_seo_package(raw_text: str, fallback_subject: str = "") -> dict[str, Any]:
        """Extract Title, Description, Hashtags, and Pinned Comment from ChatGPT's SEO response."""
        text = (raw_text or "").replace("\r\n", "\n").strip()
        # Strip UI labels like "Writing", "Message", "Copy", "Share"
        lines = [
            ln.strip()
            for ln in text.split("\n")
            if ln.strip() and ln.strip().lower() not in ("writing", "message", "copy", "copy response", "share")
        ]
        cleaned = "\n".join(lines)

        def _section(header_re: str, stop_re: str) -> str:
            m = re.search(
                rf"(?:^|\n)[^\n]*{header_re}[^\n]*\n(.*?)(?=(?:\n[^\n]*{stop_re}[^\n]*\n)|\Z)",
                cleaned,
                flags=re.IGNORECASE | re.DOTALL,
            )
            return m.group(1).strip() if m else ""

        raw_title = _section(r"\btitle\b", r"\b(?:description|hashtags?|tags|pinned\s*comment)\b")
        raw_desc = _section(r"\bdescription\b", r"\b(?:hashtags?|tags|pinned\s*comment)\b")
        raw_tags = _section(r"\bhashtags?\b", r"\b(?:pinned\s*comment)\b")
        raw_pinned = _section(r"\bpinned\s*comment\b", r"\b(?:end_of_all_sections_xyz)\b")

        title = re.sub(r"\s+", " ", raw_title).strip(" \"'*")
        if not title:
            base = (fallback_subject or "Diecast Unboxing").strip()
            title = f"{base} Diecast Unboxing | Satisfying ASMR Sounds #Shorts"
        if "#shorts" not in title.lower():
            title = f"{title[:90].rstrip()} #Shorts"
        else:
            title = title[:100]

        hashtags = re.findall(r"#([A-Za-z0-9_]+)", f"{raw_tags}\n{raw_desc}\n{cleaned}")
        seen_tags: list[str] = []
        for h in hashtags:
            if h.lower() not in {t.lower() for t in seen_tags}:
                seen_tags.append(h)
        if not any(t.lower() == "shorts" for t in seen_tags):
            seen_tags.append("Shorts")
        if not any(t.lower() == "asmr" for t in seen_tags):
            seen_tags.append("ASMR")

        desc = raw_desc.strip()
        if raw_tags and "#" in raw_tags and raw_tags.splitlines()[0].strip() not in desc:
            desc = f"{desc}\n\n{raw_tags}".strip() if desc else raw_tags
        if not desc:
            desc = f"{title}\n\n" + " ".join(f"#{t}" for t in seen_tags[:12])
        if "#shorts" not in desc.lower():
            desc = f"{desc}\n\n#Shorts"

        return {
            "title": title,
            "description": desc,
            "tags": seen_tags[:15],
            "pinned_comment": raw_pinned.strip(),
        }

    async def chrome_run_chatgpt_thumbnail_and_seo(
        self,
        chatgpt_url: str = DEFAULT_CHATGPT_SHARE_URL,
        subject_name: str = "",
        image_path: str = "",
        timeout_seconds: int = 180,
    ) -> dict[str, Any]:
        """Open ChatGPT thread, generate & download 9:16 thumbnail, fetch Title/Description/Hashtags, and close tab."""
        target_url = (chatgpt_url or DEFAULT_CHATGPT_SHARE_URL).strip()
        tab = await self._open_cdp_tab(target_url)
        tab_id = tab.get("id", "")
        ws_url = tab.get("webSocketDebuggerUrl", "")
        if not tab_id or not ws_url:
            return {"ok": False, "error": "Could not open ChatGPT tab via CDP.", "tab_closed": False}

        async def _send_prompt(prompt_text: str) -> bool:
            focused = await self._cdp_eval(
                ws_url,
                """(() => {
                  const ed = document.querySelector('#prompt-textarea, textarea[placeholder*="Ask"], div[contenteditable="true"][id="prompt-textarea"], div[contenteditable="true"]');
                  if (!ed) return false;
                  ed.focus();
                  return true;
                })()""",
                user_gesture=True,
            )
            if not focused:
                return False
            async with websockets.connect(ws_url, open_timeout=4.0) as ws:
                await ws.send(json.dumps({"id": 1, "method": "Input.insertText", "params": {"text": prompt_text}}))
                await asyncio.wait_for(ws.recv(), timeout=3.0)
            await asyncio.sleep(0.35)
            sent = await self._cdp_eval(
                ws_url,
                """(() => {
                  const btn = document.querySelector('button[data-testid="send-button"], button[aria-label*="Send"], button[type="submit"]');
                  if (btn && !btn.disabled) { btn.click(); return true; }
                  return false;
                })()""",
                user_gesture=True,
            )
            if not sent:
                async with websockets.connect(ws_url, open_timeout=4.0) as ws:
                    for idx, etype in enumerate(("rawKeyDown", "keyUp"), start=10):
                        await ws.send(json.dumps({
                            "id": idx,
                            "method": "Input.dispatchKeyEvent",
                            "params": {"type": etype, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
                        }))
                        await asyncio.wait_for(ws.recv(), timeout=2.0)
            return True

        try:
            # 1. Wait for ChatGPT page + check login state
            ready = False
            needs_login = False
            for _ in range(16):
                await asyncio.sleep(0.5)
                state_raw = await self._cdp_eval(
                    ws_url,
                    """(() => {
                      const cont = Array.from(document.querySelectorAll('button, a')).find(x => /continue this conversation/i.test(x.innerText || ''));
                      if (cont) { cont.click(); return JSON.stringify({ state: 'continuing' }); }
                      const loginBtn = Array.from(document.querySelectorAll('button')).find(x => /^log in$/i.test((x.innerText || '').trim()));
                      const hasEd = Boolean(document.querySelector('#prompt-textarea, div[contenteditable="true"], textarea'));
                      return JSON.stringify({ state: hasEd ? 'ready' : 'loading', login: Boolean(loginBtn) });
                    })()""",
                    user_gesture=True,
                )
                st = json.loads(state_raw or "{}")
                if st.get("state") == "ready":
                    ready = True
                    needs_login = bool(st.get("login"))
                    break
            if not ready or needs_login:
                return {
                    "ok": False,
                    "needs_login": True,
                    "error": "Please log in to chatgpt.com in Jennifer's Chrome window once so Jennifer can generate thumbnails and SEO metadata.",
                    "tab_id": tab_id,
                    "tab_closed": False,
                }

            # 2. Attach vehicle photo if provided
            if image_path and Path(image_path).exists():
                abs_img = str(Path(image_path).resolve())
                try:
                    async with websockets.connect(ws_url, open_timeout=5.0) as ws:
                        await ws.send(json.dumps({"id": 1, "method": "DOM.enable"}))
                        await asyncio.wait_for(ws.recv(), timeout=3.0)
                        await ws.send(json.dumps({"id": 2, "method": "DOM.getDocument", "params": {"depth": -1, "pierce": True}}))
                        doc_msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=4.0))
                        root_id = (doc_msg.get("result") or {}).get("root", {}).get("nodeId")
                        if root_id:
                            await ws.send(json.dumps({"id": 3, "method": "DOM.querySelector", "params": {"nodeId": root_id, "selector": "input[type='file']"}}))
                            q_msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                            file_node_id = (q_msg.get("result") or {}).get("nodeId")
                            if file_node_id:
                                await ws.send(json.dumps({"id": 4, "method": "DOM.setFileInputFiles", "params": {"nodeId": file_node_id, "files": [abs_img]}}))
                                await asyncio.wait_for(ws.recv(), timeout=3.0)
                    await asyncio.sleep(1.2)
                except Exception:
                    pass

            # Baseline counts before sending Thumbnail prompt
            base_raw = await self._cdp_eval(
                ws_url,
                "JSON.stringify({ dlCount: document.querySelectorAll('button[aria-label=\"Download image\"]').length, msgCount: document.querySelectorAll('[data-message-author-role=\"assistant\"]').length })",
            )
            base = json.loads(base_raw or "{}")
            init_dl = int(base.get("dlCount", 0))
            init_msgs = int(base.get("msgCount", 0))

            # 3. Prompt 1: Generate 9:16 viral thumbnail
            thumb_prompt = f"Next diecast unboxing is {subject_name or 'this miniature vehicle'} give me viral Thumbnail for it same 9:16 ratio"
            if not await _send_prompt(thumb_prompt):
                await self._close_cdp_tab(tab_id)
                return {"ok": False, "error": "ChatGPT composer not found.", "tab_closed": True}

            thumbnail_downloaded = False
            deadline = time.monotonic() + max(45, timeout_seconds - 45)
            while time.monotonic() < deadline:
                await asyncio.sleep(2.5)
                chk = json.loads(
                    (
                        await self._cdp_eval(
                            ws_url,
                            """(() => {
                              const dlBtns = document.querySelectorAll('button[aria-label="Download image"]');
                              const streaming = Boolean(document.querySelector('button[data-testid="stop-button"]'));
                              return JSON.stringify({ dlCount: dlBtns.length, streaming });
                            })()""",
                        )
                    )
                    or "{}"
                )
                if int(chk.get("dlCount", 0)) > init_dl and not chk.get("streaming"):
                    clicked_dl = await self._cdp_eval(
                        ws_url,
                        """(() => {
                          const dlBtns = Array.from(document.querySelectorAll('button[aria-label="Download image"]'));
                          const last = dlBtns[dlBtns.length - 1];
                          if (last) { last.click(); return true; }
                          return false;
                        })()""",
                        user_gesture=True,
                    )
                    thumbnail_downloaded = bool(clicked_dl)
                    await asyncio.sleep(2.0)
                    break

            # 4. Prompt 2: Title, Description, Hashtags & Pinned comment
            msg_count_before_seo = int(
                json.loads(
                    (await self._cdp_eval(ws_url, "JSON.stringify({ n: document.querySelectorAll('[data-message-author-role=\"assistant\"]').length })"))
                    or "{}"
                ).get("n", init_msgs)
            )
            await _send_prompt("Give me Title, Description and hashtags and pinned comment")

            seo_raw = ""
            seo_deadline = time.monotonic() + 60.0
            while time.monotonic() < seo_deadline:
                await asyncio.sleep(2.0)
                seo_chk = json.loads(
                    (
                        await self._cdp_eval(
                            ws_url,
                            """(() => {
                              const msgs = Array.from(document.querySelectorAll('[data-message-author-role="assistant"]'));
                              const streaming = Boolean(document.querySelector('button[data-testid="stop-button"]'));
                              const lastText = msgs.length ? (msgs[msgs.length - 1].innerText || '') : '';
                              return JSON.stringify({ n: msgs.length, streaming, lastText });
                            })()""",
                        )
                    )
                    or "{}"
                )
                if int(seo_chk.get("n", 0)) > msg_count_before_seo and not seo_chk.get("streaming") and seo_chk.get("lastText"):
                    seo_raw = seo_chk["lastText"]
                    break

            parsed = self.parse_chatgpt_seo_package(seo_raw, fallback_subject=subject_name)
            closed = await self._close_cdp_tab(tab_id)
            return {
                "ok": bool(seo_raw or thumbnail_downloaded),
                "thumbnail_downloaded": thumbnail_downloaded,
                "tab_closed": closed,
                **parsed,
            }
        except Exception as exc:
            closed = await self._close_cdp_tab(tab_id)
            return {"ok": False, "error": str(exc), "tab_closed": closed}

    async def close_flow_tab(self, tab_id: str = "") -> bool:
        """Close the Google Flow tab once the generated Hero Shot video has finished downloading."""
        try:
            pages = await self._get_cdp_pages()
            if tab_id:
                target = next((p for p in pages if p.get("id") == tab_id), None)
                url = (target or {}).get("url") or ""
                if "127.0.0.1:8000" not in url and "localhost:8000" not in url:
                    if await self._close_cdp_tab(tab_id):
                        return True
            closed_any = False
            for p in pages:
                url = (p.get("url") or "").lower()
                if "flow.google.com" in url and p.get("id"):
                    if await self._close_cdp_tab(p["id"]):
                        closed_any = True
            return closed_any
        except Exception:
            return False

    async def click_flow_download_if_ready(self) -> bool:
        """Click a Download button inside the active Flow app iframe (or Flow page) once video generation completes."""
        iframe = await self._find_flow_app_iframe()
        targets: list[str] = []
        if iframe and iframe.get("webSocketDebuggerUrl"):
            targets.append(iframe["webSocketDebuggerUrl"])
        for p in await self._get_cdp_pages():
            if "flow.google.com/project/" in (p.get("url") or "") and p.get("webSocketDebuggerUrl"):
                targets.append(p["webSocketDebuggerUrl"])
        for ws_url in targets:
            try:
                clicked = await self._cdp_eval(
                    ws_url,
                    """(() => {
                      const els = Array.from(document.querySelectorAll('button, a[download], a, [role="button"]'));
                      const dl = els.find(el => {
                        if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                        const r = el.getBoundingClientRect();
                        if (!r.width || !r.height) return false;
                        const norm = (el.innerText || el.getAttribute('aria-label') || el.title || '')
                          .replace(/\\s+/g, ' ')
                          .trim()
                          .toLowerCase();
                        return (
                          norm.includes('download hero shot') ||
                          norm.includes('download video') ||
                          norm === 'download' ||
                          norm.startsWith('download ') ||
                          (el.tagName === 'A' && el.hasAttribute('download'))
                        );
                      });
                      if (dl) { dl.click(); return true; }
                      return false;
                    })()""",
                    user_gesture=True,
                )
                if clicked:
                    return True
            except Exception:
                continue
        return False

    async def chrome_prepare_flow_tool(
        self,
        flow_url: str,
        image_path: str = "",
        prompt_text: str = "",
        aspect_ratio: str = "9:16",
        subject_name: str = "",
    ) -> dict[str, Any]:
        """Open Flow tool -> Try in project -> Dec 06 -> Open -> first pinned tool -> fill Flow app iframe -> Generate ASMR Unboxing."""
        pages = await self._get_cdp_pages()
        existing_proj = next((p for p in pages if "flow.google.com/project/" in (p.get("url") or "")), None)
        if existing_proj:
            await self._activate_tab(existing_proj["id"])
            nav = {
                "opened_in_chrome": True,
                "cdp_connected": True,
                "tab_id": existing_proj["id"],
                "url": existing_proj.get("url", ""),
                "title": existing_proj.get("title", ""),
            }
            tab = existing_proj
        else:
            nav = await self.chrome_navigate_and_read(flow_url, wait_seconds=3.5, reuse_tab=True)
            if not nav.get("cdp_connected"):
                return {**nav, "file_attached": False, "ratio_selected": False, "prompt_filled": False, "generate_clicked": False}
            pages = await self._get_cdp_pages()
            tab = self._find_reusable_tab(pages, flow_url) or (await self._pick_tab(nav.get("tab_id", ""), exclude_jennifer=True))

        if not tab or not tab.get("webSocketDebuggerUrl"):
            return {**nav, "file_attached": False, "ratio_selected": False, "prompt_filled": False, "generate_clicked": False}

        ws_url = tab["webSocketDebuggerUrl"]

        async def _cdp_click_coords(target_ws: str, x: float, y: float) -> None:
            async with websockets.connect(target_ws, open_timeout=4.0) as ws:
                for idx, etype in enumerate(("mouseMoved", "mousePressed", "mouseReleased"), start=1):
                    p: dict[str, Any] = {"type": etype, "x": float(x), "y": float(y)}
                    if etype != "mouseMoved":
                        p["button"] = "left"
                        p["clickCount"] = 1
                    await ws.send(json.dumps({"id": idx, "method": "Input.dispatchMouseEvent", "params": p}))
                    await asyncio.wait_for(ws.recv(), timeout=3.0)

        # 0. Handle "Try in a project" -> "Dec 06" -> "Open" if on shared-tool gate
        try:
            for _ in range(10):
                probe = json.loads(
                    (
                        await self._cdp_eval(
                            ws_url,
                            """(() => {
                              if (location.pathname.includes('/project/')) return JSON.stringify({ state: 'project' });
                              const tryBtn = Array.from(document.querySelectorAll('button, [role="button"]')).find(el => /try in a project/i.test(el.innerText || el.getAttribute('aria-label') || ''));
                              if (tryBtn) {
                                const r = tryBtn.getBoundingClientRect();
                                if (r.width > 0 && r.height > 0) return JSON.stringify({ state: 'try', x: r.left + r.width/2, y: r.top + r.height/2 });
                              }
                              return JSON.stringify({ state: 'loading' });
                            })()""",
                        )
                    )
                    or "{}"
                )
                if probe.get("state") == "project":
                    break
                if probe.get("state") == "try":
                    await _cdp_click_coords(ws_url, probe["x"], probe["y"])
                    await asyncio.sleep(2.0)
                    break
                await asyncio.sleep(0.5)

            for _ in range(10):
                proj = json.loads(
                    (
                        await self._cdp_eval(
                            ws_url,
                            """(() => {
                              if (location.pathname.includes('/project/')) return JSON.stringify({ state: 'project' });
                              const all = Array.from(document.querySelectorAll('button, [role="button"], [role="option"], [role="menuitem"], [role="listitem"], [role="radio"], label, li, div, span'));
                              let pick = null, bestArea = Infinity;
                              for (const el of all) {
                                const r = el.getBoundingClientRect();
                                if (!r.width || !r.height || r.height > 90) continue;
                                const t = (el.innerText || el.getAttribute('aria-label') || '').trim();
                                if (/^dec(?:ember)?\\s*0?6\\b/i.test(t) && r.width * r.height < bestArea) {
                                  bestArea = r.width * r.height;
                                  pick = r;
                                }
                              }
                              if (pick) return JSON.stringify({ state: 'pick', x: pick.left + pick.width/2, y: pick.top + pick.height/2 });
                              return JSON.stringify({ state: 'waiting' });
                            })()""",
                        )
                    )
                    or "{}"
                )
                if proj.get("state") == "project":
                    break
                if proj.get("state") == "pick":
                    await _cdp_click_coords(ws_url, proj["x"], proj["y"])
                    await asyncio.sleep(0.5)
                    open_btn = json.loads(
                        (
                            await self._cdp_eval(
                                ws_url,
                                """(() => {
                                  const b = Array.from(document.querySelectorAll('button, [role="button"]')).find(el => /^open$/i.test((el.innerText || el.getAttribute('aria-label') || '').trim()));
                                  if (!b) return JSON.stringify({ found: false });
                                  const r = b.getBoundingClientRect();
                                  return JSON.stringify({ found: r.width > 0 && r.height > 0, x: r.left + r.width/2, y: r.top + r.height/2 });
                                })()""",
                            )
                        )
                        or "{}"
                    )
                    if open_btn.get("found"):
                        await _cdp_click_coords(ws_url, open_btn["x"], open_btn["y"])
                    await asyncio.sleep(3.5)
                    break
                await asyncio.sleep(0.5)
        except Exception:
            pass

        # 1. Click the first pinned tool under Tools if the Flow app iframe isn't already open
        app_iframe = await self._find_flow_app_iframe()
        if not app_iframe:
            try:
                pinned = json.loads(
                    (
                        await self._cdp_eval(
                            ws_url,
                            """(() => {
                              const btns = Array.from(document.querySelectorAll('button, [role="button"]'));
                              const firstPinned = btns.find(el => /miniature asmr/i.test(el.getAttribute('aria-label') || el.innerText || '') && /push_pin/i.test(el.innerText || ''));
                              if (!firstPinned) return JSON.stringify({ found: false });
                              const r = firstPinned.getBoundingClientRect();
                              return JSON.stringify({ found: r.width > 0 && r.height > 0, x: r.left + Math.min(80, r.width/2), y: r.top + r.height/2 });
                            })()""",
                        )
                    )
                    or "{}"
                )
                if pinned.get("found"):
                    await _cdp_click_coords(ws_url, pinned["x"], pinned["y"])
            except Exception:
                pass
            for _ in range(24):
                await asyncio.sleep(0.5)
                app_iframe = await self._find_flow_app_iframe()
                if app_iframe:
                    break

        if not app_iframe or not app_iframe.get("webSocketDebuggerUrl"):
            return {**nav, "file_attached": False, "ratio_selected": False, "prompt_filled": False, "generate_clicked": False}

        frame_ws = app_iframe["webSocketDebuggerUrl"]
        veh_kind, brand, model = self._parse_vehicle_details(subject_name or prompt_text, prompt_text)

        # 2. Attach photo via Match Real Car Photo -> parent "Select media" dialog -> Upload media
        file_attached = False
        if image_path and Path(image_path).exists():
            abs_img = str(Path(image_path).resolve())
            img_name = Path(image_path).name
            try:
                # Clear existing attached reference photo if "close" button replaced "Match Real Car Photo"
                cleared_old = await self._cdp_eval(
                    frame_ws,
                    """(() => {
                      const hasMatch = Array.from(document.querySelectorAll('button, [role=button]')).some(x => /match real car photo/i.test(x.innerText || ''));
                      if (hasMatch) return false;
                      const closeBtn = Array.from(document.querySelectorAll('button, [role=button]')).find(x => (x.innerText || '').trim().toLowerCase() === 'close');
                      if (closeBtn) { closeBtn.click(); return true; }
                      return false;
                    })()""",
                    user_gesture=True,
                )
                if cleared_old:
                    await asyncio.sleep(0.4)

                clicked_match = await self._cdp_eval(
                    frame_ws,
                    "(() => { const b = Array.from(document.querySelectorAll('button, label, [role=button]')).find(x => /match real car photo/i.test(x.innerText || '')); if(b){ b.click(); return true; } return false; })()",
                    user_gesture=True,
                )
                if clicked_match:
                    dialog_open = False
                    for _ in range(12):
                        await asyncio.sleep(0.25)
                        dialog_open = bool(
                            await self._cdp_eval(
                                ws_url,
                                "Boolean(document.querySelector('[role=dialog] button'))",
                            )
                        )
                        if dialog_open:
                            break
                    if dialog_open:
                        async with websockets.connect(ws_url, open_timeout=5.0) as pws:
                            await pws.send(json.dumps({"id": 10, "method": "Page.enable"}))
                            await pws.send(json.dumps({"id": 11, "method": "Page.setInterceptFileChooserDialog", "params": {"enabled": True}}))
                            await asyncio.sleep(0.2)
                            while True:
                                try:
                                    await asyncio.wait_for(pws.recv(), timeout=0.15)
                                except asyncio.TimeoutError:
                                    break
                            await pws.send(json.dumps({
                                "id": 12,
                                "method": "Runtime.evaluate",
                                "params": {
                                    "expression": "(() => { const b = Array.from(document.querySelectorAll('[role=dialog] button')).find(x => /upload media/i.test(x.innerText || '')); if(b){ b.click(); return true; } return false; })()",
                                    "returnByValue": True,
                                    "userGesture": True,
                                },
                            }))
                            for _ in range(12):
                                evt = json.loads(await asyncio.wait_for(pws.recv(), timeout=3.0))
                                if evt.get("method") == "Page.fileChooserOpened":
                                    backend_id = (evt.get("params") or {}).get("backendNodeId")
                                    if backend_id:
                                        await pws.send(json.dumps({"id": 13, "method": "DOM.setFileInputFiles", "params": {"backendNodeId": backend_id, "files": [abs_img]}}))
                                        for _ in range(6):
                                            ack = json.loads(await asyncio.wait_for(pws.recv(), timeout=3.0))
                                            if ack.get("id") == 13:
                                                file_attached = "error" not in ack
                                                break
                                    break
                            await pws.send(json.dumps({"id": 14, "method": "Page.setInterceptFileChooserDialog", "params": {"enabled": False}}))
                            try:
                                await asyncio.wait_for(pws.recv(), timeout=1.5)
                            except asyncio.TimeoutError:
                                pass
                        if file_attached:
                            await asyncio.sleep(1.5)
                            for _ in range(12):
                                added = await self._cdp_eval(
                                    ws_url,
                                    f"""(() => {{
                                      const dlg = document.querySelector('[role=dialog]');
                                      if (!dlg) return 'closed';
                                      const name = {json.dumps(img_name.lower())};
                                      const btns = Array.from(dlg.querySelectorAll('button, [role=button]'));
                                      const mediaBtn = btns.find(b => (b.innerText || '').toLowerCase().includes(name))
                                        || btns.find(b => !/upload media|add media|close|cancel/i.test(b.innerText || '') && b.querySelector('img'));
                                      if (mediaBtn) mediaBtn.click();
                                      const addBtn = btns.find(b => /^add media$/i.test((b.innerText || '').trim()) && !b.disabled);
                                      if (addBtn) {{ addBtn.click(); return 'clicked'; }}
                                      return 'waiting';
                                    }})()""",
                                    user_gesture=True,
                                )
                                if added in ("clicked", "closed"):
                                    break
                                await asyncio.sleep(0.5)
                            await asyncio.sleep(0.7)
            except Exception:
                pass

        # Capture any pre-existing video URL BEFORE clicking Generate so the watcher only grabs the NEW video
        prev_video_src = ""
        try:
            prev_video_src = str(
                (await self._cdp_eval(frame_ws, "document.querySelector('video')?.src || document.querySelector('video')?.currentSrc || ''")) or ""
            ).strip()
        except Exception:
            prev_video_src = ""

        # 3. Select Vehicle Type (Superbike vs Car), fill Brand & Model, CLEAR Paint Color, select Vertical (9:16), click Generate ASMR Unboxing
        ratio_selected = False
        prompt_filled = False
        generate_clicked = False
        try:
            dd_opened = await self._cdp_eval(
                frame_ws,
                "(() => { const b = Array.from(document.querySelectorAll('button, [role=button]')).find(x => /vehicle type|luxury car|superbike|f1 car|military|jet/i.test(x.innerText || '')); if(b){ b.click(); return true; } return false; })()",
                user_gesture=True,
            )
            if dd_opened:
                await asyncio.sleep(0.35)
                opt_re = "(superbike|motorcycle|motorbike|bike)" if veh_kind == "bike" else "luxury car"
                await self._cdp_eval(
                    frame_ws,
                    f"(() => {{ const opt = Array.from(document.querySelectorAll('[role=option], [role=menuitem], li, button')).find(x => /{opt_re}/i.test(x.innerText || '')); if(opt){{ opt.click(); return true; }} return false; }})()",
                    user_gesture=True,
                )
                await asyncio.sleep(0.3)

            fill_js = f"""(() => {{
              const setVal = (el, val) => {{
                if (!el) return false;
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
                if (setter) setter.call(el, val);
                else el.value = val;
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                return true;
              }};
              const bOk = setVal(document.querySelector('input[placeholder="Brand"]'), {json.dumps(brand)});
              const mOk = setVal(document.querySelector('input[placeholder="Model"]'), {json.dumps(model)});
              setVal(document.querySelector('input[placeholder="Paint Color"]'), '');
              let ratioOk = false;
              const btns = Array.from(document.querySelectorAll('button, [role="button"]'));
              const vBtn = btns.find(el => /\\bvertical\\b|9:16/i.test(el.innerText || el.getAttribute('aria-label') || ''));
              if (vBtn) {{ vBtn.click(); ratioOk = true; }}
              return JSON.stringify({{ filled: Boolean(bOk || mOk), ratioOk }});
            }})()"""
            f_res = json.loads((await self._cdp_eval(frame_ws, fill_js, user_gesture=True)) or "{}")
            prompt_filled = bool(f_res.get("filled"))
            ratio_selected = bool(f_res.get("ratioOk"))
            await asyncio.sleep(0.35)

            generate_clicked = bool(
                await self._cdp_eval(
                    frame_ws,
                    """(() => {
                      const b = Array.from(document.querySelectorAll('button, [role="button"]')).find(el => /generate asmr unboxing/i.test(el.innerText || el.getAttribute('aria-label') || ''));
                      if (!b || b.disabled) return false;
                      b.click();
                      return true;
                    })()""",
                    user_gesture=True,
                )
            )
        except Exception:
            pass

        return {
            **nav,
            "vehicle_type": veh_kind,
            "brand": brand,
            "model": model,
            "color_cleared": True,
            "file_attached": file_attached,
            "ratio_selected": ratio_selected,
            "prompt_filled": prompt_filled,
            "generate_clicked": generate_clicked,
            "prev_video_src": prev_video_src,
        }

    async def web_search(self, query: str, limit: int = 6) -> dict[str, Any]:
        """Fast autonomous web search via Wikipedia Search, Google News RSS, and StackExchange (zero API keys)."""
        clean_q = query.strip()
        if not clean_q:
            return {"query": "", "results": []}

        results: list[dict[str, str]] = []
        hdr_browser = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
        }
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            # 1. Wikipedia Search API (accurate encyclopedic knowledge with snippets)
            try:
                w = await client.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": clean_q,
                        "srlimit": min(3, limit),
                        "format": "json",
                    },
                    headers={"User-Agent": "JenniferAssistant/1.0 (local personal companion)"},
                )
                if w.status_code == 200:
                    for item in w.json().get("query", {}).get("search", []):
                        title = item.get("title", "")
                        if not title:
                            continue
                        snip = html.unescape(re.sub(r"<[^>]+>", "", item.get("snippet", ""))).strip()
                        results.append(
                            {
                                "title": f"{title} — Wikipedia",
                                "url": f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
                                "snippet": snip[:280],
                                "source": "wikipedia",
                            }
                        )
            except Exception:
                pass

            # 2. Google News RSS (live current web articles & updates)
            try:
                gn = await client.get(
                    "https://news.google.com/rss/search",
                    params={"q": clean_q, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"},
                    headers=hdr_browser,
                )
                if gn.status_code == 200 and "<item>" in gn.text:
                    root = ET.fromstring(gn.text)
                    for item in root.findall(".//item")[:limit]:
                        title = (item.findtext("title") or "").strip()
                        link = (item.findtext("link") or "").strip()
                        pub = (item.findtext("pubDate") or "").strip()
                        if title and link:
                            results.append(
                                {
                                    "title": title,
                                    "url": link,
                                    "snippet": pub[:60] if pub else "Google News result",
                                    "source": "google_news",
                                }
                            )
            except Exception:
                pass

            # 3. StackOverflow / StackExchange supplement when technical/short on results
            if len(results) < limit:
                try:
                    se = await client.get(
                        "https://api.stackexchange.com/2.3/search/advanced",
                        params={
                            "order": "desc",
                            "sort": "relevance",
                            "q": clean_q,
                            "site": "stackoverflow",
                            "pagesize": max(1, limit - len(results)),
                        },
                        headers={"User-Agent": "JenniferAssistant/1.0"},
                    )
                    if se.status_code == 200:
                        for it in se.json().get("items") or []:
                            t = html.unescape(it.get("title", ""))
                            u = it.get("link", "")
                            if t and u:
                                results.append(
                                    {
                                        "title": f"{t} — Stack Overflow",
                                        "url": u,
                                        "snippet": f"Score: {it.get('score', 0)} · Answers: {it.get('answer_count', 0)}",
                                        "source": "stackoverflow",
                                    }
                                )
                except Exception:
                    pass

        return {
            "query": clean_q,
            "count": len(results[:limit]),
            "results": results[:limit],
        }

    async def fetch_webpage(self, url: str) -> dict[str, Any]:
        """Fetch and extract readable text from a public web page."""
        clean_url = url.strip()
        parsed = urlparse(clean_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("Only public http:// or https:// URLs can be fetched.")
        if parsed.hostname in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            raise ValueError("Refusing to fetch local loopback URLs.")

        hdr = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
        }
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            resp = await client.get(clean_url, headers=hdr)
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "")
            if "html" not in ctype and "text" not in ctype and "xml" not in ctype:
                return {"url": str(resp.url), "title": "", "text": f"[{ctype}] non-text content"}
            parser = _VisibleTextParser()
            parser.feed(resp.text[:250_000])
            title = " ".join("".join(parser.title_parts).split())
            text = re.sub(r"\n{3,}", "\n\n", "".join(parser.text_parts)).strip()
            return {
                "url": str(resp.url),
                "title": title[:200],
                "text": text[:4000],
            }
