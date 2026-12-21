# Project Jennifer — Principal QA & AI Systems Audit Report

**Audit Date:** 2026-12-07  
**Workspace:** `<workspace-root>/project-jennifer`  
**Audit Mode:** Zero Code Modifications · Zero External Side Effects  

---

## 1. Overall Readiness Scorecard (0–100)

| Subsystem | Score | Status | Summary |
|---|---:|---|---|
| **Core Backend & Memory** | **82 / 100** | WORKING (with P0/P1 gaps) | 3-tier SQLite+FTS5 memory, 8-pass orchestrator, planner, and diagram engine work cleanly; lacks API auth and has plaintext DB secrets. |
| **Desktop Hybrid RAG** | **86 / 100** | WORKING (with P0 path gap) | Qdrant dense+BM25 RRF, FastEmbed ONNX, Cross-Encoder reranker, and `watchdog` live sync work; `storage_service` lacks `.env`/system path blocklist. |
| **External Search & Grounding** | **84 / 100** | WORKING | LangGraph 4-node Corrective RAG routes live queries to Gemini Grounding / Tavily / DDG / Wiki and refuses unanswerable prompts (`7453 ms`). |
| **Vision, Browser & Automation** | **62 / 100** | PARTIAL / FRAGILE | Chrome CDP, `browser_use` 1.0.9, and FFmpeg/PIL studio work; **OCR/Vision text extraction is MISSING** and `browser_use` lacks sensitive-window guards. |
| **Voice (STT / TTS / Wake) & HUD** | **85 / 100** | WORKING (minor fragility) | Groq Whisper + ONNX Whisper fallback, Edge TTS (URL-stripped), Live Dictation, Float Bar, and Liquid Glass HUD (`0` console errors) all work. |
| **Integrations & Bridges** | **72 / 100** | PARTIAL / FRAGILE | Google OAuth2 (Gmail/Calendar/Drive/YouTube) & WhatsApp Baileys bridge work; **Telephony is a stub**, **`read_sms` is missing**, and WhatsApp is disconnected. |
| **Security & Guardrails** | **54 / 100** | P0 GAPS PRESENT | PII redaction + `<UNTRUSTED_WEB_DATA>` sandbox exist, but **no API auth**, **wildcard CORS (`*`)**, **plaintext DB secrets**, and inconsistent file/browser approval gates. |
| **OVERALL READINESS** | **75 / 100** | **STRONG PROTOTYPE / PRE-PROD** | Core AI, RAG, Voice, and UI are functional and tested (`27/27` pytest pass); P0 security & approval-gate hardening needed before untrusted exposure. |

---

## 2. Live Non-Destructive Execution Telemetry

- **Static & Test Suite (`compileall`, `node --check`, `pytest`):** `py=0`, `js=0`, **`27 / 27` tests passed in `22.90s`** (`tests/test_rag.py` + `tests/test_ultron_core.py`).
- **Port Bindings:** `8000` (Jennifer FastAPI): `True` · `3001` (WhatsApp Bridge): `True` · `9222` (Chrome CDP): `False` (starts on demand).
- **`.env` vs `.env.example`:** `16` new keys in `.env.example` are absent from `.env` (safely using code defaults): `GROQ_API_KEY`, `GROQ_STT_MODEL`, `RAG_ENABLED`, `RAG_STORAGE_DIRS`, `RAG_QDRANT_PATH`, `RAG_QDRANT_URL`, `RAG_COLLECTION`, `RAG_DENSE_MODEL`, `RAG_SPARSE_MODEL`, `RAG_RERANKER_BACKEND`, `RAG_RERANKER_MODEL`, `COHERE_API_KEY`, `JINA_API_KEY`, `TAVILY_API_KEY`, `RAG_PII_REDACT`, `RAG_AUTO_WATCH`.
- **Live Endpoint Latencies:**
  - `GET /api/health`: **`174 ms`** (`200 OK`, `active_llm_provider="gemini"`, `stt.provider="groq-whisper"`, `loaded=true`).
  - `GET /api/rag/status`: **`9 ms`** (`200 OK`, `mode="qdrant-local"`, `fallback_embedder=false`, `watcher_running=true`, `0` indexed files currently on clean roots).
  - `POST /api/rag/query` (unanswerable `"What is the secret quantum passcode of Mars Base 99?"`): **`7453 ms`**, `evidence_grade="insufficient"`, `local=0`, `web=0`, **refused to hallucinate** (`"I could not find supporting evidence..."`).
- **Resource Footprint:** Python backend (`uvicorn` + ONNX Whisper + FastEmbed + Qdrant): **`615.2 MB` RAM** · Node WhatsApp bridge: **`81.1 MB` RAM** · GPU VRAM (`NVIDIA GeForce RTX 4050`): **`0 MiB` used** (pure CPU ONNX).
- **Live Browser HUD (`http://127.0.0.1:8000/`):** `200 OK` on `/`, `styles.css?v=13`, `app.js?v=13`, `0` JS console errors; all topbar buttons (`Float`, `Clear`, `Settings`), Voice controls, and 5 Settings cards verified cleanly.

---

## 3. SECTION A — What Project Jennifer CAN Do Right Now

| Capability | State | Trigger / Endpoint | Evidence (`file:line`) | Live Verification |
|---|---|---|---|---|
| **Multi-LLM Brain + Failover** | **WORKING** | `POST /api/command` | `llm_provider.py:98-308,410-445` | `200 OK` (`gemini` active; `ollama` `qwen3:4b` verified) |
| **3-Tier Memory + FTS5** | **WORKING** | `add_memory` / `search_memory` | `memory_service.py:13-293`, `database.py:38-56` | Passed in `test_ultron_core.py` |
| **Planner, Checklist & Reminders** | **WORKING** | `_reminder_worker` / `create_task` | `planner_service.py:16-435`, `main.py:16-25` | Passed in `test_ultron_core.py` |
| **Hybrid Qdrant RAG + Watchdog** | **WORKING** | `POST /api/rag/query`, `/reindex`, `/status` | `rag/{ingestion,store,reranker,watcher,graph}.py` | `9 ms` status, `4/4` `test_rag.py` pass |
| **Corrective Web Search + Refusal** | **WORKING** | `rag_search_and_answer` | `rag/graph.py:61-350` | `7453 ms` unanswerable refusal verified |
| **Local File Read (PDF/DOCX/TXT) & Manage** | **WORKING** | `read_local_document`, `manage_local_file`, `organize_local_folder` | `storage_service.py:43-274` | Passed in `test_local_file_management_and_pdf_reading` |
| **Groq + ONNX Whisper STT & Edge TTS** | **WORKING** | `POST /api/voice/transcribe`, `GET /api/voice/stream` | `stt_provider.py:92-266`, `tts_provider.py:11-127` | `174 ms` health; URLs stripped from TTS |
| **Liquid Glass HUD + Float Bar + Clear Chat** | **WORKING** | `http://127.0.0.1:8000/`, `📌 Float`, `🗑️ Clear` | `frontend/{index.html,app.js,styles.css}` | `0` console errors in live browser audit |
| **Editorial SVG Diagrams & 1,076 Skills** | **WORKING** | `generate_diagram`, `search_skills_hub` | `diagram_service.py:18-250`, `skills_hub_service.py:44-322` | Passed in `test_ultron_core.py` |
| **Google Workspace & YouTube** | **WORKING** | `google_connector.py` | `google_connector.py:166-917` | OAuth connected (`<user-oauth-account>@gmail.com`) |
| **Chrome CDP & Browser-Use 1.0.9** | **WORKING** | `open_in_chrome`, `run_browser_agent` | `browser_connector.py:57-200`, `browser_use_service.py:7-106` | Passed in `test_ultron_core.py` |
| **Flow Shorts + FFmpeg Patch** | **WORKING** | `automate_flow_to_youtube_shorts` | `flow_automation.py:26-320`, `content_pipeline.py:36-200` | Passed in `test_ultron_core.py` |
| **WhatsApp Baileys Bridge** | **WORKING** | `whatsapp-bridge/index.js` (`3001`) | `whatsapp-bridge/index.js:5-545`, `messaging_connector.py:224-240` | Port `3001` up (`2076` chats cached; needs QR/pair) |

---

## 4. SECTION B — What CAN Be Improved (Ranked P0 / P1 / P2)

### P0 — Critical (Security, Secrets & Missing Approval Gates)
1. **Unauthenticated Control Plane + Wildcard CORS** (`main.py:62-68`, `routes.py:107-1050`): Any local/network origin can call `/api/autonomy`, `/api/pending-actions/{id}/approve`, `/api/storage/read`, or `/api/command` with `allow_origins=["*"]` and `allow_credentials=True`.
2. **Unrestricted File Read/Delete & `.env` Exposure** (`storage_service.py:114-155,197-246`): `read_local_document` and `manage_local_file` have no path allowlist or `.env`/system-folder blocklist.
3. **Plaintext Secrets in SQLite** (`database.py:170-180`, `llm_provider.py:52-67`): `gemini_api_key`, `groq_api_key`, and Google `oauth_tokens` are stored unencrypted in `ultron.db`.
4. **Missing Approval Gates on `browser_use`, `manage_local_file`, and `submit_file`**:
   - `browser_use_service.py:41-106` runs live Chrome CDP automation with no `AutonomyService` gate or sensitive-window/origin blocklist.
   - `manage_local_file` (`move`/`rename`/`copy`) is omitted from `HIGH_RISK_TOOLS` (`autonomy_service.py:35-45`).
   - `submit_file` tool schema (`orchestrator.py:242-252`) omits `submission_id`, causing chat calls to hit `execute_connector_stub` (`orchestrator.py:1554`).

### P1 — High Impact (Reliability, Latency & Quotas)
1. **Multi-Step Loop Lacks Rate-Limit Failover** (`orchestrator.py:832-856`): A 429/503 on step 2+ is swallowed by `except Exception: pass` without marking Gemini cooldown or failing over to Ollama. `GeminiProvider.embed()` and `transcribe_audio()` (`llm_provider.py:166-206`) also lack 429 cooldown handling.
2. **Silent Exception Swallowing & Unprotected JSON Parse**: `_reminder_worker` (`main.py:23-24`) and auto-RAG (`orchestrator.py:674-675`) swallow errors silently; `OllamaProvider.generate()` (`llm_provider.py:301-302`) calls `json.loads(args)` without `try/except`.
3. **PII Redaction Misses Local Chunks** (`rag/graph.py:271-281`): `redact_pii` redacts the query, not `local_block` chunks sent to Gemini/Ollama.
4. **In-Memory Ephemeral State**: Google OAuth `_pending_states` (`google_connector.py:49`) and Flow `_JOBS` (`flow_automation.py:19`) are lost on server restart.
5. **Deprecated `ScriptProcessorNode` & Float Bar Mic** (`frontend/app.js:583,820,1049`): Uses main-thread `createScriptProcessor`; Float Bar mic relies solely on `SpeechRecognition` with no Whisper fallback.

### P2 — Polish (Code Hygiene & UX)
1. **Dead Code / Unused Config**: `is_browser_flow` (`orchestrator.py:802`), `list_state` (`autonomy_service.py:32`), `frontend_url` (`config.py:22`), `default_trusted_auto_mode` (`config.py:43` vs `database.py:234`).
2. **Missing Settings UI for IMAP & SMS**: Backend supports Gmail IMAP (`google_connector.py:99-153`) and Termux SMS (`messaging_connector.py:258-296`), but `index.html` has no UI fields for them.
3. **SQLite Concurrency**: `database.py:248-260` opens per-call connections without an explicit lock/longer timeout.

---

## 5. SECTION C — What Project Jennifer CANNOT Do Yet

### Software Gaps (We Can Build Next)
- **OCR / Vision Understanding (`MISSING`):** No OCR (`tesseract`/Vision LLM) exists for reading text inside screenshots or images (`content_pipeline.py` only does `ffmpeg` video patching & PIL resizing).
- **Telephony & Call Handling (`STUB/DEAD`):** `voice_telephony` (`registry.py:54-60`) and `answer_phone_call` (`orchestrator.py:1449`) only hit `execute_connector_stub`.
- **Inbound SMS Reading (`MISSING`):** `registry.py:51` advertises `read_sms`, but `messaging_connector.py` only implements outbound `send_sms`.
- **Portal File Upload (`PARTIAL/STUB`):** `submission_service.py:143-165` marks status `"portal_dispatched"` locally without uploading to an external portal.
- **True LLM-as-Judge Ragas (`PARTIAL/STUB`):** `eval_ragas.py:16-21` uses token-overlap heuristics instead of LLM-based Ragas faithfulness/recall scoring.

### Hard OS / Hardware / API Limitations
- **Direct Cellular Call Audio Injection:** Windows/Android browsers cannot inject/capture live cellular carrier call audio without OS-level Bluetooth HFP/telephony drivers.
- **Mobile Mic Over Plain LAN HTTP:** Browsers block `getUserMedia` on non-HTTPS LAN IPs (`http://192.168.x.x`), requiring HTTPS/tunneling for cross-device phone voice.
- **Windows WDAC Policy (`[WinError 4551]`):** Blocks `ctranslate2` native DLLs on this host (already worked around cleanly via `onnx-asr` + Groq Whisper).

---

## 6. Recommended Next Fix Order (Top 5)

1. **Lock Down File & API Security (P0):** Add a path allowlist + `.env`/system-dir blocklist in `storage_service.py`, restrict CORS to `localhost`/`127.0.0.1`, and add a local session/API token guard on mutating `/api/*` routes.
2. **Enforce Approval Gates on `browser_use` & `manage_local_file` (P0):** Add `manage_local_file`, `browser_use`, and `automate_flow_to_youtube_shorts` to `HIGH_RISK_TOOLS`, add a sensitive-origin blocklist (banking/auth/password managers), and fix `submit_file` `submission_id` schema.
3. **Harden Multi-Step LLM Failover & Logging (P1):** Wrap step 2+ of `orchestrator.py`'s loop with Gemini cooldown/Ollama failover and replace bare `except Exception: pass` with structured logging + safe `json.loads` in `OllamaProvider`.
4. **Redact Local RAG Chunks & Persist OAuth/Job State (P1):** Apply `redact_pii` to `local_block` before external LLM calls and move `_pending_states` / `_JOBS` into SQLite.
5. **Add Vision/OCR + Migrate `ScriptProcessorNode` to `AudioWorklet` (P1/P2):** Wire Gemini Vision / OCR into `storage_service.py` for image/screenshot text extraction and upgrade `app.js` mic capture to `AudioWorkletNode`.
