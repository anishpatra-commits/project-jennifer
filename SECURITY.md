# Security & Privacy Policy

## Local-First Privacy Architecture
Project Jennifer is designed for single-user, loopback (`127.0.0.1`) execution:
- **Zero-Telemetry Defaults:** Speech-to-text (`onnx-asr`), TTS (`edge-tts`), dense/sparse vector embeddings (`BAAI/bge-small-en-v1.5`, `Qdrant/bm25` via `fastembed`), cross-encoder reranking (`BAAI/bge-reranker-v2-m3`), and vector storage (`qdrant-client` local disk mode) run locally without paid telemetry.
- **PII Redaction & Prompt-Injection Sandboxing:** External RAG queries pass through `rag/security.py` (`redact_pii` masks emails, phone numbers, API keys, and card/SSN patterns before external web calls; `wrap_untrusted_web_context` wraps web snippets inside `<UNTRUSTED_WEB_DATA>` sandbox tags and neutralizes imperative injection directives).
- **Confirm-Before-Act Guardrails:** `AutonomyService` (`services/autonomy_service.py`) queues high-risk external actions (sending emails, WhatsApp, SMS, YouTube uploads/edits, and file submissions) into `pending_actions` whenever `Trusted Auto-Mode` is disabled.

## Secret & Git Hygiene Checklist
Before running or contributing to this repository:
1. **Never commit `.env`, SQLite databases, or runtime profiles.** `.gitignore` explicitly excludes `.env`, `.env.*`, `*.db*`, `data/`, `backend/data/`, `logs/`, `vendor/`, `.venv/`, and `node_modules/`.
2. **Rotate keys immediately if exposed.** Use `.env.example` as a template and provide credentials via local `.env` or environment variables.
3. **Loopback Binding Only:** Keep `--host 127.0.0.1` when running `uvicorn` locally. Do **not** expose port `8000` or port `3001` directly to untrusted LAN/public interfaces without adding a reverse proxy + authentication layer (see the audit findings in [JENNIFER_AUDIT_REPORT.md](JENNIFER_AUDIT_REPORT.md)).

## Known Security & Hardening Caveats (Documented Transparently)
Full subsystem findings and remediation priorities are documented in [JENNIFER_AUDIT_REPORT.md](JENNIFER_AUDIT_REPORT.md) (`75 / 100` readiness baseline):
- Control-plane HTTP routes bind cleanly to `127.0.0.1` for single-user desktop operation, with multi-user/WAN authentication left out of scope for the local-first baseline.
- Local SQLite credential tables (`oauth_tokens`, `user_profile.brain_config`) store local configuration on disk; protect host OS user account permissions accordingly.
- Local storage tools (`storage_service.py`) operate on user-authorized local directories; verify file paths and keep `Confirm-Before-Act` enabled for sensitive operations.
