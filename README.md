# Project Jennifer — Autonomous Personal AI Companion

**Project Jennifer** is a local-first, voice-capable autonomous personal AI companion and command center built with **FastAPI**, **LangGraph Hybrid RAG**, **Qdrant**, **Chrome DevTools Protocol (CDP)**, **`browser-use`**, **WhatsApp Baileys**, **Google Workspace/YouTube**, and a zero-build **Liquid Glass HUD**.

Designed around zero-paid-API-key defaults, Jennifer combines cloud inference (**Google Gemini** + **Groq Whisper**) with seamless local fallbacks (**Ollama `qwen3:4b`**, **`onnx-asr`**, **`edge-tts`**, **`fastembed`**, and local disk **Qdrant**).

> **Engineering Audit:** Full module-by-module verification, capability matrix, and readiness scorecard (**75 / 100**) are published in [JENNIFER_AUDIT_REPORT.md](JENNIFER_AUDIT_REPORT.md) and [JENNIFER_AUDIT_REPORT.pdf](JENNIFER_AUDIT_REPORT.pdf). Security posture and self-hosting boundaries are documented in [SECURITY.md](SECURITY.md).

---

## Visual Showcase

### Video Demos
| Interactive HUD & Command Execution Demo | Command Routing & Hybrid RAG Architecture |
| :---: | :---: |
| ![Jennifer HUD Live Demo](docs/videos/jennifer-hud-live-demo.gif)<br>[Watch HD MP4 (`jennifer-hud-live-demo.mp4`)](docs/videos/jennifer-hud-live-demo.mp4) | ![Jennifer Architecture Flow](docs/videos/jennifer-architecture-flow.gif)<br>[Watch HD MP4 (`jennifer-architecture-flow.mp4`)](docs/videos/jennifer-architecture-flow.mp4) |

> **Full-Screen Holographic Loop:** The live cosmic backdrop video used in the HUD is included in [frontend/assets/jennifer-bg.mp4](frontend/assets/jennifer-bg.mp4).

### Screenshots
| Full-Screen Transparent HUD | Settings, Brain, RAG & OAuth Status |
| :---: | :---: |
| ![Jennifer HUD](docs/screenshots/dashboard-hud.png) | ![Settings Modal](docs/screenshots/settings-connections.png) |

---

## Core Capabilities

- **Multi-Step Tool Orchestrator (`orchestrator.py`):** Supports up to 8 tool-verification passes per turn with automatic Gemini-to-Ollama failover on `429`/quota cooldown and Confirm-Before-Act approvals via `AutonomyService`.
- **Hybrid Corrective RAG (`rag/`):** 4-node LangGraph pipeline (`intent_router` -> `local_retrieve_and_grade` -> conditional `rewrite_and_web_search` -> `grounded_generator`) with live `watchdog` SHA-256 sync, cross-encoder reranking, structured local/web citations, PII redaction, and untrusted web sandboxing.
- **Voice Pipeline (`providers/`):** Continuous `"Hey Jen"` wake-word loop, Groq Whisper primary STT (`whisper-large-v3-turbo`) with local `onnx-asr` fallback, and free neural TTS via `edge-tts` (`en-US-AnaNeural`).
- **Browser & Media Automation (`connectors/`):** Reuses live Chrome tabs via CDP (`port 9222`), looks up YouTube videos, launches `browser-use` multi-step agents, and orchestrates Google Flow 9:16 video -> FFmpeg watermark removal -> thumbnail generation -> YouTube Shorts upload (`content_pipeline.py`, `flow_automation.py`).
- **Connectors & Planning (`services/`):** Google Workspace OAuth2 + Gmail IMAP/SMTP fallback, WhatsApp Web QR/Pairing-Code bridge (`whatsapp-bridge/index.js`), 3-tier relational/semantic memory (`memory_service.py`), adaptive daily schedules/exams/reminders (`planner_service.py`), and editorial SVG diagram synthesis (`diagram_service.py`).

---

## System Architecture

```mermaid
flowchart TB
    HUD["Liquid Glass HUD (frontend/app.js, HTML/CSS)"] -->|HTTP / WebSocket /ws| API["FastAPI Control Plane (routes.py, main.py)"]
    WA["WhatsApp Bridge (Node.js Baileys :3001)"] -->|Webhook / REST| API
    API --> ORCH["OrchestratorService (8-pass verification loop)"]
    ORCH --> RAG["Corrective RAG Engine (LangGraph)"]
    ORCH --> AUTO["AutonomyService (Confirm-Before-Act)"]
    ORCH --> LLM["LLM Router (Gemini -> Ollama qwen3:4b -> LocalRuleProvider)"]
    ORCH --> CONN["Connectors (Chrome CDP :9222, browser-use, Google, Messaging)"]
    ORCH --> MEM["Memory & Emotion Services (SQLite + FTS5)"]
    RAG --> QDRANT["Qdrant Local Hybrid Store (Dense BGE + Sparse BM25 + RRF)"]
    WATCH["StorageSyncWatcher (watchdog + SHA-256)"] --> QDRANT
```

### Repository Structure

```text
project-jennifer/
├── backend/
│   ├── app/
│   │   ├── api/routes.py               # REST + WebSocket API endpoints
│   │   ├── core/config.py              # Pydantic environment configuration
│   │   ├── core/database.py            # SQLite schema (memories, FTS5, OAuth, tasks, logs)
│   │   ├── providers/                  # Gemini/Ollama LLM, Groq/onnx-asr STT, edge-tts
│   │   ├── rag/                        # Ingestion, Qdrant store, reranker, watcher, LangGraph, eval
│   │   ├── connectors/                 # Chrome CDP, browser-use, Google/YouTube, WhatsApp/SMS
│   │   └── services/                   # Orchestrator, autonomy, emotion, memory, planner, studio
│   ├── tests/
│   │   ├── test_ultron_core.py         # 23 core, API, voice, autonomy, and connector tests
│   │   ├── test_rag.py                 # 5 Hybrid RAG, intent routing, watchdog, PII, and eval tests
│   │   └── rag_eval_dataset.json       # Ragas-compatible starter evaluation dataset
│   └── requirements.txt
├── frontend/                           # Zero-build Liquid Glass SPA (index.html, styles.css, app.js)
├── whatsapp-bridge/                    # Node.js Baileys bridge (:3001)
├── docs/
│   ├── screenshots/                    # Sanitized HUD & Settings screenshots
│   └── videos/                         # Demo showcase MP4 videos & animated README previews
├── JENNIFER_AUDIT_REPORT.md / .pdf     # Complete QA & AI Systems audit (75/100 baseline)
├── SECURITY.md                         # Privacy architecture, threat boundaries & checklist
├── start_jennifer.bat                  # One-click Windows launcher (Ollama, WA Bridge, FastAPI, Chrome CDP)
└── .env.example                        # Safe environment variable template
```

---

## Mathematical Foundations

### 1. Hybrid Dense + Sparse Retrieval with Reciprocal Rank Fusion (RRF)
In `backend/app/rag/store.py`, every chunk receives a contextual header and is indexed into a dual-vector Qdrant collection:
- **Dense Semantic Vector:** 384-dimensional cosine space (`BAAI/bge-small-en-v1.5` via `fastembed`). When offline downloads are disabled, Jennifer falls back to deterministic signed BLAKE2b feature hashing over tokenized terms $t \in T(d)$ into $v \in \mathbb{R}^{384}$ normalized to unit length:
  $$\hat{v} = \frac{v}{\|v\|_2}, \quad v_{h(t)} \mathrel{+}= s(t) \in \{-1, +1\}$$
- **Sparse Lexical Vector:** `Qdrant/bm25` sparse vectors configured with collection-level inverse document frequency weighting (`models.Modifier.IDF`).
- **Reciprocal Rank Fusion (RRF):** Parallel dense and sparse prefetches (top $L = 25$ candidates each, optionally filtered by `project_tag`, `file_type`, and `last_modified_ts` range) are fused via Qdrant's native `Fusion.RRF`:
  $$\mathrm{RRF}(d) = \sum_{r \in \{\text{dense}, \text{sparse}\}} \frac{1}{k + \mathrm{rank}_r(d)}$$

### 2. Cross-Encoder Reranking & Lexical Fallback
In `backend/app/rag/reranker.py`, fused candidates are reranked to the top $k = 5$ passages using `BAAI/bge-reranker-v2-m3` (`TextCrossEncoder`), with an optional API toggle for Cohere (`rerank-v3.5`) or Jina. In zero-model fallback mode, lexical relevance is scored as:
$$S(q, d) = 0.75 \cdot \frac{|T_q \cap T_d|}{|T_q|} + 0.25 \cdot \mathbb{1}[q_{\text{norm}} \subseteq d_{\text{norm}}] + 0.20 \cdot \min(s_{\text{base}}, 1.0)$$

### 3. Corrective RAG Evidence Grading
In `backend/app/rag/graph.py`, `_grade_evidence` evaluates whether retrieved local chunks answer the prompt using top rerank score $s_{\text{top}}$ and filtered query-term coverage $\rho = \frac{|T_q^* \cap T_{\text{top3}}|}{|T_q^*|}$:
$$\text{grade}(q) = \begin{cases} \text{sufficient} & \text{if } (s_{\text{top}} \ge 0.35 \land \rho \ge 0.45) \lor \rho \ge 0.70 \\ \text{ambiguous} & \text{else if } s_{\text{top}} \ge 0.15 \lor \rho \ge 0.25 \\ \text{insufficient} & \text{otherwise} \end{cases}$$
If graded `ambiguous`/`insufficient` (or containing recency cues), `rewrite_and_web_search` activates Gemini Google Search Grounding -> DuckDuckGo (`DDGS`) -> Wikipedia. If neither local nor external evidence exists, `grounded_generator` refuses to guess (`grounded-none`).

### 4. Three-Tier Hierarchical Semantic Memory
In `backend/app/services/memory_service.py`, persisted memories follow a three-tier representation: **L0** abstract ($\le 78$ chars), **L1** overview ($\le 220$ chars), and **L2** full scrubbed content, backed by SQLite FTS5 plus a 128-dimensional signed BLAKE2b word+trigram embedding fallback when cloud embeddings are unavailable.

### 5. Ragas-Compatible Evaluation Metrics
`backend/app/rag/eval_ragas.py` computes Context Recall, Context Precision ($\ge 0.25$ lexical overlap threshold against reference context), and Answer Faithfulness over `backend/tests/rag_eval_dataset.json`.

---

## Research Methodology & Verification

1. **Non-Destructive End-to-End Audit:** Codebase wiring across all services, connectors, routes, and HUD controls was audited alongside live non-destructive execution telemetry (boot latency, port checks, live RAG refusal latency, RAM/VRAM measurement, and browser console verification).
2. **Automated Verification Suite (`28 tests`):** Executed directly against the codebase after final edits:
   ```powershell
   cd backend
   ..\.venv\Scripts\python.exe -m pytest tests -v
   ```
   - `tests/test_rag.py`: `5 passed` (local citation + metadata filtering, external web search fallback, live `watchdog` edit/delete sync, PII redaction + injection sandbox + evaluation, and command vs. Auto-RAG intent routing).
   - `tests/test_ultron_core.py`: `23 passed` (health/dashboard, memory/FTS5, checklist/schedule, Confirm-Before-Act, due reminders, HUD static UI, emotional state, tiered memory, diagrams, Google fallback, submissions, Gemini `429` -> Ollama failover, TTS sanitization, messaging hub webhook, browser guardrails, voice STT, content studio, file management).
3. **Zero-Hallucination Baseline Check:** Verified live `/api/rag/query` against an unanswerable prompt returned `evidence_grade="insufficient"`, `local=0`, `web=0`, refusing to fabricate facts.

---

## Installation & Quick Start

### Prerequisites
- **Python 3.11+** (tested on Python 3.14)
- **Node.js 18+** (for the optional WhatsApp Baileys bridge)
- **Google Chrome** (for CDP tab reuse and `browser-use`)
- **Ollama** (optional, for zero-key offline LLM inference with `qwen3:4b`)

### 1. Clone & Configure Environment
```bash
git clone https://github.com/anishpatra-commits/project-jennifer.git
cd project-jennifer
cp .env.example .env
```
Edit `.env` to set optional keys:
- `GEMINI_API_KEY` — Free Google AI Studio key (leave blank to run local Ollama / rule engine).
- `GROQ_API_KEY` — Free Groq key for `whisper-large-v3-turbo` STT (falls back cleanly to local `onnx-asr`).
- `RAG_STORAGE_DIRS` — Folder path(s) for local desktop/document indexing.

### 2. Install Backend & Bridge Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt

cd whatsapp-bridge
npm install
cd ..
```

### 3. Run Project Jennifer
**Windows one-click launcher (starts Ollama, WhatsApp bridge on `:3001`, FastAPI on `:8000`, and Chrome CDP on `:9222`):**
```bat
start_jennifer.bat
```
**Manual backend launch:**
```powershell
cd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```
Once the backend is running locally, launch Chrome or Edge on port `8000` to view your private local HUD.

---

## Known Limitations & Boundaries

Documented transparently from [JENNIFER_AUDIT_REPORT.md](JENNIFER_AUDIT_REPORT.md):
- **Single-User Local Security Model:** The current baseline assumes trusted loopback (`127.0.0.1`) desktop usage without multi-user auth tokens, SQLite column encryption, or OS-level filesystem allowlists. Do not expose port `8000` or `3001` publicly—see [SECURITY.md](SECURITY.md).
- **Ephemeral In-Memory Job State:** Google OAuth CSRF `state` sets and active Google Flow background jobs reset across backend restarts.
- **Unindexed Default Roots:** `RAG_STORAGE_DIRS` defaults to blank in `.env` until configured by the user.
- **Hard OS / Platform Limits:** Direct cellular phone-call audio injection (`answer_phone_call`), silent unauthenticated web-portal uploads, or accessing protected Chrome/Gmail profiles without explicit CDP debugging or user OAuth consent are outside software scope.

---

## License

This project is licensed under the **Apache License 2.0** — see [LICENSE](LICENSE) for full terms.
