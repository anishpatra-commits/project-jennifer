const state = {
  dashboard: null,
  listening: false,
  speaking: false,
  voiceEnabled: true,
  selectedVoice: localStorage.getItem("jennifer_voice") || "en-US-AvaNeural",
  liveAlerts: [],
  pendingAttachments: [],
  wakeEnabled: localStorage.getItem("jennifer_wake") !== "0",
  wakeRec: null,
  wakeArmed: false,
  wakeArmedUntil: 0,
  wakeArmedCmd: "",
  wakeResultOffset: 0,
  wakeSilenceTimer: null,
  wakeRestartTimer: null,
  wakeStream: null,
  wakeAudioCtx: null,
  wakeGain: null,
  wakeProc: null,
  wakeSpeechResultSeen: false,
  wakeUseVadFallback: false,
  wakeVadMissCount: 0,
  lastSpeechRecEventAt: 0,
  wakeConsecutiveErrors: 0,
  lastSpokeEndedAt: 0,
  lastChimeAt: 0,
  wakeUploadBusy: false,
  wakeQueue: [],
  activeAudio: null,
};

function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Request failed");
  }
  return res.json();
}

function setText(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

function renderAlerts() {
  const el = document.getElementById("liveAlertsContainer");
  if (!el) return;
  el.innerHTML = state.liveAlerts
    .map(
      (a) => `
      <div class="alert-toast">
        <span><strong>${esc(a.title)}:</strong> ${esc(a.message)}</span>
        <button type="button" class="btn-ghost" data-dismiss-alert="${a.id}">✕</button>
      </div>`
    )
    .join("");
}

function renderAttachmentsBar() {
  const bar = document.getElementById("holoAttachBar");
  if (!bar) return;
  if (!state.pendingAttachments.length) {
    bar.innerHTML = "";
    return;
  }
  bar.innerHTML = state.pendingAttachments
    .map(
      (a, idx) => `
      <span class="attach-chip">
        <span>${a.kind === "image" ? "🖼️" : a.kind === "video" ? "🎬" : "📄"} ${esc(a.name)}</span>
        <button type="button" data-remove-att="${idx}" title="Remove">✕</button>
      </span>`
    )
    .join("");
}

async function uploadSelectedFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  const fd = new FormData();
  for (const f of files) {
    fd.append("files", f, f.webkitRelativePath || f.name);
  }
  setText("holoMicHint", `Uploading ${files.length} file(s)...`);
  try {
    const res = await fetch("/api/files/attach", { method: "POST", body: fd });
    if (!res.ok) throw new Error("Upload failed");
    const data = await res.json();
    state.pendingAttachments.push(...(data.attachments || []));
    renderAttachmentsBar();
    setText("holoMicHint", `Attached ${data.count || 0} item(s). Tell Jennifer what to do with them.`);
  } catch (err) {
    setText("holoMicHint", `Attach error: ${err.message}`);
  }
}

function extractInlineSvgs(toolList) {
  const svgs = [];
  for (const item of toolList || []) {
    const svg = item?.result?.svg_content;
    if (typeof svg === "string" && svg.trim().startsWith("<svg")) {
      svgs.push(svg);
    }
  }
  return svgs;
}

function extractCitations(toolList) {
  const localCits = [];
  const webCits = [];
  for (const item of toolList || []) {
    const r = item?.result;
    if (!r || typeof r !== "object") continue;
    for (const lc of r.local_citations || []) localCits.push(lc);
    for (const wc of r.web_citations || []) webCits.push(wc);
  }
  return { localCits, webCits };
}

function renderCitationBadges(localCits, webCits) {
  if (!localCits.length && !webCits.length) return "";
  const localHtml = localCits
    .slice(0, 5)
    .map((c) => {
      const pageNote = c.page ? ` p.${c.page}` : "";
      const tip = `${c.file_path}\n${c.snippet || ""}`;
      return `<button type="button" class="citation-badge local" data-open-local-doc="${esc(c.file_path)}" title="${esc(tip)}">📄 ${esc(c.file_name || "File")} · ${esc(c.section || "Section")}${esc(pageNote)}</button>`;
    })
    .join("");
  const webHtml = webCits
    .slice(0, 5)
    .map((w) => {
      const url = /^https?:\/\//i.test(w.url || "") ? w.url : "#";
      return `<a class="citation-badge web" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(w.snippet || w.url)}">🌐 ${esc(w.title || url)}</a>`;
    })
    .join("");
  return `<div class="citations-row">${localHtml}${webHtml}</div>`;
}

function renderChatHistory(history) {
  const feed = document.getElementById("holoChatFeed");
  if (!feed) return;
  if (!history || !history.length) {
    feed.innerHTML = `<p class="empty-msg">Say or type anything—Flow 9:16 Shorts, Chrome tabs, diagrams, web tasks, WhatsApp, or memory.</p>`;
    return;
  }
  feed.innerHTML = history
    .slice(-30)
    .map((m) => {
      const cls = m.role === "user" ? "user" : "assistant";
      const svgs = m.role === "assistant" ? extractInlineSvgs(m.tool_calls) : [];
      const svgMarkup = svgs.map((s) => `<div class="diagram-svg-wrap">${s}</div>`).join("");
      const { localCits, webCits } = m.role === "assistant" ? extractCitations(m.tool_calls) : { localCits: [], webCits: [] };
      const citsMarkup = renderCitationBadges(localCits, webCits);
      const toolsNote =
        m.role === "assistant" && m.tool_calls?.length
          ? `<div class="chat-meta">${esc(m.tool_calls.map((t) => t.tool || "").filter(Boolean).join(" · "))}</div>`
          : "";
      return `<div class="chat-msg ${cls}"><div>${esc(m.content).replace(/\n/g, "<br>")}</div>${svgMarkup}${citsMarkup}${toolsNote}</div>`;
    })
    .join("");
  feed.scrollTop = feed.scrollHeight;
}

function renderDashboard(d) {
  state.dashboard = d;
  setText("todayLabel", d.today || "—");
  const ch = d.character || {};
  setText("moodHeadline", `Mood: ${ch.mood || "Devoted"}`);
  setText("holoMoodChip", `♥ ${ch.mood || "Devoted"} · ${ch.affection ?? 88}%`);
  setText("holoEmpathyWhisper", `"${ch.empathy_note || "Right here with you—tell me what you need."}"`);

  const brainBadge = document.getElementById("brainBadge");
  if (brainBadge) {
    brainBadge.textContent = `Brain: ${d.active_llm_provider || "auto"}`;
  }
  const bs = d.brain_status || {};
  const bSel = document.getElementById("brainProviderSelect");
  if (bSel && bs.llm_provider && document.activeElement !== bSel) bSel.value = bs.llm_provider;
  const oInp = document.getElementById("ollamaModelInput");
  if (oInp && bs.ollama_model && document.activeElement !== oInp) oInp.value = bs.ollama_model;
  const gKeyPill = document.getElementById("geminiKeyStatusPill");
  const gKeyInp = document.getElementById("geminiKeyInput");
  if (gKeyPill) {
    gKeyPill.textContent = bs.gemini_configured ? "✓ Key Saved" : "No Key";
    gKeyPill.className = `glass-pill ${bs.gemini_configured ? "pill-synced" : "pill-offline"}`;
  }
  if (gKeyInp) {
    gKeyInp.placeholder = bs.gemini_configured
      ? "Gemini API key saved (leave blank to keep)"
      : "Gemini API Key (AIza...)";
  }
  const groqPill = document.getElementById("groqKeyStatusPill");
  const groqInp = document.getElementById("groqKeyInput");
  const groqOn = Boolean(bs.groq_configured || d.stt?.groq_configured);
  if (groqPill) {
    groqPill.textContent = groqOn ? "✓ Groq Whisper" : "Local Whisper";
    groqPill.className = `glass-pill ${groqOn ? "pill-synced" : "pill-cyan"}`;
  }
  if (groqInp) {
    groqInp.placeholder = groqOn
      ? "Groq Whisper key saved (leave blank to keep)"
      : "Groq Free Whisper Key (gsk_...) — optional ~250ms voice";
  }

  const gStat = d.google_status || {};
  const gAuthPill = document.getElementById("googleOAuthStatusPill");
  if (gAuthPill) {
    if (gStat.oauth_connected) {
      gAuthPill.textContent = `✓ ${gStat.account_email || "Connected"}`;
      gAuthPill.className = "glass-pill pill-synced";
    } else if (gStat.oauth_configured) {
      gAuthPill.textContent = "✓ OAuth Keys Saved";
      gAuthPill.className = "glass-pill pill-cyan";
    } else {
      gAuthPill.textContent = "Not Connected";
      gAuthPill.className = "glass-pill pill-offline";
    }
  }
  const gcId = document.getElementById("gClientIdInput");
  const gcSec = document.getElementById("gClientSecretInput");
  if (gcId && gStat.oauth_configured) gcId.placeholder = "Client ID saved (leave blank unless changing)";
  if (gcSec && gStat.oauth_configured) gcSec.placeholder = "Client Secret saved (leave blank unless changing)";

  const v = d.voice || {};
  const vSel = document.getElementById("voicePresetSelect");
  if (vSel) vSel.value = state.selectedVoice;
  setText("voiceBadge", `Voice: ${v.provider || "edge-tts"} (♀)`);

  // Chrome, WhatsApp, Autonomy
  const cStat = d.chrome_status || {};
  const cPill = document.getElementById("chromeStatusPill");
  if (cPill) {
    cPill.textContent = cStat.cdp_online ? `CDP Online (${cStat.tabs_count || 0} tabs)` : "Chrome Ready";
    cPill.className = `glass-pill ${cStat.cdp_online ? "pill-synced" : "pill-cyan"}`;
  }

  const waStat = d.whatsapp_status || {};
  const waPill = document.getElementById("waStatusPill");
  if (waPill) {
    waPill.textContent = waStat.connected ? `Connected (${waStat.user || "Live"})` : "Offline";
    waPill.className = `glass-pill ${waStat.connected ? "pill-synced" : "pill-cyan"}`;
  }
  const qrWrap = document.getElementById("waQrWrap");
  if (qrWrap) {
    if (!waStat.connected && waStat.qr_data_url) {
      qrWrap.classList.remove("hidden");
      qrWrap.innerHTML = `<img src="${esc(waStat.qr_data_url)}" alt="WhatsApp QR" style="max-width:190px;border-radius:12px;" />`;
    } else {
      qrWrap.classList.add("hidden");
      qrWrap.innerHTML = "";
    }
  }

  const guardBanner = document.getElementById("holoGuardrailBanner");
  if (guardBanner) {
    guardBanner.className = d.trusted_auto_mode ? "banner-safe warn" : "banner-safe";
    guardBanner.textContent = d.trusted_auto_mode
      ? "Trusted Auto-Mode ON: external actions run automatically."
      : "Confirm-Before-Act ON: high-impact actions ask 1-click approval.";
  }

  // Inline pending approvals above chat
  const pendingWrap = document.getElementById("holoPendingInline");
  const pending = d.pending_actions || [];
  if (pendingWrap) {
    if (!pending.length) {
      pendingWrap.classList.add("hidden");
      pendingWrap.innerHTML = "";
    } else {
      pendingWrap.classList.remove("hidden");
      pendingWrap.innerHTML = pending
        .map(
          (a) => `
          <div class="pending-card">
            <div><strong>Approval:</strong> ${esc(a.summary)}</div>
            <div style="display:flex;gap:6px;">
              <button type="button" class="btn-emerald" data-approve-action="${a.id}">Approve</button>
              <button type="button" class="btn-danger" data-reject-action="${a.id}">Reject</button>
            </div>
          </div>`
        )
        .join("");
    }
  }

  renderChatHistory(d.chat_history || []);
}

async function loadDashboard() {
  try {
    const d = await api("/api/dashboard");
    renderDashboard(d);
    if (d && d.bg_media) {
      const isVid = d.bg_media.endsWith(".mp4") || d.bg_media.endsWith(".webm");
      const v = document.getElementById("jenniferBgVideo");
      const g = document.getElementById("jenniferBgAnim");
      const staticImg = document.querySelector(".fullscreen-holo-img");
      if (isVid && v) {
        if (!v.src.endsWith(d.bg_media)) {
          v.src = d.bg_media;
          v.classList.remove("hidden");
          if (staticImg) staticImg.classList.add("hidden");
          v.play().catch(() => {});
        }
      } else if (!isVid && g) {
        if (!g.src.endsWith(d.bg_media)) {
          g.src = d.bg_media;
          g.classList.remove("hidden");
          if (staticImg) staticImg.classList.add("hidden");
        }
      }
    }
  } catch (err) {
    console.warn("Dashboard load failed:", err.message);
  }
}

function setSpeakingUI(on) {
  state.speaking = on;
  document.getElementById("holoWave")?.classList.toggle("speaking", on);
  if (on) {
    setText("holoVoiceLabel", "Jennifer is speaking...");
  } else if (!state.listening) {
    setText("holoVoiceLabel", state.wakeEnabled ? 'Listening for "Hey Jen"' : "Jennifer is waiting");
  }
}

async function speakReply(text) {
  if (!state.voiceEnabled || !text) return;
  try {
    if (state.activeAudio) {
      state.activeAudio.pause();
      state.activeAudio = null;
    }
    setSpeakingUI(true);
    const url = `/api/voice/stream?text=${encodeURIComponent(text.slice(0, 750))}&voice=${encodeURIComponent(state.selectedVoice)}`;
    const audio = new Audio(url);
    state.activeAudio = audio;
    audio.onended = () => {
      state.lastSpokeEndedAt = Date.now();
      setSpeakingUI(false);
    };
    audio.onerror = () => {
      state.lastSpokeEndedAt = Date.now();
      setSpeakingUI(false);
    };
    await audio.play();
  } catch {
    state.lastSpokeEndedAt = Date.now();
    setSpeakingUI(false);
  }
}

async function sendCommand(message, source = "text") {
  const clean = (message || "").trim();
  if (!clean) return;
  const atts = [...state.pendingAttachments];
  state.pendingAttachments = [];
  renderAttachmentsBar();

  const feed = document.getElementById("holoChatFeed");
  if (feed) {
    const empty = feed.querySelector(".empty-msg");
    if (empty) empty.remove();
    const uDiv = document.createElement("div");
    uDiv.className = "chat-msg user";
    uDiv.textContent = clean;
    feed.appendChild(uDiv);
    feed.scrollTop = feed.scrollHeight;
  }

  setText("holoVoiceLabel", "Jennifer is thinking...");
  try {
    const res = await api("/api/command", {
      method: "POST",
      body: JSON.stringify({ message: clean, source, attachments: atts }),
    });
    if (res.reply) speakReply(res.reply);
    await loadDashboard();
    return res;
  } catch (err) {
    setText("holoMicHint", `Error: ${err.message}`);
    setText("holoVoiceLabel", "Jennifer is waiting");
  }
}

// Wake-word ("Hey Jen") matching
const HEY_JEN_RE = /(?:^|[\s,.;:!?])(?:hey|hi|ok|okay|hello|yo|listen|he|a)[\s,.:;-]*(?:jen|jenn|jenny|jennifer|gen|gem|gemma|jean|jan|jane|jain|jaan|jin|jun|jay|gin|jim|john|zen|chen|shen|jam|jeff|jess)\b[\s,.:;!?-]*/i;
const DIRECT_JEN_RE = /^\s*(?:heyjen|heygen|jennifer|jenny|genny|jen)[\s,.:;!?-]+/i;

function matchHeyJen(text) {
  const clean = String(text || "").replace(/\s+/g, " ").trim();
  if (!clean) return { matched: false, after: "" };
  const m = clean.match(HEY_JEN_RE);
  if (m) return { matched: true, after: clean.slice(m.index + m[0].length).trim() };
  const d = clean.match(DIRECT_JEN_RE);
  if (d) return { matched: true, after: clean.slice(d.index + d[0].length).trim() };
  return { matched: false, after: "" };
}

function isWakeArmedNow() {
  if (!state.wakeArmed) return false;
  if (Date.now() > state.wakeArmedUntil) {
    state.wakeArmed = false;
    state.wakeArmedCmd = "";
    document.getElementById("holoMicBtn")?.classList.remove("listening");
    return false;
  }
  return true;
}

function playWakeChime() {
  state.lastChimeAt = Date.now();
  try {
    const ctx = state.wakeAudioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === "suspended") ctx.resume();
    [880, 1320].forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      const t0 = ctx.currentTime + idx * 0.09;
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, t0);
      gain.gain.setValueAtTime(0.001, t0);
      gain.gain.exponentialRampToValueAtTime(0.2, t0 + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.001, t0 + 0.12);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t0);
      osc.stop(t0 + 0.12);
    });
  } catch {}
}

async function dispatchWakeCommand(cmdText) {
  clearTimeout(state.wakeSilenceTimer);
  state.wakeArmed = false;
  state.wakeArmedUntil = 0;
  state.wakeArmedCmd = "";
  document.getElementById("holoMicBtn")?.classList.remove("listening");
  const clean = (cmdText || "").trim();
  if (!clean) {
    setText("holoVoiceLabel", state.wakeEnabled ? 'Listening for "Hey Jen"' : "Jennifer is waiting");
    return;
  }
  setText("holoMicHint", `Hey Jen → "${clean}"`);
  await sendCommand(clean, "voice");
  if (!state.speaking) {
    setText("holoVoiceLabel", state.wakeEnabled ? 'Listening for "Hey Jen"' : "Jennifer is waiting");
  }
}

function encodeWav16kBase64(int16Samples, sampleRate = 16000) {
  let samples = int16Samples;
  let maxAbs = 0;
  for (let i = 0; i < samples.length; i++) {
    const a = Math.abs(samples[i]);
    if (a > maxAbs) maxAbs = a;
  }
  // Gentle normalization only for real speech so quiet room hiss is never amplified into hallucinations.
  if (maxAbs > 650 && maxAbs < 16000) {
    const gain = Math.min(3.5, 20000 / maxAbs);
    const boosted = new Int16Array(samples.length);
    for (let i = 0; i < samples.length; i++) {
      boosted[i] = Math.max(-32767, Math.min(32767, Math.round(samples[i] * gain)));
    }
    samples = boosted;
  }
  const dataBytes = samples.length * 2;
  const buf = new ArrayBuffer(44 + dataBytes);
  const v = new DataView(buf);
  const w = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
  w(0, "RIFF");
  v.setUint32(4, 36 + dataBytes, true);
  w(8, "WAVE");
  w(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, sampleRate, true);
  v.setUint32(28, sampleRate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  w(36, "data");
  v.setUint32(40, dataBytes, true);
  let off = 44;
  for (let i = 0; i < samples.length; i++, off += 2) v.setInt16(off, samples[i], true);
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

function downsampleTo16k(floatBuf, inRate) {
  const ratio = inRate / 16000;
  const outLen = Math.max(1, Math.floor(floatBuf.length / ratio));
  const out = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const s = Math.max(-1, Math.min(1, floatBuf[Math.floor(i * ratio)] || 0));
    out[i] = s < 0 ? s * 32768 : s * 32767;
  }
  return out;
}

function computeSliceRms(int16Samples) {
  if (!int16Samples || !int16Samples.length) return 0;
  let sum = 0;
  for (let i = 0; i < int16Samples.length; i++) {
    const f = int16Samples[i] / 32768.0;
    sum += f * f;
  }
  return Math.sqrt(sum / int16Samples.length);
}

async function processWakeAudioSlice(int16Samples) {
  if (!state.wakeEnabled || state.listening) return;
  if (computeSliceRms(int16Samples) < 0.006) return;
  if (state.wakeUploadBusy) {
    if (isWakeArmedNow()) {
      state.wakeQueue = [int16Samples];
    }
    return;
  }
  state.wakeUploadBusy = true;
  let pendingCommand = "";
  try {
    const b64 = encodeWav16kBase64(int16Samples, 16000);
    const armed = isWakeArmedNow();
    setText("holoMicHint", armed ? "Whisper: hearing command..." : 'Whisper: checking "Hey Jen"...');
    const res = await api("/api/voice/transcribe", {
      method: "POST",
      body: JSON.stringify({ audio_base64: b64, mime_type: "audio/wav", require_wake_word: true, armed }),
    });
    if (!state.wakeEnabled) return;
    if (res?.wake_detected && res?.need_command) {
      state.wakeArmed = true;
      state.wakeArmedUntil = Date.now() + 9000;
      playWakeChime();
      document.getElementById("holoMicBtn")?.classList.add("listening");
      setText("holoVoiceLabel", "Hey Jen heard — speak...");
      setText("holoMicHint", "Listening for your command...");
      return;
    }
    if (res?.wake_detected && res?.command) {
      playWakeChime();
      pendingCommand = res.command;
      state.wakeArmed = false;
      state.wakeArmedUntil = 0;
      document.getElementById("holoMicBtn")?.classList.remove("listening");
    } else if (res?.transcript) {
      setText("holoMicHint", `Heard (say "Hey Jen ..."): "${res.transcript}"`);
    } else {
      setText("holoMicHint", 'Whisper active — say "Hey Jen, ..."');
    }
  } catch (err) {
    setText("holoMicHint", `Voice check error: ${err.message}`);
  } finally {
    state.wakeUploadBusy = false;
    if (!pendingCommand && state.wakeQueue.length && state.wakeEnabled && !state.listening) {
      processWakeAudioSlice(state.wakeQueue.shift());
    }
  }
  if (pendingCommand) {
    await dispatchWakeCommand(pendingCommand);
    if (state.wakeQueue.length && state.wakeEnabled && !state.listening) {
      processWakeAudioSlice(state.wakeQueue.shift());
    }
  }
}

async function startWakeVadLoop() {
  if (!state.wakeEnabled || state.wakeProc) return;
  if (!navigator.mediaDevices?.getUserMedia) {
    startWakeSpeechLoop();
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    if (!state.wakeEnabled) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === "suspended") {
      try { await ctx.resume(); } catch {}
    }
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const muteGain = ctx.createGain();
    muteGain.gain.value = 0;
    src.connect(proc);
    proc.connect(muteGain);
    muteGain.connect(ctx.destination);

    let preRoll = [];
    let chunks = [];
    let totalSamples = 0;
    let inSpeech = false;
    let consecutiveVoice = 0;
    let warmupFrames = 0;
    let lastVoiceAt = 0;
    let speechStartedAt = 0;
    let noiseFloor = 0.003;

    proc.onaudioprocess = (ev) => {
      if (
        !state.wakeEnabled ||
        state.listening ||
        state.speaking ||
        Date.now() - state.lastSpokeEndedAt < 650 ||
        Date.now() - (state.lastChimeAt || 0) < 350
      ) {
        preRoll = [];
        chunks = [];
        totalSamples = 0;
        inSpeech = false;
        consecutiveVoice = 0;
        return;
      }
      const pcm = ev.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < pcm.length; i++) sum += pcm[i] * pcm[i];
      const rms = Math.sqrt(sum / pcm.length);
      const s16 = downsampleTo16k(pcm, ctx.sampleRate);

      // Calibrate ambient noise floor on first ~8 frames before arming VAD trigger.
      if (warmupFrames < 8) {
        noiseFloor = warmupFrames === 0 ? rms : noiseFloor * 0.8 + rms * 0.2;
        warmupFrames += 1;
        preRoll.push(s16);
        if (preRoll.length > 6) preRoll.shift();
        return;
      }

      if (!inSpeech) noiseFloor = noiseFloor * 0.95 + Math.min(rms, 0.02) * 0.05;
      const threshold = Math.max(0.008, noiseFloor * 2.6);
      const now = Date.now();

      if (rms >= threshold) {
        consecutiveVoice += 1;
        lastVoiceAt = now;
        if (!inSpeech && consecutiveVoice >= 2) {
          inSpeech = true;
          speechStartedAt = now;
          chunks = [...preRoll];
          totalSamples = chunks.reduce((acc, c) => acc + c.length, 0);
          preRoll = [];
          setText("holoMicHint", '🎙️ Hearing voice — keep speaking...');
        }
      } else {
        consecutiveVoice = 0;
      }

      if (inSpeech) {
        chunks.push(s16);
        totalSamples += s16.length;
        if ((now - lastVoiceAt > 720 && totalSamples >= 4800) || (now - speechStartedAt > 7000)) {
          const merged = new Int16Array(totalSamples);
          let off = 0;
          for (const c of chunks) { merged.set(c, off); off += c.length; }
          chunks = [];
          totalSamples = 0;
          inSpeech = false;
          consecutiveVoice = 0;
          processWakeAudioSlice(merged);
        }
      } else {
        preRoll.push(s16);
        if (preRoll.length > 6) preRoll.shift();
      }
    };

    state.wakeStream = stream;
    state.wakeAudioCtx = ctx;
    state.wakeGain = muteGain;
    state.wakeProc = proc;
    if (ctx.state === "suspended") {
      setText("holoMicHint", 'Tap anywhere once to activate "Hey Jen" mic');
      const unlock = async () => {
        try { await ctx.resume(); } catch {}
        if (ctx.state === "running" && state.wakeEnabled) {
          setText("holoMicHint", 'Whisper active — say "Hey Jen, ..."');
        }
      };
      document.addEventListener("pointerdown", unlock, { once: true });
      document.addEventListener("keydown", unlock, { once: true });
    } else {
      setText("holoMicHint", 'Whisper active — say "Hey Jen, ..."');
    }
  } catch {
    startWakeSpeechLoop();
  }
}

function stopWakeVadLoop() {
  try { state.wakeProc?.disconnect(); } catch {}
  try { state.wakeGain?.disconnect(); } catch {}
  try { state.wakeAudioCtx?.close(); } catch {}
  if (state.wakeStream) state.wakeStream.getTracks().forEach((t) => t.stop());
  state.wakeStream = null;
  state.wakeAudioCtx = null;
  state.wakeGain = null;
  state.wakeProc = null;
}

function startWakeSpeechLoop() {
  if (!state.wakeEnabled || state.listening) return;
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) return;

  if (state.wakeRec) {
    try { state.wakeRec.stop(); } catch {}
    state.wakeRec = null;
  }
  const rec = new SpeechRec();
  rec.lang = "en-US";
  rec.continuous = true;
  rec.interimResults = true;
  state.wakeResultOffset = 0;

  rec.onresult = (evt) => {
    if (!state.wakeEnabled || state.speaking || state.listening || Date.now() - state.lastSpokeEndedAt < 500) {
      state.wakeResultOffset = evt.results.length;
      return;
    }
    let combined = "";
    for (let i = state.wakeResultOffset; i < evt.results.length; i++) {
      const txt = evt.results[i]?.[0]?.transcript || "";
      if (txt) combined += (combined ? " " : "") + txt.trim();
    }
    if (!combined) return;

    if (isWakeArmedNow()) {
      const parsed = matchHeyJen(combined);
      const after = parsed.matched ? parsed.after : combined.trim();
      state.wakeArmedCmd = after;
      state.wakeArmedUntil = Date.now() + 9000;
      if (after) setText("holoMicHint", `Hearing: "${after}"`);
      clearTimeout(state.wakeSilenceTimer);
      state.wakeSilenceTimer = setTimeout(() => {
        state.wakeResultOffset = evt.results.length;
        dispatchWakeCommand(state.wakeArmedCmd);
      }, after ? 1500 : 7000);
      return;
    }

    const parsed = matchHeyJen(combined);
    if (parsed.matched) {
      state.wakeArmed = true;
      state.wakeArmedUntil = Date.now() + 9000;
      state.wakeArmedCmd = parsed.after;
      playWakeChime();
      document.getElementById("holoMicBtn")?.classList.add("listening");
      setText("holoVoiceLabel", "Hey Jen heard — speak...");
      setText("holoMicHint", parsed.after ? `Hearing: "${parsed.after}"` : "Listening for your command...");
      clearTimeout(state.wakeSilenceTimer);
      state.wakeSilenceTimer = setTimeout(() => {
        state.wakeResultOffset = evt.results.length;
        dispatchWakeCommand(state.wakeArmedCmd);
      }, parsed.after ? 1500 : 7000);
      return;
    }

    setText("holoMicHint", `Heard: "${combined}" (say "Hey Jen ..." to run)`);
    for (let i = state.wakeResultOffset; i < evt.results.length; i++) {
      if (evt.results[i].isFinal) state.wakeResultOffset = i + 1;
      else break;
    }
  };

  rec.onend = () => {
    if (state.wakeRec !== rec) return;
    state.wakeRec = null;
    if (isWakeArmedNow() && state.wakeArmedCmd.trim()) {
      dispatchWakeCommand(state.wakeArmedCmd);
    }
    if (state.wakeEnabled && !state.listening) {
      clearTimeout(state.wakeRestartTimer);
      state.wakeRestartTimer = setTimeout(() => startWakeSpeechLoop(), 350);
    }
  };

  state.wakeRec = rec;
  try { rec.start(); } catch {}
}

function toggleHeyJenWake() {
  state.wakeEnabled = !state.wakeEnabled;
  localStorage.setItem("jennifer_wake", state.wakeEnabled ? "1" : "0");
  const btn = document.getElementById("holoWakeBtn");
  btn?.classList.toggle("wake-on", state.wakeEnabled);
  if (btn) btn.title = `Wake Word 'Hey Jen': ${state.wakeEnabled ? "ON" : "OFF"}`;
  if (state.wakeEnabled) {
    setText("holoVoiceLabel", 'Listening for "Hey Jen"');
    startWakeVadLoop();
  } else {
    clearTimeout(state.wakeSilenceTimer);
    clearTimeout(state.wakeRestartTimer);
    try { state.wakeRec?.stop(); } catch {}
    state.wakeRec = null;
    stopWakeVadLoop();
    setText("holoVoiceLabel", "Jennifer is waiting");
    setText("holoMicHint", "");
  }
}

let oneShotStopFn = null;

async function toggleOneShotMic() {
  if (state.listening && oneShotStopFn) {
    oneShotStopFn();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) {
    setText("holoMicHint", "Microphone API unavailable in this browser.");
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === "suspended") {
      try { await ctx.resume(); } catch {}
    }
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const gain = ctx.createGain();
    gain.gain.value = 0;
    src.connect(proc);
    proc.connect(gain);
    gain.connect(ctx.destination);

    const inp = document.getElementById("holoCommandInput");
    const prefix = inp ? inp.value.trimEnd() : "";
    let userEditedManually = false;
    const onManualInput = (ev) => {
      if (ev.isTrusted) userEditedManually = true;
    };
    inp?.addEventListener("input", onManualInput);

    state.listening = true;
    document.getElementById("holoMicBtn")?.classList.add("listening");
    setText("holoVoiceLabel", "🎙️ Dictating into chat...");
    setText("holoMicHint", "Speak naturally—words type into chat so you can edit before sending (pause or click Mic to stop).");

    // Start live SpeechRecognition preview alongside audio capture so text types into the chat box immediately.
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    let liveRec = null;
    if (SpeechRec) {
      try {
        liveRec = new SpeechRec();
        liveRec.lang = "en-US";
        liveRec.continuous = true;
        liveRec.interimResults = true;
        liveRec.onresult = (evt) => {
          if (stopped || userEditedManually || !inp) return;
          let liveTxt = "";
          for (let i = 0; i < evt.results.length; i++) {
            const t = evt.results[i]?.[0]?.transcript || "";
            if (t) liveTxt += (liveTxt ? " " : "") + t.trim();
          }
          if (liveTxt) {
            inp.value = prefix ? `${prefix} ${liveTxt}` : liveTxt;
            inp.scrollLeft = inp.scrollWidth;
          }
        };
        liveRec.onerror = () => {};
        liveRec.start();
      } catch {
        liveRec = null;
      }
    }

    const chunks = [];
    let total = 0;
    let spoke = false;
    let lastVoice = Date.now();
    const startedAt = Date.now();
    let stopped = false;

    const finishCapture = async () => {
      if (stopped) return;
      stopped = true;
      oneShotStopFn = null;
      state.listening = false;
      document.getElementById("holoMicBtn")?.classList.remove("listening");
      inp?.removeEventListener("input", onManualInput);
      try { liveRec?.stop(); } catch {}
      try { proc.disconnect(); gain.disconnect(); ctx.close(); } catch {}
      stream.getTracks().forEach((t) => t.stop());

      if (total < 2400) {
        setText("holoVoiceLabel", state.wakeEnabled ? 'Listening for "Hey Jen"' : "Jennifer is waiting");
        return;
      }
      const merged = new Int16Array(total);
      let off = 0;
      for (const c of chunks) { merged.set(c, off); off += c.length; }
      if (computeSliceRms(merged) < 0.005) {
        if (!inp?.value.trim()) setText("holoMicHint", "Didn't catch clear speech—try speaking closer to the mic.");
        setText("holoVoiceLabel", state.wakeEnabled ? 'Listening for "Hey Jen"' : "Jennifer is waiting");
        return;
      }
      setText("holoVoiceLabel", "Polishing text with Whisper...");
      try {
        const b64 = encodeWav16kBase64(merged, 16000);
        const res = await api("/api/voice/transcribe", {
          method: "POST",
          body: JSON.stringify({ audio_base64: b64, mime_type: "audio/wav", require_wake_word: false, armed: true }),
        });
        const clean = (res?.transcript || "").trim();
        if (clean && inp && !userEditedManually) {
          inp.value = prefix ? `${prefix} ${clean}` : clean;
          inp.focus();
          const endPos = inp.value.length;
          try { inp.setSelectionRange(endPos, endPos); } catch {}
          setText("holoMicHint", "✏️ Typed in chat box — edit any word if needed, then press Enter or Send.");
        } else if (inp?.value.trim()) {
          inp.focus();
          setText("holoMicHint", "✏️ Ready in chat box — edit if needed, then press Enter or Send.");
        } else {
          setText("holoMicHint", "Didn't catch clear speech—try again.");
        }
      } catch (err) {
        if (inp?.value.trim()) {
          inp.focus();
          setText("holoMicHint", "✏️ Live draft kept in chat box — edit & press Send.");
        } else {
          setText("holoMicHint", `Whisper error: ${err.message}`);
        }
      } finally {
        if (!state.speaking) setText("holoVoiceLabel", state.wakeEnabled ? 'Listening for "Hey Jen"' : "Jennifer is waiting");
      }
    };
    oneShotStopFn = finishCapture;

    proc.onaudioprocess = (ev) => {
      if (stopped) return;
      const pcm = ev.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < pcm.length; i++) sum += pcm[i] * pcm[i];
      const rms = Math.sqrt(sum / pcm.length);
      const s16 = downsampleTo16k(pcm, ctx.sampleRate);
      chunks.push(s16);
      total += s16.length;
      if (rms > 0.007) {
        spoke = true;
        lastVoice = Date.now();
      }
      if ((spoke && Date.now() - lastVoice > 1100) || Date.now() - startedAt > 18000) {
        finishCapture();
      }
    };
  } catch (err) {
    setText("holoMicHint", `Mic blocked: ${err.message}`);
  }
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  const badge = document.getElementById("wsBadge");
  ws.onopen = () => {
    if (badge) {
      badge.textContent = "● SYNCED";
      badge.className = "glass-pill pill-synced";
    }
  };
  ws.onclose = () => {
    if (badge) {
      badge.textContent = "● RECONNECTING";
      badge.className = "glass-pill pill-offline";
    }
    setTimeout(connectWebSocket, 2500);
  };
  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === "state_updated" || msg.type === "studio_job_updated") loadDashboard();
    } catch {}
  };
}

let floatPipWin = null;

async function openFloatingCommandBar() {
  if (floatPipWin && !floatPipWin.closed) {
    floatPipWin.focus();
    return;
  }
  let win = null;
  if ("documentPictureInPicture" in window) {
    try {
      win = await window.documentPictureInPicture.requestWindow({ width: 560, height: 88 });
    } catch {
      win = null;
    }
  }
  if (!win) {
    win = window.open("", "jennifer-float-bar", "popup,width=560,height=96");
  }
  if (!win) {
    setText("holoMicHint", "Popup blocked—allow popups or use Chrome/Edge for Float Bar.");
    return;
  }
  floatPipWin = win;
  const doc = win.document;
  doc.head.innerHTML = `
    <title>JENNIFER — Mini Bar</title>
    <style>
      *{box-sizing:border-box;margin:0;padding:0}
      body{background:radial-gradient(circle at 15% 20%,#0e2242,#050912);color:#eef6ff;font-family:system-ui,-apple-system,sans-serif;padding:10px 12px;overflow:hidden}
      .row{display:flex;align-items:center;gap:8px}
      .dot{width:10px;height:10px;border-radius:50%;background:#38bdf8;box-shadow:0 0 10px #38bdf8;flex-shrink:0}
      .dot.busy{background:#f59e0b;box-shadow:0 0 10px #f59e0b}
      input{flex:1;height:36px;border-radius:10px;border:1px solid rgba(110,231,255,.32);background:rgba(255,255,255,.08);color:#fff;padding:0 12px;font-size:13.5px;outline:none}
      input:focus{border-color:#38bdf8;background:rgba(255,255,255,.12)}
      button{height:36px;border-radius:10px;border:1px solid rgba(255,255,255,.18);background:rgba(255,255,255,.1);color:#fff;padding:0 11px;font-size:13px;cursor:pointer}
      button:hover{background:rgba(56,189,248,.22)}
      .send{background:linear-gradient(135deg,#0284c7,#6366f1);border:none;font-weight:600;padding:0 14px}
      .mic.on{background:rgba(239,68,68,.35);border-color:#ef4444}
      .reply{margin-top:6px;font-size:11.5px;color:#93c5fd;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    </style>
  `;
  doc.body.innerHTML = `
    <form class="row" id="fForm">
      <span class="dot" id="fDot"></span>
      <input id="fInput" type="text" placeholder="Ask Jennifer from anywhere..." autocomplete="off" />
      <button type="button" id="fMic" class="mic" title="Voice dictate into bar">🎙️</button>
      <button type="submit" class="send">Send</button>
    </form>
    <div class="reply" id="fReply">Ready — stays on top over other tabs & apps.</div>
  `;

  const fInput = doc.getElementById("fInput");
  const fDot = doc.getElementById("fDot");
  const fReply = doc.getElementById("fReply");
  const fMic = doc.getElementById("fMic");
  fInput?.focus();

  doc.getElementById("fForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = (fInput?.value || "").trim();
    if (!val) return;
    fInput.value = "";
    fDot?.classList.add("busy");
    if (fReply) fReply.textContent = "Jennifer is thinking...";
    const res = await sendCommand(val, "text");
    fDot?.classList.remove("busy");
    if (fReply) fReply.textContent = res?.reply || "Done.";
  });

  let fRec = null;
  fMic?.addEventListener("click", () => {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      if (fReply) fReply.textContent = "Use main tab Mic or type directly here.";
      return;
    }
    if (fRec) {
      try { fRec.stop(); } catch {}
      fRec = null;
      fMic.classList.remove("on");
      return;
    }
    const rec = new SpeechRec();
    rec.lang = "en-US";
    rec.interimResults = true;
    rec.continuous = false;
    fRec = rec;
    fMic.classList.add("on");
    if (fReply) fReply.textContent = "🎙️ Listening — speak now...";
    rec.onresult = (evt) => {
      let txt = "";
      for (let i = 0; i < evt.results.length; i++) txt += (evt.results[i]?.[0]?.transcript || "") + " ";
      if (fInput) fInput.value = txt.trim();
    };
    rec.onend = () => {
      fRec = null;
      fMic.classList.remove("on");
      fInput?.focus();
      if (fReply) fReply.textContent = "✏️ Edit if needed, then press Enter.";
    };
    rec.onerror = () => {
      fRec = null;
      fMic.classList.remove("on");
    };
    rec.start();
  });
}

function wireEvents() {
  document.getElementById("holoCommandForm")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const inp = document.getElementById("holoCommandInput");
    const val = inp.value.trim();
    if (!val) return;
    inp.value = "";
    sendCommand(val, "text");
  });

  document.getElementById("attachFileBtn")?.addEventListener("click", () => {
    document.getElementById("holoFileInput")?.click();
  });
  document.getElementById("attachFolderBtn")?.addEventListener("click", () => {
    document.getElementById("holoFolderInput")?.click();
  });
  document.getElementById("holoFileInput")?.addEventListener("change", (e) => {
    uploadSelectedFiles(e.target.files);
    e.target.value = "";
  });
  document.getElementById("holoFolderInput")?.addEventListener("change", (e) => {
    uploadSelectedFiles(e.target.files);
    e.target.value = "";
  });

  document.getElementById("holoMicBtn")?.addEventListener("click", toggleOneShotMic);
  document.getElementById("holoWakeBtn")?.addEventListener("click", toggleHeyJenWake);
  document.getElementById("holoPowerBtn")?.addEventListener("click", () => {
    state.voiceEnabled = !state.voiceEnabled;
    document.getElementById("holoPowerBtn")?.classList.toggle("active", state.voiceEnabled);
    if (!state.voiceEnabled && state.activeAudio) {
      state.activeAudio.pause();
      setSpeakingUI(false);
    }
  });

  document.getElementById("openFloatBarBtn")?.addEventListener("click", openFloatingCommandBar);
  document.getElementById("clearChatBtn")?.addEventListener("click", async () => {
    await api("/api/chat/history", { method: "DELETE" });
    setText("holoMicHint", "Chat history cleared.");
    await loadDashboard();
  });

  // Settings Modal
  const modal = document.getElementById("settingsModal");
  const loadRagStatus = async () => {
    try {
      const st = await api("/api/rag/status");
      const pill = document.getElementById("ragStatusPill");
      if (pill) {
        pill.textContent = st.watcher_running ? `✓ Watching (${st.total_indexed_files} files)` : `Indexed (${st.total_indexed_files} files)`;
        pill.className = `glass-pill ${st.watcher_running ? "pill-synced" : "pill-cyan"}`;
      }
      setText(
        "ragMetaText",
        `Qdrant (${st.mode}) · ${st.total_chunks || 0} chunks · Synced: ${st.last_sync_at ? new Date(st.last_sync_at).toLocaleTimeString() : "Pending"}`,
      );
    } catch {}
  };
  document.getElementById("openSettingsBtn")?.addEventListener("click", () => {
    modal?.classList.remove("hidden");
    loadRagStatus();
  });
  document.getElementById("ragReindexBtn")?.addEventListener("click", async () => {
    setText("ragMetaText", "Reindexing local storage files...");
    const res = await api("/api/rag/reindex", { method: "POST", body: JSON.stringify({ force: false }) });
    setText("ragMetaText", `Synced: +${res.indexed_files} indexed, ${res.unchanged_files} unchanged, ${res.deleted_files} removed.`);
    loadRagStatus();
  });
  document.body.addEventListener("click", async (e) => {
    const cit = e.target.closest("[data-open-local-doc]");
    if (cit) {
      try {
        const p = cit.dataset.openLocalDoc;
        const doc = await api(`/api/storage/read?path=${encodeURIComponent(p)}`);
        setText("holoMicHint", `📄 ${doc.name || p}: ${(doc.text_preview || "").slice(0, 120)}...`);
      } catch {}
    }
  });
  document.getElementById("closeSettingsBtn")?.addEventListener("click", () => modal?.classList.add("hidden"));
  modal?.addEventListener("click", (e) => {
    if (e.target === modal) modal.classList.add("hidden");
  });

  document.getElementById("voicePresetSelect")?.addEventListener("change", (e) => {
    state.selectedVoice = e.target.value;
    localStorage.setItem("jennifer_voice", state.selectedVoice);
  });

  document.getElementById("holoAutonomyBtn")?.addEventListener("click", async () => {
    const next = !(state.dashboard?.trusted_auto_mode);
    await api("/api/autonomy", { method: "PUT", body: JSON.stringify({ trusted_auto_mode: next }) });
    loadDashboard();
  });

  document.getElementById("brainConfigForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const llm_provider = document.getElementById("brainProviderSelect").value;
    const ollama_model = document.getElementById("ollamaModelInput").value.trim() || "qwen3:4b";
    const gemini_api_key = document.getElementById("geminiKeyInput").value.trim();
    const groq_api_key = document.getElementById("groqKeyInput")?.value.trim() || "";
    const res = await api("/api/brain/config", {
      method: "POST",
      body: JSON.stringify({ llm_provider, ollama_model, gemini_api_key, groq_api_key }),
    });
    if (document.getElementById("groqKeyInput")) document.getElementById("groqKeyInput").value = "";
    setText("brainFeedback", `Active Brain: ${res.active_llm_provider} · STT: ${res.groq_configured ? "Groq Whisper" : "Local Whisper"}`);
    loadDashboard();
  });

  document.getElementById("launchChromeBtn")?.addEventListener("click", async () => {
    await api("/api/browser/launch", { method: "POST" });
    loadDashboard();
  });
  document.getElementById("openYtStudioBtn")?.addEventListener("click", async () => {
    await api("/api/browser/launch", { method: "POST", body: JSON.stringify({ start_url: "https://studio.youtube.com" }) });
  });

  document.getElementById("googleOAuthSetupForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const client_id = document.getElementById("gClientIdInput").value.trim();
    const client_secret = document.getElementById("gClientSecretInput").value.trim();
    await api("/api/google/credentials", { method: "POST", body: JSON.stringify({ client_id, client_secret }) });
    const auth = await api("/api/google/oauth/start");
    if (auth.auth_url) window.open(auth.auth_url, "_blank");
  });

  document.getElementById("waConnectBtn")?.addEventListener("click", async () => {
    await api("/api/whatsapp/connect?fresh=true", { method: "POST" });
    loadDashboard();
  });
  document.getElementById("waLogoutBtn")?.addEventListener("click", async () => {
    await api("/api/whatsapp/logout", { method: "POST" });
    loadDashboard();
  });
  document.getElementById("waPairCodeForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const phone = document.getElementById("waPairPhoneInput").value.trim();
    if (!phone) return;
    const res = await api("/api/whatsapp/pair-code", { method: "POST", body: JSON.stringify({ phone }) });
    setText("commSendFeedback", res.pairing_code ? `Pair Code: ${res.pairing_code}` : "Check WhatsApp.");
    loadDashboard();
  });

  document.body.addEventListener("click", async (e) => {
    const remAtt = e.target.closest("[data-remove-att]");
    if (remAtt) {
      state.pendingAttachments.splice(Number(remAtt.dataset.removeAtt), 1);
      renderAttachmentsBar();
      return;
    }
    const approve = e.target.closest("[data-approve-action]");
    if (approve) {
      await api(`/api/pending-actions/${approve.dataset.approveAction}/approve`, { method: "POST" });
      loadDashboard();
      return;
    }
    const reject = e.target.closest("[data-reject-action]");
    if (reject) {
      await api(`/api/pending-actions/${reject.dataset.rejectAction}/reject`, { method: "POST" });
      loadDashboard();
      return;
    }
    const dismissAlert = e.target.closest("[data-dismiss-alert]");
    if (dismissAlert) {
      const id = Number(dismissAlert.dataset.dismissAlert);
      state.liveAlerts = state.liveAlerts.filter((a) => a.id !== id);
      renderAlerts();
    }
  });
}

function initCelestialBackdrop() {
  const canvas = document.getElementById("celestialCanvas");
  if (canvas && canvas.getContext) {
    const ctx = canvas.getContext("2d");
    const resize = () => {
      canvas.width = window.innerWidth;
      canvas.height = window.innerHeight;
    };
    resize();
    window.addEventListener("resize", resize);
    const stars = Array.from({ length: 64 }, () => ({
      x: Math.random(),
      y: Math.random(),
      r: 0.7 + Math.random() * 1.8,
      vx: (Math.random() - 0.5) * 0.00018,
      vy: -0.00012 - Math.random() * 0.00025,
      phase: Math.random() * Math.PI * 2,
      hue: Math.random() > 0.45 ? "125,211,252" : "196,181,253",
    }));
    const frame = (t) => {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      for (const s of stars) {
        s.x = (s.x + s.vx + 1) % 1;
        s.y = (s.y + s.vy + 1) % 1;
        const alpha = 0.28 + 0.52 * (0.5 + 0.5 * Math.sin(t * 0.002 + s.phase));
        ctx.beginPath();
        ctx.arc(s.x * canvas.width, s.y * canvas.height, s.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(${s.hue},${alpha.toFixed(2)})`;
        ctx.fill();
      }
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }
}

initCelestialBackdrop();
wireEvents();
loadDashboard();
connectWebSocket();
if (state.wakeEnabled) {
  const wakeBtn = document.getElementById("holoWakeBtn");
  wakeBtn?.classList.add("wake-on");
  if (wakeBtn) wakeBtn.title = "Wake Word 'Hey Jen': ON";
  setText("holoVoiceLabel", 'Listening for "Hey Jen"');
  startWakeVadLoop();
}
