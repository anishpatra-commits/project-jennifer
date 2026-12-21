import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import makeWASocket, {
  Browsers,
  DisconnectReason,
  fetchLatestBaileysVersion,
  fetchLatestWaWebVersion,
  useMultiFileAuthState,
} from "@whiskeysockets/baileys";
import pino from "pino";
import QRCode from "qrcode";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const AUTH_DIR = path.resolve(__dirname, "../data/whatsapp_auth");
const CHATS_FILE = path.resolve(__dirname, "../data/whatsapp_chats.json");
const RECENT_MESSAGES_FILE = path.resolve(__dirname, "../data/whatsapp_recent_messages.json");
const BACKEND_WEBHOOK = process.env.JENNIFER_WEBHOOK_URL || "http://127.0.0.1:8000/api/messages/webhook";
const PORT = Number(process.env.WA_BRIDGE_PORT || 3001);

let sock = null;
let connectionState = "disconnected"; // disconnected | connecting | qr_ready | connected
let latestQrDataUrl = "";
let latestPairingCode = "";
let lastError = "";
let connectedUser = null;
let reconnectTimer = null;
let saveChatsTimer = null;
let saveMsgsTimer = null;
let waitingQrResolvers = [];
const knownChats = new Map(); // jid -> { jid, name, phone, lid, unreadCount }
const recentMessages = []; // newest first, capped at 250
const seenMsgIds = new Set();

function loadKnownChatsFromDisk() {
  try {
    if (fs.existsSync(CHATS_FILE)) {
      const rows = JSON.parse(fs.readFileSync(CHATS_FILE, "utf-8"));
      for (const c of rows || []) {
        if (c?.jid) knownChats.set(c.jid, c);
      }
    }
  } catch {}
  try {
    if (fs.existsSync(RECENT_MESSAGES_FILE)) {
      const msgs = JSON.parse(fs.readFileSync(RECENT_MESSAGES_FILE, "utf-8"));
      for (const m of msgs || []) {
        if (m?.external_id) seenMsgIds.add(m.external_id);
        recentMessages.push(m);
      }
    }
  } catch {}
}

function scheduleSaveMessages() {
  if (saveMsgsTimer) return;
  saveMsgsTimer = setTimeout(() => {
    saveMsgsTimer = null;
    try {
      fs.mkdirSync(path.dirname(RECENT_MESSAGES_FILE), { recursive: true });
      fs.writeFileSync(RECENT_MESSAGES_FILE, JSON.stringify(recentMessages.slice(0, 250), null, 2));
    } catch {}
  }, 500);
}

function extractMessageText(msgObj) {
  if (!msgObj) return "";
  const inner =
    msgObj.ephemeralMessage?.message ||
    msgObj.viewOnceMessage?.message ||
    msgObj.viewOnceMessageV2?.message ||
    msgObj;
  return (
    inner.conversation ||
    inner.extendedTextMessage?.text ||
    inner.imageMessage?.caption ||
    inner.videoMessage?.caption ||
    inner.documentMessage?.caption ||
    ""
  ).trim();
}

function recordIncomingOrHistoryMessage(m, forwardWebhook = false) {
  const jid = m?.key?.remoteJidAlt || m?.key?.remoteJid || "";
  if (!jid || jid === "status@broadcast") return;
  if (m?.pushName) upsertKnownChat({ id: jid, name: m.pushName });
  const body = extractMessageText(m?.message);
  if (!body) return;

  const externalId = m?.key?.id || `${jid}:${m?.messageTimestamp || Date.now()}`;
  const fromMe = Boolean(m?.key?.fromMe);
  const senderName = fromMe
    ? "me"
    : m?.pushName || knownChats.get(jid)?.name || jid.split("@")[0];
  const chatName = knownChats.get(jid)?.name || m?.pushName || jid.split("@")[0];
  const ts = m?.messageTimestamp
    ? new Date(Number(m.messageTimestamp) * 1000).toISOString()
    : new Date().toISOString();

  if (!seenMsgIds.has(externalId)) {
    seenMsgIds.add(externalId);
    recentMessages.unshift({
      channel: "whatsapp",
      direction: fromMe ? "out" : "in",
      sender: fromMe ? "me" : `${senderName} (${jid})`,
      chat_name: chatName,
      jid,
      recipient: fromMe ? `${chatName} (${jid})` : "me",
      body,
      external_id: externalId,
      created_at: ts,
      status: fromMe ? "sent" : "received",
    });
    if (recentMessages.length > 250) recentMessages.length = 250;
    scheduleSaveMessages();
  }

  if (forwardWebhook && !fromMe) {
    fetch(BACKEND_WEBHOOK, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        channel: "whatsapp",
        sender: `${senderName} (${jid})`,
        recipient: "me",
        body,
        external_id: externalId,
      }),
    }).catch(() => {});
  }
}

function scheduleSaveChats() {
  if (saveChatsTimer) return;
  saveChatsTimer = setTimeout(() => {
    saveChatsTimer = null;
    try {
      fs.mkdirSync(path.dirname(CHATS_FILE), { recursive: true });
      fs.writeFileSync(CHATS_FILE, JSON.stringify(Array.from(knownChats.values()), null, 2));
    } catch {}
  }, 500);
}

function upsertKnownChat(entry) {
  if (!entry) return;
  const rawId = entry.id || entry.jid || "";
  const phoneDigits = String(entry.phoneNumber || "").replace(/[^\d]/g, "");
  const canonicalJid = phoneDigits
    ? `${phoneDigits}@s.whatsapp.net`
    : rawId;
  if (!canonicalJid) return;

  const existing = knownChats.get(canonicalJid) || { jid: canonicalJid, unreadCount: 0 };
  const name =
    entry.name ||
    entry.notify ||
    entry.verifiedName ||
    entry.subject ||
    existing.name ||
    canonicalJid.split("@")[0];
  knownChats.set(canonicalJid, {
    jid: canonicalJid,
    lid: rawId.endsWith("@lid") ? rawId : existing.lid || "",
    phone: phoneDigits || existing.phone || (!canonicalJid.endsWith("@g.us") && !canonicalJid.endsWith("@lid") ? canonicalJid.split("@")[0] : ""),
    name,
    unreadCount: entry.unreadCount ?? existing.unreadCount ?? 0,
  });
  scheduleSaveChats();
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      if (!raw) return resolve({});
      try {
        resolve(JSON.parse(raw));
      } catch (e) {
        reject(e);
      }
    });
  });
}

function sendJson(res, status, data) {
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(data));
}

function clearWaitingQrResolvers() {
  for (const fn of waitingQrResolvers) fn();
  waitingQrResolvers = [];
}

function waitForQrOrOpen(timeoutMs = 3000) {
  if (connectionState === "connected" || latestQrDataUrl) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const t = setTimeout(resolve, timeoutMs);
    waitingQrResolvers.push(() => {
      clearTimeout(t);
      resolve();
    });
  });
}

function closeSocketOnly() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  try {
    sock?.end(undefined);
  } catch {}
  sock = null;
}

function resetUnregisteredAuthIfNeeded() {
  try {
    const credsPath = path.join(AUTH_DIR, "creds.json");
    if (fs.existsSync(credsPath)) {
      const creds = JSON.parse(fs.readFileSync(credsPath, "utf-8"));
      if (!creds?.registered) {
        fs.rmSync(AUTH_DIR, { recursive: true, force: true });
      }
    }
  } catch {
    fs.rmSync(AUTH_DIR, { recursive: true, force: true });
  }
}

async function resolveWaVersion() {
  try {
    const webVer = await fetchLatestWaWebVersion({});
    if (webVer?.version?.length === 3) {
      return webVer.version;
    }
  } catch {}
  const fallback = await fetchLatestBaileysVersion();
  return fallback.version;
}

async function startWhatsApp({ fresh = false, forPairingCode = false } = {}) {
  if (
    !fresh &&
    !forPairingCode &&
    sock &&
    (connectionState === "connecting" || connectionState === "connected" || connectionState === "qr_ready")
  ) {
    return;
  }

  if (fresh || forPairingCode) {
    closeSocketOnly();
    fs.rmSync(AUTH_DIR, { recursive: true, force: true });
    latestQrDataUrl = "";
    latestPairingCode = "";
    connectedUser = null;
  } else {
    resetUnregisteredAuthIfNeeded();
  }

  fs.mkdirSync(AUTH_DIR, { recursive: true });
  connectionState = "connecting";
  lastError = "";

  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const version = await resolveWaVersion();
  console.log("[WA] Starting Baileys v7 socket with WA Web version:", version.join("."));

  const currentSock = makeWASocket({
    version,
    auth: state,
    logger: pino({ level: "warn" }),
    browser: Browsers.windows("Chrome"),
    markOnlineOnConnect: false,
    syncFullHistory: false,
    fireInitQueries: true,
    shouldSyncHistoryMessage: () => true,
    enableAutoSessionRecreation: true,
    enableRecentMessageCache: true,
    connectTimeoutMs: 60_000,
    defaultQueryTimeoutMs: 60_000,
    keepAliveIntervalMs: 25_000,
  });
  sock = currentSock;

  currentSock.ev.on("creds.update", saveCreds);

  currentSock.ev.on("messaging-history.set", ({ chats, contacts, messages }) => {
    for (const c of chats || []) upsertKnownChat(c);
    for (const ct of contacts || []) upsertKnownChat(ct);
    for (const m of (messages || []).slice(-100)) {
      recordIncomingOrHistoryMessage(m, false);
    }
    console.log(`[WA] Synced history (${knownChats.size} chats, ${recentMessages.length} recent msgs)`);
  });

  currentSock.ev.on("chats.upsert", (chats) => {
    for (const c of chats || []) upsertKnownChat(c);
  });

  currentSock.ev.on("chats.update", (chats) => {
    for (const c of chats || []) upsertKnownChat(c);
  });

  currentSock.ev.on("contacts.upsert", (contacts) => {
    for (const c of contacts || []) upsertKnownChat(c);
  });

  currentSock.ev.on("contacts.update", (contacts) => {
    for (const c of contacts || []) upsertKnownChat(c);
  });

  currentSock.ev.on("connection.update", async (update) => {
    if (sock !== currentSock) return;

    const { connection, lastDisconnect, qr } = update;
    if (qr) {
      connectionState = "qr_ready";
      lastError = "";
      latestQrDataUrl = await QRCode.toDataURL(qr, { width: 240, margin: 1 });
      clearWaitingQrResolvers();
    }
    if (connection === "open") {
      console.log("[WA] Connected as:", currentSock?.user?.id || "linked");
      connectionState = "connected";
      latestQrDataUrl = "";
      latestPairingCode = "";
      lastError = "";
      connectedUser = currentSock?.user || null;
      if (connectedUser?.id) {
        const selfDigits = connectedUser.id.split(":")[0].split("@")[0];
        upsertKnownChat({
          id: `${selfDigits}@s.whatsapp.net`,
          name: connectedUser.name || "Me",
          phoneNumber: selfDigits,
        });
      }
      clearWaitingQrResolvers();
      currentSock
        .groupFetchAllParticipating()
        .then((groups) => {
          for (const g of Object.values(groups || {})) upsertKnownChat(g);
        })
        .catch(() => {});
    } else if (connection === "close") {
      const code = lastDisconnect?.error?.output?.statusCode;
      const errMsg = lastDisconnect?.error?.message || "";
      console.log("[WA] Connection closed:", { code, errMsg });
      sock = null;
      connectedUser = null;

      const isTerminalAuthError =
        code === DisconnectReason.loggedOut ||
        code === DisconnectReason.badSession ||
        code === DisconnectReason.connectionReplaced ||
        code === 401 ||
        code === 405;

      if (isTerminalAuthError) {
        connectionState = "disconnected";
        latestQrDataUrl = "";
        latestPairingCode = "";
        lastError = errMsg || `WhatsApp session closed (${code}). Click Connect again for a fresh link.`;
        fs.rmSync(AUTH_DIR, { recursive: true, force: true });
        return;
      }

      if (code === DisconnectReason.restartRequired || code === 515) {
        connectionState = "connecting";
        latestQrDataUrl = "";
        reconnectTimer = setTimeout(() => {
          startWhatsApp().catch((e) => {
            lastError = e?.message || String(e);
            connectionState = "disconnected";
          });
        }, 150);
        return;
      }

      let hasRegistered = false;
      try {
        const credsPath = path.join(AUTH_DIR, "creds.json");
        if (fs.existsSync(credsPath)) {
          hasRegistered = Boolean(JSON.parse(fs.readFileSync(credsPath, "utf-8"))?.registered);
        }
      } catch {}

      if (hasRegistered) {
        connectionState = "connecting";
        reconnectTimer = setTimeout(() => {
          startWhatsApp().catch((e) => {
            lastError = e?.message || String(e);
            connectionState = "disconnected";
          });
        }, 1500);
      } else {
        connectionState = "disconnected";
        latestQrDataUrl = "";
        lastError = errMsg ? `${errMsg} (code ${code ?? "?"})` : "WhatsApp connection closed. Click Connect again.";
      }
    }
  });

  currentSock.ev.on("messages.upsert", async ({ messages, type }) => {
    if (type !== "notify" && type !== "append") return;
    for (const m of messages || []) {
      recordIncomingOrHistoryMessage(m, type === "notify");
    }
  });
}

function normalizePhoneDigits(raw, defaultCountryCode = "91") {
  let digits = String(raw || "").replace(/[^\d]/g, "");
  if (digits.startsWith("00")) digits = digits.slice(2);
  if (digits.length === 10 && defaultCountryCode) {
    digits = `${defaultCountryCode}${digits}`;
  } else if (digits.length === 11 && digits.startsWith("0") && defaultCountryCode) {
    digits = `${defaultCountryCode}${digits.slice(1)}`;
  }
  return digits;
}

function cleanLabel(s) {
  return String(s || "")
    .toLowerCase()
    .replace(/\([^)]*\)/g, " ")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

async function resolveJid(recipient, defaultCountryCode = "91") {
  const raw = String(recipient || "").trim();
  if (!raw) return null;
  if (raw.includes("@s.whatsapp.net") || raw.includes("@g.us") || raw.includes("@lid")) {
    return raw;
  }

  // Phone numbers take precedence and can be verified directly via onWhatsApp
  if (/^[+\d][\d\s\-()]{6,}$/.test(raw)) {
    const digits = normalizePhoneDigits(raw, defaultCountryCode);
    if (digits.length >= 8) {
      try {
        const res = await sock?.onWhatsApp?.(digits);
        if (Array.isArray(res) && res[0]?.exists && res[0]?.jid) {
          return res[0].jid;
        }
      } catch {}
      return `${digits}@s.whatsapp.net`;
    }
  }

  const lower = raw.toLowerCase();
  if (["me", "myself", "self"].includes(lower) && connectedUser?.id) {
    const selfDigits = connectedUser.id.split(":")[0].split("@")[0];
    return `${selfDigits}@s.whatsapp.net`;
  }

  // Match known synced chats, contacts, or groups
  let bestMatch = null;
  const cleanedTarget = cleanLabel(raw);
  for (const chat of knownChats.values()) {
    const cname = (chat.name || "").toLowerCase();
    if (!cname) continue;
    if (cname === lower) {
      bestMatch = chat;
      break;
    }
    if (cname.includes(lower) || lower.includes(cname)) {
      bestMatch = bestMatch || chat;
    } else if (cleanedTarget && cleanLabel(cname).includes(cleanedTarget)) {
      bestMatch = bestMatch || chat;
    }
  }
  if (bestMatch) {
    return bestMatch.phone ? `${bestMatch.phone}@s.whatsapp.net` : bestMatch.jid;
  }

  const fallbackDigits = normalizePhoneDigits(raw, defaultCountryCode);
  if (fallbackDigits.length >= 10) {
    return `${fallbackDigits}@s.whatsapp.net`;
  }
  return null;
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || "/", `http://127.0.0.1:${PORT}`);
  try {
    if (req.method === "GET" && url.pathname === "/status") {
      return sendJson(res, 200, {
        state: connectionState,
        connected: connectionState === "connected",
        qr_data_url: latestQrDataUrl,
        pairing_code: latestPairingCode,
        last_error: lastError,
        user: connectedUser,
        chats_count: knownChats.size,
      });
    }

    if (req.method === "POST" && url.pathname === "/connect") {
      const body = await readJsonBody(req);
      const forceFresh = Boolean(body?.fresh) || connectionState === "disconnected";
      await startWhatsApp({ fresh: forceFresh && connectionState !== "connected" });
      await waitForQrOrOpen(3500);
      return sendJson(res, 200, {
        state: connectionState,
        connected: connectionState === "connected",
        qr_data_url: latestQrDataUrl,
        pairing_code: latestPairingCode,
        last_error: lastError,
      });
    }

    if (req.method === "POST" && url.pathname === "/pair-code") {
      const body = await readJsonBody(req);
      const digits = normalizePhoneDigits(body?.phone, body?.defaultCountryCode || "91");
      if (digits.length < 10) {
        return sendJson(res, 400, {
          error: "Enter your full WhatsApp phone number with country code (e.g. 919876543210).",
        });
      }
      await startWhatsApp({ fresh: true, forPairingCode: true });
      await waitForQrOrOpen(4500);
      if (!sock) {
        return sendJson(res, 503, { error: lastError || "WhatsApp socket failed to initialize." });
      }
      if (sock.authState?.creds?.registered) {
        return sendJson(res, 200, { connected: true, state: "connected", pairing_code: "" });
      }
      const rawCode = await sock.requestPairingCode(digits);
      const formatted = rawCode?.length === 8 ? `${rawCode.slice(0, 4)}-${rawCode.slice(4)}` : rawCode;
      latestPairingCode = formatted;
      latestQrDataUrl = "";
      console.log("[WA] Generated pairing code for", digits);
      return sendJson(res, 200, {
        pairing_code: formatted,
        phone: digits,
        state: connectionState,
      });
    }

    if (req.method === "POST" && url.pathname === "/logout") {
      try {
        await sock?.logout();
      } catch {}
      closeSocketOnly();
      connectionState = "disconnected";
      latestQrDataUrl = "";
      latestPairingCode = "";
      lastError = "";
      connectedUser = null;
      fs.rmSync(AUTH_DIR, { recursive: true, force: true });
      return sendJson(res, 200, { state: "disconnected", connected: false });
    }

    if (req.method === "GET" && url.pathname === "/chats") {
      return sendJson(res, 200, { chats: Array.from(knownChats.values()).slice(0, 100) });
    }

    if (req.method === "GET" && url.pathname === "/messages") {
      const q = (url.searchParams.get("query") || "").trim().toLowerCase();
      const limit = Math.min(Math.max(Number(url.searchParams.get("limit") || 25), 1), 100);
      let list = recentMessages;
      if (q) {
        list = list.filter(
          (m) =>
            (m.sender || "").toLowerCase().includes(q) ||
            (m.chat_name || "").toLowerCase().includes(q) ||
            (m.jid || "").toLowerCase().includes(q) ||
            (m.body || "").toLowerCase().includes(q)
        );
      }
      return sendJson(res, 200, { messages: list.slice(0, limit) });
    }

    if (req.method === "POST" && url.pathname === "/send") {
      const body = await readJsonBody(req);
      if (connectionState !== "connected" || !sock) {
        return sendJson(res, 503, {
          sent: false,
          error: "WhatsApp is not connected yet. Link your phone in SKILLS -> Communication Hub.",
        });
      }
      const jid = await resolveJid(body.recipient, body.defaultCountryCode || "91");
      if (!jid) {
        return sendJson(res, 400, {
          sent: false,
          error: `Could not find WhatsApp contact '${body.recipient}' (${knownChats.size} chats synced). Enter phone number with country code (e.g. +919876543210) or add them to Contacts.`,
        });
      }
      try {
        const result = await sock.sendMessage(jid, { text: String(body.message || "") });
        console.log("[WA] Sent message to", jid, "id:", result?.key?.id || "");
        return sendJson(res, 200, {
          sent: true,
          jid,
          message_id: result?.key?.id || "",
        });
      } catch (sendErr) {
        const msg = sendErr?.message || String(sendErr);
        console.error("[WA] Send failed to", jid, ":", msg);
        if (/timed out|closed/i.test(msg)) {
          lastError = msg;
          closeSocketOnly();
          connectionState = "connecting";
          reconnectTimer = setTimeout(() => startWhatsApp().catch(() => {}), 300);
        }
        return sendJson(res, 502, {
          sent: false,
          error: `WhatsApp send failed: ${msg}`,
        });
      }
    }

    sendJson(res, 404, { error: "Not found" });
  } catch (err) {
    lastError = err?.message || String(err);
    sendJson(res, 500, { error: lastError });
  }
});

loadKnownChatsFromDisk();

// Auto-resume if existing creds are registered
try {
  const credsPath = path.join(AUTH_DIR, "creds.json");
  if (fs.existsSync(credsPath)) {
    const creds = JSON.parse(fs.readFileSync(credsPath, "utf-8"));
    if (creds?.registered) {
      startWhatsApp().catch(() => {});
    } else {
      fs.rmSync(AUTH_DIR, { recursive: true, force: true });
    }
  }
} catch {}

server.listen(PORT, "127.0.0.1", () => {
  console.log(`Jennifer WhatsApp Bridge listening on http://127.0.0.1:${PORT}`);
});
