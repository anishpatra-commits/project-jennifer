import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes import planner_service, rag_store, rag_watcher, router
from app.core.config import ROOT_DIR, get_settings
from app.core.database import init_db
from app.providers.stt_provider import warm_stt_model
from app.services.ws_manager import ws_manager


async def _reminder_worker() -> None:
    """Background loop checking due reminders and pushing live in-app notifications."""
    while True:
        try:
            due = planner_service.pop_due_reminders()
            for rem in due:
                await ws_manager.broadcast("reminder_fired", rem)
        except Exception:
            pass
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    task = asyncio.create_task(_reminder_worker())
    warm_task = None
    rag_task = None
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        warm_task = asyncio.create_task(asyncio.to_thread(warm_stt_model))
        if settings.rag_enabled and settings.rag_auto_watch:
            rag_task = asyncio.create_task(asyncio.to_thread(rag_watcher.start, True))
    try:
        yield
    finally:
        task.cancel()
        if warm_task:
            warm_task.cancel()
        if rag_task:
            rag_task.cancel()
        rag_watcher.stop()
        rag_store.close()
        try:
            await task
        except asyncio.CancelledError:
            pass


settings = get_settings()

app = FastAPI(
    title="Jennifer — Autonomous Personal AI Companion",
    version="0.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)

frontend_dir = Path(ROOT_DIR) / "frontend"
if frontend_dir.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
