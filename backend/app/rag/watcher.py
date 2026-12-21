"""Live filesystem watcher (watchdog) with content_hash diffing for Hybrid RAG."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import queue
import threading
import time
from typing import Any

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from app.rag.ingestion import compute_file_hash, get_rag_storage_dirs, ingest_file, should_index_file
from app.rag.store import HybridVectorStore


class _StorageChangeHandler(FileSystemEventHandler):
    def __init__(self, on_upsert: Any, on_delete: Any):
        super().__init__()
        self._on_upsert = on_upsert
        self._on_delete = on_delete

    def on_created(self, event: Any) -> None:
        if not event.is_directory:
            self._on_upsert(Path(event.src_path))

    def on_modified(self, event: Any) -> None:
        if not event.is_directory:
            self._on_upsert(Path(event.src_path))

    def on_deleted(self, event: Any) -> None:
        if not event.is_directory:
            self._on_delete(Path(event.src_path))

    def on_moved(self, event: Any) -> None:
        if not event.is_directory:
            self._on_delete(Path(event.src_path))
            self._on_upsert(Path(event.dest_path))


class StorageSyncWatcher:
    """Keeps Qdrant synchronized with local storage folders via watchdog + SHA-256 diffing."""

    def __init__(self, store: HybridVectorStore, watch_dirs: list[Path] | None = None):
        self.store = store
        self.watch_dirs = watch_dirs if watch_dirs is not None else get_rag_storage_dirs()
        self._queue: queue.Queue[tuple[str, Path]] = queue.Queue()
        self._observer: Any = None
        self._worker: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._hash_cache: dict[str, str] = {}
        self.last_sync_at: str | None = None
        self.last_error: str = ""
        self.running: bool = False

    def _enqueue_upsert(self, path: Path) -> None:
        if path.suffix:
            self._queue.put(("upsert", path))

    def _enqueue_delete(self, path: Path) -> None:
        self._queue.put(("delete", path))

    def sync_file(self, path: Path, force: bool = False) -> dict[str, Any]:
        resolved = str(path.resolve()) if path.exists() else str(path)
        if not should_index_file(path):
            return {"file": resolved, "action": "skipped"}

        new_hash = compute_file_hash(path)
        old_hash = self._hash_cache.get(resolved)
        if not force and old_hash == new_hash:
            return {"file": resolved, "action": "unchanged"}

        self.store.delete_by_file_path(resolved)
        records = ingest_file(path, roots=self.watch_dirs, content_hash=new_hash)
        upserted = self.store.upsert_chunks(records)
        self._hash_cache[resolved] = new_hash
        self.last_sync_at = datetime.now(timezone.utc).isoformat()
        return {"file": resolved, "action": "indexed", "chunks": upserted}

    def remove_file(self, path: Path) -> dict[str, Any]:
        raw = str(path)
        resolved = str(path.resolve()) if path.exists() else raw
        self.store.delete_by_file_path(resolved)
        if raw != resolved:
            self.store.delete_by_file_path(raw)
        self._hash_cache.pop(resolved, None)
        self._hash_cache.pop(raw, None)
        self.last_sync_at = datetime.now(timezone.utc).isoformat()
        return {"file": resolved, "action": "deleted"}

    def sync_all(self, force: bool = False) -> dict[str, Any]:
        """Incrementally index all supported files and prune deleted files."""
        with self._lock:
            existing_hashes = self.store.get_indexed_file_hashes()
            self._hash_cache.update(existing_hashes)

            seen_paths: set[str] = set()
            indexed = 0
            unchanged = 0
            deleted = 0
            total_chunks = 0

            for root in self.watch_dirs:
                if not root.exists():
                    continue
                for p in root.rglob("*"):
                    if not should_index_file(p):
                        continue
                    resolved = str(p.resolve())
                    seen_paths.add(resolved)
                    res = self.sync_file(p, force=force)
                    if res["action"] == "indexed":
                        indexed += 1
                        total_chunks += int(res.get("chunks") or 0)
                    elif res["action"] == "unchanged":
                        unchanged += 1

            for old_path in list(self._hash_cache.keys()):
                if old_path not in seen_paths and not Path(old_path).exists():
                    self.remove_file(Path(old_path))
                    deleted += 1

            self.last_sync_at = datetime.now(timezone.utc).isoformat()
            return {
                "ok": True,
                "indexed_files": indexed,
                "unchanged_files": unchanged,
                "deleted_files": deleted,
                "chunks_upserted": total_chunks,
                "last_sync_at": self.last_sync_at,
            }

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                action, path = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                time.sleep(0.08)
                with self._lock:
                    if action == "delete":
                        self.remove_file(path)
                    else:
                        if path.exists():
                            self.sync_file(path, force=False)
                        else:
                            self.remove_file(path)
                self.last_error = ""
            except Exception as exc:
                self.last_error = str(exc)
            finally:
                self._queue.task_done()

    def start(self, initial_sync: bool = True) -> None:
        if self.running:
            return
        self._stop_event.clear()
        if initial_sync:
            try:
                self.sync_all(force=False)
            except Exception as exc:
                self.last_error = str(exc)

        handler = _StorageChangeHandler(self._enqueue_upsert, self._enqueue_delete)
        obs = Observer()
        for root in self.watch_dirs:
            root.mkdir(parents=True, exist_ok=True)
            obs.schedule(handler, str(root), recursive=True)
        obs.start()
        self._observer = obs
        self._worker = threading.Thread(target=self._worker_loop, daemon=True, name="rag-sync-worker")
        self._worker.start()
        self.running = True

    def stop(self) -> None:
        self._stop_event.set()
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=2.0)
            except Exception:
                pass
            self._observer = None
        if self._worker is not None:
            self._worker.join(timeout=2.0)
            self._worker = None
        self.running = False

    def get_status(self) -> dict[str, Any]:
        stats = self.store.get_stats()
        return {
            **stats,
            "watcher_running": self.running,
            "watching_dirs": [str(p) for p in self.watch_dirs],
            "last_sync_at": self.last_sync_at,
            "queue_depth": self._queue.qsize(),
            **({"last_error": self.last_error} if self.last_error else {}),
        }
