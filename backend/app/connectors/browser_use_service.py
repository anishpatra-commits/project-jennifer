from typing import Any

from app.core.config import get_settings
from app.providers.llm_provider import gemini_cooldown_remaining, get_stored_brain_config


class BrowserUseService:
    """Autonomous multi-step browser agent powered by browser-use + CDP Chrome or local Chromium."""

    @staticmethod
    def get_status() -> dict[str, Any]:
        try:
            import browser_use

            ver = getattr(browser_use, "__version__", "installed")
            return {"installed": True, "version": str(ver)}
        except Exception as exc:
            return {"installed": False, "error": str(exc)}

    def _build_llm(self):
        from browser_use import ChatGoogle, ChatOpenAI

        settings = get_settings()
        stored = get_stored_brain_config()
        gemini_key = (stored.get("gemini_api_key") or settings.gemini_api_key).strip()
        gemini_model = stored.get("gemini_model") or settings.gemini_model
        ollama_model = stored.get("ollama_model") or settings.ollama_model
        choice = (stored.get("llm_provider") or settings.llm_provider or "auto").lower()

        if choice in ("auto", "gemini") and gemini_key and gemini_cooldown_remaining() == 0:
            return ChatGoogle(model=gemini_model, api_key=gemini_key), f"gemini:{gemini_model}"
        return (
            ChatOpenAI(
                model=ollama_model,
                base_url=f"{settings.ollama_base_url.rstrip('/')}/v1",
                api_key="ollama",
            ),
            f"ollama:{ollama_model}",
        )

    async def run_task(
        self,
        task: str,
        max_steps: int = 12,
        use_existing_chrome: bool = True,
        headless: bool = False,
    ) -> dict[str, Any]:
        clean_task = (task or "").strip()
        if not clean_task:
            return {"ok": False, "error": "Provide a browser task description."}

        status = self.get_status()
        if not status.get("installed"):
            return {"ok": False, "error": f"browser-use not available: {status.get('error', '')}"}

        from browser_use import Agent, Browser
        import httpx

        settings = get_settings()
        port = settings.chrome_debug_port
        cdp_url: str | None = None
        if use_existing_chrome:
            try:
                async with httpx.AsyncClient(timeout=1.2) as client:
                    r = await client.get(f"http://127.0.0.1:{port}/json/version")
                    if r.status_code == 200:
                        cdp_url = f"http://127.0.0.1:{port}"
            except Exception:
                cdp_url = None

        llm, llm_label = self._build_llm()
        if cdp_url:
            browser = Browser(cdp_url=cdp_url, keep_alive=True)
        else:
            browser = Browser(headless=headless, keep_alive=False)

        try:
            agent = Agent(task=clean_task, llm=llm, browser=browser)
            history = await agent.run(max_steps=max(2, min(max_steps, 30)))
            final_text = ""
            if hasattr(history, "final_result"):
                res = history.final_result()
                final_text = str(res) if res is not None else ""
            urls = history.urls() if hasattr(history, "urls") else []
            return {
                "ok": True,
                "task": clean_task,
                "llm": llm_label,
                "attached_to_chrome_cdp": bool(cdp_url),
                "final_result": final_text or "Completed browser task.",
                "visited_urls": urls[:10] if isinstance(urls, list) else [],
            }
        except Exception as exc:
            return {
                "ok": False,
                "task": clean_task,
                "llm": llm_label,
                "attached_to_chrome_cdp": bool(cdp_url),
                "error": str(exc),
            }
        finally:
            if not cdp_url:
                try:
                    await browser.close()
                except Exception:
                    pass
