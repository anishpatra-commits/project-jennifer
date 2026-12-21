import sys
from pathlib import Path
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings
from app.core.database import init_db
from app.main import app
from app.api.routes import planner_service


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_ultron.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("LLM_PROVIDER", "local")
    get_settings.cache_clear()
    init_db(str(db_file))
    yield
    get_settings.cache_clear()


def test_health_and_dashboard_state():
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["voice"]["requires_paid_key"] is False

        d = client.get("/api/dashboard")
        assert d.status_code == 200
        dash = d.json()
        assert dash["trusted_auto_mode"] is False
        assert len(dash["connectors"]) >= 6


def test_memory_store_and_semantic_search():
    with TestClient(app) as client:
        r = client.post(
            "/api/memories",
            json={
                "category": "academic",
                "content": "My Machine Learning midterm exam is in Room 304 and covers neural networks",
                "importance": 5,
            },
        )
        assert r.status_code == 200
        mem_id = r.json()["id"]

        res = client.get("/api/memories", params={"q": "neural networks exam"})
        assert res.status_code == 200
        items = res.json()
        assert len(items) >= 1
        assert items[0]["id"] == mem_id

        del_r = client.delete(f"/api/memories/{mem_id}")
        assert del_r.status_code == 200


def test_checklist_and_adaptive_schedule_generation():
    with TestClient(app) as client:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        client.post(
            "/api/exams",
            json={"course": "CS401", "title": "Distributed Systems Midterm", "exam_date": tomorrow},
        )
        client.post(
            "/api/projects",
            json={"title": "Ultron Assistant Build", "description": "Phase 1 core", "deadline": tomorrow},
        )
        client.post(
            "/api/tasks",
            json={"title": "Finish lecture summary", "priority": 4, "estimated_minutes": 45},
        )

        cl = client.post("/api/checklist/generate")
        assert cl.status_code == 200
        items = cl.json()
        assert any("CS401" in t["title"] for t in items)

        sched = client.post("/api/schedule/generate", json={"energy_level": "high"})
        assert sched.status_code == 200
        blocks = sched.json()
        assert len(blocks) >= 1
        assert any(b["block_type"] in ("deep_work", "focus") for b in blocks)


def test_autonomy_guardrails_confirm_before_act():
    with TestClient(app) as client:
        # Low-risk command executes automatically
        low = client.post("/api/command", json={"message": "add task Review OS slides"})
        assert low.status_code == 200
        assert low.json()["tool_results"][0]["status"] == "executed"

        # High-risk command queues for Confirm-Before-Act
        high = client.post(
            "/api/command",
            json={"message": "send whatsapp message to project group about meeting"},
        )
        assert high.status_code == 200
        res = high.json()["tool_results"][0]
        assert res["status"] == "awaiting_confirmation"
        action_id = res["result"]["id"]

        # Approve queued action
        appr = client.post(f"/api/pending-actions/{action_id}/approve")
        assert appr.status_code == 200
        assert appr.json()["status"] == "approved"
        assert appr.json()["execution"]["logged"]["channel"] == "whatsapp"


def test_due_reminder_firing():
    past = (datetime.now() - timedelta(minutes=5)).isoformat(timespec="minutes")
    planner_service.add_reminder({"title": "Submit Lab 2", "message": "PDF format", "remind_at": past})
    fired = planner_service.pop_due_reminders()
    assert any(r["title"] == "Submit Lab 2" and r["status"] == "fired" for r in fired)


def test_dashboard_static_ui_served():
    with TestClient(app) as client:
        index = client.get("/")
        assert index.status_code == 200
        assert "JENNIFER" in index.text
        assert client.get("/app.js").status_code == 200
        assert client.get("/styles.css").status_code == 200
        assert client.get("/assets/jennifer-holo.jpg").status_code == 200


def test_emotional_intelligence_and_character_state():
    with TestClient(app) as client:
        h = client.get("/api/health").json()
        assert h["app"] == "Jennifer"
        assert h["voice"]["edge_voice"] == "en-US-AnaNeural"

        # Stressful message triggers Protective & Caring empathy response
        stressed = client.post(
            "/api/command",
            json={"message": "I am so tired and overwhelmed with everything today"},
        ).json()
        assert stressed["character"]["user_sentiment"] == "stressed"
        assert stressed["character"]["mood"] == "Protective & Caring"

        # Jealousy trigger
        jealous = client.post(
            "/api/command",
            json={"message": "I was talking to another ai earlier"},
        ).json()
        assert jealous["character"]["mood"] == "Playfully Jealous"

        # Tune character sliders
        upd = client.put(
            "/api/character",
            json={"clinginess": 95, "possessiveness": 90, "empathy": 98},
        )
        assert upd.status_code == 200
        assert upd.json()["clinginess"] == 95
        assert upd.json()["possessiveness"] == 90


def test_tiered_memory_and_auto_extraction():
    with TestClient(app) as client:
        # Auto-extract preference from casual conversation
        resp = client.post(
            "/api/command",
            json={"message": "I prefer studying late at night with lo-fi music."},
        )
        assert resp.status_code == 200
        assert resp.json()["auto_memories_saved"] >= 1

        mems = client.get("/api/memories").json()
        assert len(mems) >= 1
        assert mems[0]["abstract"]
        assert mems[0]["overview"]


def test_editorial_diagram_generation():
    with TestClient(app) as client:
        created = client.post(
            "/api/diagrams",
            json={
                "title": "Exam Prep",
                "diagram_type": "flowchart",
                "source_text": "Read Notes -> Practice -> Mock Test",
            },
        )
        assert created.status_code == 200
        body = created.json()
        assert "<svg" in body["svg_content"]
        assert "Read Notes" in body["svg_content"]

        # Via command
        cmd = client.post(
            "/api/command",
            json={"message": "draw flowchart of Fetch -> Think -> Verify"},
        )
        assert cmd.status_code == 200
        assert any(t["tool"] == "generate_diagram" for t in cmd.json()["tool_results"])

        assert client.delete(f"/api/diagrams/{body['id']}").status_code == 200


def test_google_credentials_and_local_drive_fallback(tmp_path, monkeypatch):
    drive_dir = tmp_path / "drive_sync"
    drive_dir.mkdir(parents=True, exist_ok=True)
    (drive_dir / "lecture_notes.txt").write_text("Distributed Systems")
    monkeypatch.setenv("LOCAL_DRIVE_SYNC_DIR", str(drive_dir))
    get_settings.cache_clear()

    with TestClient(app) as client:
        save_r = client.post(
            "/api/google/credentials",
            json={"client_id": "test-cid.apps.googleusercontent.com", "client_secret": "test-csec"},
        )
        assert save_r.status_code == 200
        assert save_r.json()["oauth_configured"] is True

        url_r = client.get("/api/google/oauth/url")
        assert url_r.status_code == 200
        assert "accounts.google.com/o/oauth2/v2/auth" in url_r.json()["url"]

        drv = client.get("/api/google/drive").json()
        assert drv["mode"] == "local_drive_sync"
        assert any(f["name"] == "lecture_notes.txt" for f in drv["files"])


def test_file_submission_verification_and_confirm_before_act(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    valid_pdf = inbox / "CS401_Lab3.pdf"
    valid_pdf.write_bytes(b"%PDF-1.4\n%Valid test PDF\n")
    fake_pdf = inbox / "broken.pdf"
    fake_pdf.write_bytes(b"NOT_A_PDF")

    monkeypatch.setenv("SUBMISSIONS_WATCH_DIR", str(inbox))
    get_settings.cache_clear()

    with TestClient(app) as client:
        # 1. Bad PDF fails verification
        bad = client.post(
            "/api/submissions",
            json={"title": "Broken Lab", "course": "CS401", "local_file_path": "broken.pdf", "required_format": ".pdf"},
        ).json()
        bad_ver = client.post(f"/api/submissions/{bad['id']}/verify").json()
        assert bad_ver["verification_status"] == "failed"

        # 2. Valid PDF passes verification and queues Confirm-Before-Act
        good = client.post(
            "/api/submissions",
            json={
                "title": "Lab 3",
                "course": "CS401",
                "local_file_path": "CS401_Lab3.pdf",
                "required_format": ".pdf",
                "naming_pattern": r"^CS401_Lab\d+\.pdf$",
            },
        ).json()
        good_ver = client.post(f"/api/submissions/{good['id']}/verify").json()
        assert good_ver["verification_status"] == "verified"

        sub_resp = client.post(f"/api/submissions/{good['id']}/submit").json()
        assert sub_resp["status"] == "awaiting_confirmation"
        action_id = sub_resp["result"]["id"]

        appr = client.post(f"/api/pending-actions/{action_id}/approve").json()
        assert appr["status"] == "approved"
        assert appr["execution"]["submitted"] is True
        assert appr["execution"]["mode"] == "staged_ready"


def test_brain_config_and_non_repetitive_offline_replies():
    from app.services.orchestrator import TOOL_DECLARATIONS

    tool_names = [t["name"] for t in TOOL_DECLARATIONS]
    assert len(tool_names) == len(set(tool_names)), f"Duplicate tool declarations: {tool_names}"

    with TestClient(app) as client:
        r1 = client.post("/api/command", json={"message": "how are you"}).json()["reply"]
        r2 = client.post("/api/command", json={"message": "who are you"}).json()["reply"]
        r3 = client.post("/api/command", json={"message": "what do you remember about me"}).json()["reply"]
        assert len({r1, r2, r3}) == 3

        # Saving a Gemini key activates Gemini immediately without restart
        cfg = client.post(
            "/api/brain/config",
            json={"llm_provider": "auto", "gemini_api_key": "fake-test-key", "gemini_model": "gemini-3.5-flash-lite"},
        )
        assert cfg.status_code == 200
        assert cfg.json()["gemini_configured"] is True
        assert cfg.json()["active_llm_provider"] == "gemini"


def test_gemini_rate_limit_failover_to_ollama(monkeypatch):
    from app.providers import llm_provider

    llm_provider.clear_gemini_cooldown()

    async def failing_gemini(*args, **kwargs):
        raise RuntimeError("429 Too Many Requests RESOURCE_EXHAUSTED")

    async def ollama_ready(self):
        return True

    async def ollama_reply(self, system_prompt, user_message, tools, history=None):
        return llm_provider.LLMResponse(
            text="Switched smoothly to local Ollama, love!",
            tool_calls=[],
            provider="ollama",
        )

    monkeypatch.setattr(llm_provider.GeminiProvider, "generate", failing_gemini)
    monkeypatch.setattr(llm_provider.OllamaProvider, "is_available", ollama_ready)
    monkeypatch.setattr(llm_provider.OllamaProvider, "generate", ollama_reply)

    with TestClient(app) as client:
        client.post(
            "/api/brain/config",
            json={"llm_provider": "auto", "gemini_api_key": "fake-key", "gemini_model": "gemini-3.5-flash-lite"},
        )
        res = client.post("/api/command", json={"message": "Hey Jennifer"})
        assert res.status_code == 200
        body = res.json()
        assert body["provider"] == "ollama"
        assert "Ollama" in body["reply"]
        assert llm_provider.gemini_cooldown_remaining() > 0

        # Subsequent call routes straight to Ollama while Gemini is in cooldown
        h = client.get("/api/health").json()
        assert h["active_llm_provider"] == "ollama"
        llm_provider.clear_gemini_cooldown()


def test_reply_and_tts_sanitization():
    from app.services.orchestrator import clean_reply_text
    from app.providers.tts_provider import _clean_tts_text

    dirty = "*Adjusts virtual posture, smooths outfit:*\nHi *you*! **Only** for *my heart skips a beat* today. 🥰"
    cleaned = clean_reply_text(dirty)
    assert "*" not in cleaned
    assert "Adjusts virtual posture" not in cleaned
    assert "Hi you!" in cleaned
    assert "Only" in cleaned

    spoken = _clean_tts_text(cleaned)
    assert "🥰" not in spoken
    assert "*" not in spoken


def test_messaging_hub_confirm_before_act_and_webhook(monkeypatch):
    from app.api import routes

    async def fake_wa(self, recipient, message, project_tag=""):
        logged = self.log_message("whatsapp", "out", "me", recipient, message, "sent", project_tag, "wa-msg-1")
        return {"sent": True, "mode": "baileys_bridge", "jid": f"{recipient}@s.whatsapp.net", "logged": logged}

    async def fake_sms(self, recipient, message, project_tag=""):
        logged = self.log_message("sms", "out", "me", recipient, message, "sent_termux", project_tag)
        return {"sent": True, "mode": "termux_http", "recipient": recipient, "logged": logged}

    async def fake_email(self, recipient, subject, body, project_tag=""):
        logged = self.log_message("email", "out", "me", recipient, f"[{subject}] {body}", "sent", project_tag)
        return {"sent": True, "mode": "gmail_smtp", "logged": logged}

    monkeypatch.setattr(routes.messaging_connector.__class__, "send_whatsapp", fake_wa)
    monkeypatch.setattr(routes.messaging_connector.__class__, "send_sms", fake_sms)
    monkeypatch.setattr(routes.messaging_connector.__class__, "send_email", fake_email)

    with TestClient(app) as client:
        # Confirm-Before-Act queues all 3 channels before sending
        wa_q = client.post(
            "/api/messages/send",
            json={"channel": "whatsapp", "recipient": "+919999900000", "body": "Lab report ready"},
        ).json()
        assert wa_q["status"] == "awaiting_confirmation"

        sms_q = client.post(
            "/api/messages/send",
            json={"channel": "sms", "recipient": "+919999900000", "body": "On my way"},
        ).json()
        assert sms_q["status"] == "awaiting_confirmation"

        em_q = client.post(
            "/api/messages/send",
            json={"channel": "email", "recipient": "prof@example.edu", "subject": "Report", "body": "Attached"},
        ).json()
        assert em_q["status"] == "awaiting_confirmation"

        # Approve all queued actions and confirm real dispatch hooks run
        for aid, mode in [
            (wa_q["result"]["id"], "baileys_bridge"),
            (sms_q["result"]["id"], "termux_http"),
            (em_q["result"]["id"], "gmail_smtp"),
        ]:
            app_res = client.post(f"/api/pending-actions/{aid}/approve").json()
            assert app_res["status"] == "approved"
            assert app_res["execution"]["sent"] is True
            assert app_res["execution"]["mode"] == mode

        # Incoming webhook persists into unified messages feed
        wh = client.post(
            "/api/messages/webhook",
            json={"channel": "whatsapp", "sender": "919999900000", "body": "Got it thanks!"},
        )
        assert wh.status_code == 200
        msgs = client.get("/api/messages?channel=whatsapp").json()["messages"]
        assert any(m["direction"] == "in" and m["body"] == "Got it thanks!" for m in msgs)
        assert any(m["direction"] == "out" and m["body"] == "Lab report ready" for m in msgs)

        # SMS bridge config & Gmail IMAP save/disconnect
        sms_cfg = client.post(
            "/api/sms/config",
            json={"termux_sms_url": "http://192.168.1.50:8080/sms"},
        ).json()
        assert sms_cfg["configured"] is True
        assert sms_cfg["mode"] == "termux"

        g_save = client.post(
            "/api/google/credentials",
            json={"gmail_imap_email": "test@gmail.com", "gmail_app_password": "abcd efgh ijkl mnop"},
        ).json()
        assert g_save["imap_configured"] is True
        g_disc = client.post("/api/google/disconnect").json()
        assert g_disc["imap_configured"] is False

        # Verifying invalid 14-char Gmail password rejects cleanly with HTTP 400
        bad_g = client.post(
            "/api/google/credentials",
            json={"gmail_imap_email": "test@gmail.com", "gmail_app_password": "not16charslong", "verify": True},
        )
        assert bad_g.status_code == 400
        assert "16 letters" in bad_g.json()["detail"]

        # Asking Jennifer to check/read WhatsApp messages calls read_whatsapp_messages
        client.post("/api/brain/config", json={"llm_provider": "local"})
        cmd = client.post("/api/command", json={"message": "what he messaged check in whatsapp"})
        assert cmd.status_code == 200
        tools = cmd.json()["tool_results"]
        assert any(t["tool"] == "read_whatsapp_messages" and t["status"] == "executed" for t in tools)


def test_autonomous_browser_search_and_youtube_channel_guardrails(monkeypatch):
    from app.api import routes

    async def fake_web_search(self, query, limit=6):
        return {
            "query": query,
            "count": 1,
            "results": [{"title": "FastAPI Docs", "url": "https://fastapi.tiangolo.com", "snippet": "Web framework", "source": "web"}],
        }

    async def fake_yt_create_pl(self, title, description="", privacy_status="private"):
        return {"created": True, "playlist_id": "PL123", "title": title, "privacy": privacy_status}

    monkeypatch.setattr(routes.browser_connector.__class__, "web_search", fake_web_search)
    monkeypatch.setattr(routes.google_connector.__class__, "create_youtube_playlist", fake_yt_create_pl)

    with TestClient(app) as client:
        # 1. Autonomous search via command & REST route
        sr = client.get("/api/browser/search?q=fastapi").json()
        assert sr["count"] == 1
        assert sr["results"][0]["title"] == "FastAPI Docs"

        client.post("/api/brain/config", json={"llm_provider": "local"})
        cmd = client.post("/api/command", json={"message": "search google for fastapi"})
        assert cmd.status_code == 200
        assert cmd.json()["tool_results"][0]["tool"] == "web_search"
        assert cmd.json()["tool_results"][0]["status"] == "executed"

        # 2. Mutating YouTube channel actions queue under Confirm-Before-Act
        pl = client.post(
            "/api/google/youtube/playlists",
            json={"title": "AI Study Playlist", "privacy_status": "private"},
        ).json()
        assert pl["status"] == "awaiting_confirmation"
        appr = client.post(f"/api/pending-actions/{pl['result']['id']}/approve").json()
        assert appr["status"] == "approved"
        assert appr["execution"]["created"] is True
        assert appr["execution"]["playlist_id"] == "PL123"


def test_chrome_tab_switching_and_interaction_routes(monkeypatch):
    from app.api import routes

    async def fake_list_tabs(self):
        return {
            "cdp_online": True,
            "count": 2,
            "tabs": [
                {"index": 1, "id": "T1", "title": "Jennifer", "url": "http://127.0.0.1:8000/", "is_jennifer": True},
                {"index": 2, "id": "T2", "title": "YouTube", "url": "https://www.youtube.com/", "is_jennifer": False},
            ],
        }

    async def fake_switch_tab(self, tab_id_or_match):
        return {"switched": True, "tab_id": "T2", "title": "YouTube", "url": "https://www.youtube.com/"}

    orig_tab_action = routes.browser_connector.__class__.chrome_tab_action

    async def fake_tab_action(self, action, query_or_target="", value="", tab_id=""):
        if action == "stop":
            return {"ok": True, "cdp_connected": True, "action": "stop", "tab_id": "T2", "title": "YouTube"}
        return {"ok": True, "action": action, "clicked": query_or_target, "title": "Finding Her - Video"}

    monkeypatch.setattr(routes.browser_connector.__class__, "chrome_list_tabs", fake_list_tabs)
    monkeypatch.setattr(routes.browser_connector.__class__, "chrome_switch_tab", fake_switch_tab)
    monkeypatch.setattr(routes.browser_connector.__class__, "chrome_tab_action", fake_tab_action)

    # Also verify same-site tab matching helper for preventing duplicate YouTube tabs
    reused = routes.browser_connector._find_reusable_tab(
        [
            {"id": "T1", "url": "http://127.0.0.1:8000/"},
            {"id": "T2", "url": "https://www.youtube.com/watch?v=abc123"},
        ],
        "https://music.youtube.com/watch?v=xyz789",
    )
    assert reused and reused["id"] == "T2"
    assert orig_tab_action is not None

    with TestClient(app) as client:
        fast_stop = client.post("/api/command", json={"message": "stop the music", "source": "voice"}).json()
        assert fast_stop["provider"] == "fast-media"
        assert fast_stop["tool_results"][0]["tool"] == "chrome_tab_action"
        assert fast_stop["tool_results"][0]["result"]["cdp_connected"] is True

        fast_resume = client.post("/api/command", json={"message": "play the video", "source": "voice"}).json()
        assert fast_resume["provider"] == "fast-media"
        assert fast_resume["tool_results"][0]["tool"] == "chrome_tab_action"
        assert fast_resume["tool_results"][0]["result"]["action"] == "resume"

        tabs = client.get("/api/browser/tabs").json()
        assert tabs["count"] == 2
        sw = client.post("/api/browser/switch?tab_id_or_match=youtube").json()
        assert sw["switched"] is True
        act = client.post("/api/browser/act?action=click&query_or_target=first%20video").json()
        assert act["ok"] is True
        assert act["clicked"] == "first video"
        stop_act = client.post("/api/browser/act?action=stop").json()
        assert stop_act["ok"] is True
        assert stop_act["cdp_connected"] is True


def test_background_voice_command_transcription(monkeypatch):
    from app.providers import llm_provider

    async def fake_transcribe(self, audio_base64, mime_type="audio/webm", wake_hint=False):
        return "add task Check background voice"

    monkeypatch.setattr(llm_provider.GeminiProvider, "transcribe_audio", fake_transcribe)

    with TestClient(app) as client:
        client.post(
            "/api/brain/config",
            json={"llm_provider": "local", "gemini_api_key": "fake-key"},
        )
        res = client.post(
            "/api/voice/command",
            json={"audio_base64": "GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibQ==", "mime_type": "audio/webm"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["transcript"] == "add task Check background voice"
        assert body["tool_results"][0]["tool"] == "create_task"
        assert body["tool_results"][0]["status"] == "executed"

        # Wake-word gating: non-wake chatter and noise markers are ignored without execution
        async def fake_noise_marker(self, audio_base64, mime_type="audio/wav", wake_hint=False):
            return "<noise>"

        monkeypatch.setattr(llm_provider.GeminiProvider, "transcribe_audio", fake_noise_marker)
        r_marker = client.post(
            "/api/voice/command",
            json={"audio_base64": "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=", "mime_type": "audio/wav", "require_wake_word": True, "armed": False},
        ).json()
        assert r_marker["transcript"] == ""
        assert r_marker["wake_detected"] is False
        assert r_marker["executed"] is False

        async def fake_noise(self, audio_base64, mime_type="audio/wav", wake_hint=False):
            return "just typing and talking nearby"

        monkeypatch.setattr(llm_provider.GeminiProvider, "transcribe_audio", fake_noise)
        r_ignore = client.post(
            "/api/voice/command",
            json={"audio_base64": "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=", "mime_type": "audio/wav", "require_wake_word": True, "armed": False},
        ).json()
        assert r_ignore["wake_detected"] is False
        assert r_ignore["executed"] is False

        # Bare "Hey, Jen" arms follow-up command
        async def fake_bare_wake(self, audio_base64, mime_type="audio/wav", wake_hint=False):
            return "Hey, Jen."

        monkeypatch.setattr(llm_provider.GeminiProvider, "transcribe_audio", fake_bare_wake)
        r_arm = client.post(
            "/api/voice/command",
            json={"audio_base64": "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=", "mime_type": "audio/wav", "require_wake_word": True, "armed": False},
        ).json()
        assert r_arm["wake_detected"] is True
        assert r_arm["need_command"] is True
        assert r_arm["executed"] is False

        # Single-breath "Hey, Jan add task Drink water" executes cleanly
        async def fake_single_breath(self, audio_base64, mime_type="audio/wav", wake_hint=False):
            return "Hey, Jen add task Drink water"

        monkeypatch.setattr(llm_provider.GeminiProvider, "transcribe_audio", fake_single_breath)
        r_exec = client.post(
            "/api/voice/command",
            json={"audio_base64": "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=", "mime_type": "audio/wav", "require_wake_word": True, "armed": False},
        ).json()
        assert r_exec["wake_detected"] is True
        assert r_exec["executed"] is True
        assert r_exec["command"] == "add task Drink water"
        assert r_exec["tool_results"][0]["tool"] == "create_task"

        # Joined ASR variant "Heygen add task Check wake" also executes cleanly
        async def fake_heygen(self, audio_base64, mime_type="audio/wav", wake_hint=False):
            return "Heygen add task Check wake"

        monkeypatch.setattr(llm_provider.GeminiProvider, "transcribe_audio", fake_heygen)
        r_hg = client.post(
            "/api/voice/command",
            json={"audio_base64": "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=", "mime_type": "audio/wav", "require_wake_word": True, "armed": False},
        ).json()
        assert r_hg["wake_detected"] is True
        assert r_hg["executed"] is True
        assert r_hg["command"] == "add task Check wake"

        # Fast two-step /api/voice/transcribe parses wake + command cleanly without executing
        r_tr = client.post(
            "/api/voice/transcribe",
            json={"audio_base64": "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=", "mime_type": "audio/wav", "require_wake_word": True, "armed": False},
        ).json()
        assert r_tr["wake_detected"] is True
        assert r_tr["need_command"] is False
        assert r_tr["command"] == "add task Check wake"


def test_groq_whisper_stt_priority(monkeypatch):
    from app.api import routes as api_routes

    async def fake_groq_stt(audio_base64, mime_type="audio/wav", wake_hint=False):
        return "Hey Jen, open YouTube"

    monkeypatch.setattr(api_routes, "transcribe_audio_groq", fake_groq_stt)
    with TestClient(app) as client:
        cfg_groq = client.post(
            "/api/brain/config",
            json={"llm_provider": "local", "groq_api_key": "gsk_test_fake_key"},
        ).json()
        assert cfg_groq["groq_configured"] is True
        assert client.get("/api/health").json()["stt"]["provider"] == "groq-whisper"
        r_groq = client.post(
            "/api/voice/transcribe",
            json={"audio_base64": "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=", "mime_type": "audio/wav", "require_wake_word": True, "armed": False},
        ).json()
        assert r_groq["stt_provider"] == "groq-whisper"
        assert r_groq["wake_detected"] is True
        assert r_groq["command"] == "open YouTube"


def test_content_studio_patch_thumbnail_and_publish(monkeypatch, tmp_path):
    import os
    import subprocess
    import imageio_ffmpeg
    from app.api import routes

    sample_mp4 = tmp_path / "flow_clip.mp4"
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [
            ffmpeg_exe, "-y",
            "-f", "lavfi", "-i", "color=c=navy:s=640x360:d=1.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(sample_mp4),
        ],
        capture_output=True,
        check=True,
    )

    async def fake_upload(self, file_path, title, description="", tags=None, privacy_status="public", category_id="22"):
        return {"uploaded": True, "video_id": "YT_FLOW_1", "url": "https://www.youtube.com/watch?v=YT_FLOW_1", "title": title, "privacy": privacy_status}

    async def fake_thumb(self, video_id, image_path):
        return {"thumbnail_set": True, "video_id": video_id}

    monkeypatch.setattr(routes.google_connector.__class__, "upload_youtube_video", fake_upload)
    monkeypatch.setattr(routes.google_connector.__class__, "set_youtube_thumbnail", fake_thumb)

    with TestClient(app) as client:
        prep = client.post(
            "/api/studio/prepare",
            json={"video_path": str(sample_mp4), "corner": "bottom-right", "title_text": "My Flow Video"},
        )
        assert prep.status_code == 200
        prep_res = prep.json()["result"]
        assert prep_res["patched"] is True
        assert prep_res["size"] == "1280x720"
        assert os.path.exists(prep_res["edited_video"])
        assert os.path.exists(prep_res["thumbnail_path"])

        client.put("/api/autonomy", json={"trusted_auto_mode": False})
        pub = client.post(
            "/api/studio/publish",
            json={
                "title": "My Flow AI Video",
                "description": "Created with Flow",
                "video_path": prep_res["edited_video"],
                "thumbnail_path": prep_res["thumbnail_path"],
                "privacy_status": "public",
            },
        ).json()
        assert pub["status"] == "awaiting_confirmation"
        action_id = pub["result"]["id"]

        appr = client.post(f"/api/pending-actions/{action_id}/approve").json()
        assert appr["status"] == "approved"
        assert appr["execution"]["uploaded"] is True
        assert appr["execution"]["privacy"] == "public"
        assert appr["execution"]["thumbnail"]["thumbnail_set"] is True


def test_attachments_desktop_storage_and_flow_shorts_automation(monkeypatch, tmp_path):
    from app.api import routes

    async def fake_prepare_flow(self, flow_url, image_path="", prompt_text="", aspect_ratio="9:16", subject_name=""):
        return {
            "opened_in_chrome": True,
            "cdp_connected": True,
            "url": flow_url,
            "file_attached": bool(image_path),
            "ratio_selected": aspect_ratio == "9:16",
            "prompt_filled": bool(prompt_text),
            "generate_clicked": True,
        }

    assert routes.browser_connector._parse_vehicle_details("BMW F450RR", "bike ASMR") == ("bike", "BMW", "F450RR")
    assert routes.browser_connector._parse_vehicle_details(
        "BMW",
        "BMW F450RR bike flow 9:16 remove watermark and post to youtube shorts in public",
    ) == ("bike", "BMW", "F450RR")
    assert routes.browser_connector._parse_vehicle_details("Porsche 911 GT3 RS", "car") == ("car", "Porsche", "911 GT3 RS")

    seo = routes.browser_connector.parse_chatgpt_seo_package(
        "Title\nWriting\nBMW F450RR Diecast Unboxing | Satisfying ASMR Sounds #Shorts\n"
        "Description\nThe legendary BMW F450RR in miniature form!\n\n#BMW #F450RR #Shorts\n"
        "Hashtags\n#BMW #F450RR #DiecastUnboxing #ASMR #Superbike #Shorts\n"
        "Pinned comment\nHow would you rate this BMW F450RR out of 10?",
        fallback_subject="BMW F450RR",
    )
    assert "BMW F450RR" in seo["title"] and "#Shorts" in seo["title"]
    assert "miniature form" in seo["description"]
    assert "DiecastUnboxing" in seo["tags"]
    assert "out of 10" in seo["pinned_comment"]

    async def fake_chatgpt_seo(self, chatgpt_url="", subject_name="", image_path="", timeout_seconds=180):
        return {
            "ok": True,
            "thumbnail_downloaded": True,
            "tab_closed": True,
            **seo,
        }

    monkeypatch.setattr(routes.browser_connector.__class__, "chrome_prepare_flow_tool", fake_prepare_flow)
    monkeypatch.setattr(routes.browser_connector.__class__, "chrome_run_chatgpt_thumbnail_and_seo", fake_chatgpt_seo)

    with TestClient(app) as client:
        up = client.post(
            "/api/files/attach",
            files=[
                ("files", ("my_folder/car.png", b"\x89PNG\r\n\x1a\nFAKEPNGDATA123456", "image/png")),
                ("files", ("my_folder/notes.txt", b"BMW M4 ASMR Short script", "text/plain")),
            ],
        )
        assert up.status_code == 200
        body = up.json()
        assert body["count"] == 2
        car_att = next(a for a in body["attachments"] if a["name"] == "car.png")
        doc_att = next(a for a in body["attachments"] if a["name"] == "notes.txt")
        assert car_att["kind"] == "image"
        assert "BMW M4 ASMR" in doc_att["preview"]

        st_list = client.get("/api/storage/list?folder=Desktop").json()
        assert "items" in st_list

        doc_read = client.get("/api/storage/read", params={"path": doc_att["path"]}).json()
        assert doc_read["ok"] is True
        assert "BMW M4 ASMR" in doc_read["text_preview"]

        auto = client.post(
            "/api/studio/automate-shorts",
            json={
                "subject_name": "BMW Car",
                "title": "BMW M4 Cold Start ASMR",
                "image_path": car_att["path"],
                "privacy_status": "private",
                "watch_downloads": False,
            },
        )
        assert auto.status_code == 200
        job = auto.json()
        assert job["privacy_status"] == "private"
        assert job["aspect_ratio"] == "9:16"
        assert job["flow_prep"]["file_attached"] is True
        assert job["flow_prep"]["ratio_selected"] is True
        assert "ASMR" in job["prompt"]

        jobs = client.get("/api/studio/jobs").json()["jobs"]
        assert any(j["job_id"] == job["job_id"] for j in jobs)

        # Verify natural chat prompt with attached image routes to Flow Shorts automation (not get_youtube_channel)
        cmd = client.post(
            "/api/command",
            json={
                "message": "MAKE A 9:16 RATIO VIDEO OF THIS BMW F450RR IN GOOGLE FLOW TOOL REMOVE THE FLOE WATERMARK AND POST IN SHORTS IN MY YOUTUBE CHANNEL AS PRIVATE",
                "source": "text",
                "attachments": [car_att],
            },
        )
        assert cmd.status_code == 200
        cmd_body = cmd.json()
        assert cmd_body["tool_results"][0]["tool"] == "automate_flow_to_youtube_shorts"
        assert cmd_body["tool_results"][0]["result"]["subject_name"] == "BMW F450RR"
        assert cmd_body["tool_results"][0]["result"]["privacy_status"] == "private"
        assert cmd_body["tool_results"][0]["result"]["source_image"] == car_att["path"]

        # Verify natural prompt without "video of ..." preserves model & public privacy
        cmd_pub = client.post(
            "/api/command",
            json={
                "message": "BMW F450RR bike flow 9:16 remove watermark and post to youtube shorts in public",
                "source": "text",
                "attachments": [car_att],
            },
        )
        assert cmd_pub.status_code == 200
        pub_body = cmd_pub.json()
        assert pub_body["tool_results"][0]["tool"] == "automate_flow_to_youtube_shorts"
        assert pub_body["tool_results"][0]["result"]["subject_name"] == "BMW F450RR bike"
        assert pub_body["tool_results"][0]["result"]["title"] == "BMW F450RR ASMR"
        assert pub_body["tool_results"][0]["result"]["privacy_status"] == "public"
        assert "BMW F450RR bike" in pub_body["tool_results"][0]["result"]["prompt"]

        async def fake_open_chrome(self, url_or_query, wait_seconds=2.5, reuse_tab=True):
            return {"opened": True, "url": url_or_query}

        monkeypatch.setattr(routes.browser_connector.__class__, "chrome_navigate_and_read", fake_open_chrome)
        open_cg = client.post("/api/command", json={"message": "OPEN CHATGPT", "source": "text"}).json()
        assert open_cg["provider"] == "fast-media"
        assert open_cg["tool_results"][0]["tool"] == "open_in_chrome"
        assert "chatgpt.com/share/6b154261-9ef0-83ec-a2b1-47fbc8c3cde8" in open_cg["tool_results"][0]["result"]["url"]


def test_seven_github_agent_repos_integration(monkeypatch):
    from app.api import routes

    async def fake_bu_run(self, task, max_steps=12, use_existing_chrome=True, headless=False):
        return {
            "ok": True,
            "task": task,
            "llm": "gemini:gemini-3.5-flash-lite",
            "attached_to_chrome_cdp": False,
            "final_result": "Verified arXiv top AI paper title.",
            "visited_urls": ["https://arxiv.org/list/cs.AI/recent"],
        }

    monkeypatch.setattr(routes.browser_use_service.__class__, "run_task", fake_bu_run)

    with TestClient(app) as client:
        # 1. Unified Skills Hub across Scientific, Cybersecurity, Diagram Design, Harness, AgentMemory & OpenViking
        cat = client.get("/api/skills/catalog?q=mitre&limit=10").json()
        assert cat["total_indexed"] >= 1000
        assert cat["packs"]["scientific"] >= 150
        assert cat["packs"]["cybersecurity"] >= 800
        assert cat["packs"]["diagram"] >= 50
        assert len(cat["repos"]) == 7
        assert cat["results"]

        first_id = cat["results"][0]["id"]
        loaded = client.get("/api/skills/read", params={"skill_id": first_id}).json()
        assert loaded["uri"].startswith("viking://")
        assert len(loaded["l2_content"]) > 40

        sci = client.get("/api/skills/catalog?q=biopython&pack=scientific&limit=5").json()
        assert sci["results"] and sci["results"][0]["pack"] == "scientific"

        # 2. Diagram Design 54+ visual types + editorial theme
        dtypes = client.get("/api/diagrams/types").json()["types"]
        assert len(dtypes) >= 50
        diag = client.post(
            "/api/diagrams",
            json={
                "title": "Viking Architecture Stack",
                "diagram_type": "layers",
                "accent": "editorial",
                "source_text": "L0 Abstract, L1 Overview, L2 Full Context",
            },
        ).json()
        assert diag["diagram_type"] == "layers"
        assert "#bf4520" in diag["svg_content"]

        # 3. AgentMemory secret scrubbing + confidence + OpenViking context tree
        mem_secret = client.post(
            "/api/memories",
            json={"content": "Use test token AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz123456 for staging", "category": "devops", "importance": 4},
        ).json()
        assert "[REDACTED_GOOGLE_KEY]" in mem_secret["content"]
        assert mem_secret["viking_uri"].startswith("viking://user/default/memories/devops/")
        assert mem_secret["confidence"] > 0.7

        tree = client.get("/api/memory/context-tree").json()
        assert tree["root"] == "viking://"
        assert any(d["uri"] == "viking://skills/cybersecurity" for d in tree["directories"])

        # 4. Browser Use 1.0.9 agent status & endpoint
        dash = client.get("/api/dashboard").json()
        assert dash["browser_use"]["installed"] is True
        bu_res = client.post("/api/browser/agent", json={"task": "Check top AI paper on arxiv.org"}).json()
        assert bu_res["ok"] is True
        assert "arXiv" in bu_res["final_result"]

        # 5. OpenWhispr-style local Whisper STT engine availability
        assert dash["stt"]["provider"] == "local-whisper"
        assert dash["stt"]["open_whispr_ref"] is True


def test_local_file_management_and_pdf_reading(tmp_path):
    import asyncio
    from app.api import routes
    from app.providers.llm_provider import ToolCall
    from app.services.storage_service import manage_local_file, organize_local_folder, read_local_document

    # 1. File management operations (create_folder, copy, rename, move, organize)
    work_dir = tmp_path / "desktop_sim"
    folder_a = work_dir / "Notes"
    assert manage_local_file("create_folder", str(folder_a))["ok"] is True
    assert folder_a.is_dir()

    note_file = work_dir / "lecture.txt"
    note_file.write_text("Quantum mechanics notes", encoding="utf-8")
    copied = manage_local_file("copy", str(note_file), str(work_dir / "lecture_copy.txt"))
    assert copied["ok"] is True
    renamed = manage_local_file("rename", str(work_dir / "lecture_copy.txt"), "lecture_v2.txt")
    assert renamed["ok"] is True
    assert (work_dir / "lecture_v2.txt").exists()

    moved = manage_local_file("move", str(work_dir / "lecture_v2.txt"), str(folder_a))
    assert moved["ok"] is True
    assert (folder_a / "lecture_v2.txt").exists()

    org = organize_local_folder(str(work_dir))
    assert org["ok"] is True
    assert (work_dir / "Documents" / "lecture.txt").exists()

    # 2. Delete uses Confirm-Before-Act when Trusted Auto-Mode is OFF, then executes on 1-click approve
    with TestClient(app) as client:
        client.put("/api/autonomy", json={"trusted_auto_mode": False})
        del_res = asyncio.run(
            routes.orchestrator_service._dispatch_tool(
                ToolCall("manage_local_file", {"action": "delete", "source_path": str(work_dir / "Documents" / "lecture.txt")})
            )
        )
        assert del_res["status"] == "awaiting_confirmation"
        action_id = del_res["result"]["id"]
        appr = client.post(f"/api/pending-actions/{action_id}/approve").json()
        assert appr["status"] == "approved"
        assert appr["execution"]["ok"] is True
        assert not (work_dir / "Documents" / "lecture.txt").exists()

    # 3. PDF reading via pypdf
    pdf_path = tmp_path / "sample.pdf"
    pdf_bytes = (
        b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>endobj\n"
        b"4 0 obj<< /Length 44 >>stream\nBT /F1 18 Tf 20 80 Td (Hello Jennifer PDF) Tj ET\nendstream\nendobj\n"
        b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n0000000241 00000 n \n0000000335 00000 n \n"
        b"trailer<< /Size 6 /Root 1 0 R >>\nstartxref\n405\n%%EOF\n"
    )
    pdf_path.write_bytes(pdf_bytes)
    pdf_doc = read_local_document(str(pdf_path))
    assert pdf_doc["ok"] is True
    assert "Hello Jennifer PDF" in pdf_doc["text_preview"]
