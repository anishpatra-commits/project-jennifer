"""Shared deterministic intent classifier separating direct commands from RAG knowledge queries."""

from __future__ import annotations

import re
from typing import Literal

_CASUAL_EXACT = {
    "hi",
    "hello",
    "hey",
    "how are you",
    "who are you",
    "good morning",
    "good afternoon",
    "good evening",
    "good night",
    "bye",
    "goodbye",
    "thanks",
    "thank you",
    "thx",
    "ok",
    "okay",
    "cool",
    "nice",
    "yes",
    "no",
    "sorry",
}

_POLITE_PREFIX_RE = re.compile(
    r"^(?:hey\s+jennifer|hey\s+jen|jennifer|jen|please|pls|kindly|"
    r"can\s+you|could\s+you|would\s+you|will\s+you|may\s+you|"
    r"go\s+ahead\s+and|help\s+me(?:\s+to)?|i\s+want\s+you\s+to|i\s+need\s+you\s+to|"
    r"just|now)\b[\s,:-]*",
    re.IGNORECASE,
)

_QUESTION_LEAD_RE = re.compile(
    r"^(?:"
    r"what(?:'s|\s+is|\s+are|\s+was|\s+were|\s+does|\s+do|\s+did|\s+happened|\s+caused|\s+makes)\b|"
    r"who(?:'s|\s+is|\s+are|\s+was|\s+were|\s+won|\s+invented|\s+wrote|\s+created)\b|"
    r"why\s+(?:is|are|was|were|does|do|did|would|should|can|cant|can't)\b|"
    r"when\s+(?:is|are|was|were|did|does|will)\b|"
    r"where\s+(?:is|are|was|were|did|does|can\s+i\s+find)\b|"
    r"how\s+(?:does|do|did|is|are|was|were|many|much|long|far|old|tall|fast|to)\b|"
    r"(?:explain|describe|define|summarize|clarify)\b|"
    r"tell\s+me\s+(?:about|the\s+history|the\s+difference|more\s+about)\b|"
    r"give\s+me\s+(?:a\s+summary|an\s+overview|information|details|facts|news)\b|"
    r"(?:latest|current|today(?:'s)?|recent)\s+(?:news|updates?|price|prices|weather|score)\b"
    r")",
    re.IGNORECASE,
)

_PERSONAL_TOOL_QUESTION_RE = re.compile(
    r"\b(?:"
    r"(?:my|our)\s+(?:calendar|schedule|checklist|tasks?|todo|agenda|drive|emails?|inbox|gmail|whatsapp|messages?|youtube\s+channel|reminders?|exams?|projects?|files?|desktop|documents|downloads)|"
    r"(?:in|on|from|to|via|over|check)\s+(?:whatsapp|gmail|inbox|telegram|slack|sms|google\s+drive|google\s+calendar|chrome\s+tabs?|youtube\s+studio)|"
    r"(?:messaged|texted|emailed|replied)\b.*\b(?:whatsapp|gmail|email|sms|inbox)|"
    r"did\s+you\s+(?:remember|save|note)|do\s+you\s+remember|"
    r"tabs\s+(?:are\s+)?open|open\s+tabs"
    r")\b",
    re.IGNORECASE,
)

_CLAUSE_ACTION_START_RE = re.compile(
    r"^(?:"
    # Browser, navigation & tab control
    r"(?:open|close|launch|switch(?:\s+to)?|go\s+to|navigate(?:\s+to)?|visit|browse|reload|refresh|go\s+back|go\s+forward|bookmark|maximize|minimize|zoom(?:\s+in|\s+out)?)\b|"
    # Media, player & YouTube engagement
    r"(?:play|pause|stop|resume|unpause|continue|mute|unmute|skip(?:\s+ad)?|next|previous|prev|rewind|fast\s+forward|seek|loop|replay|"
    r"fullscreen|full[\s-]*screen|exit\s+full[\s-]*screen|theater|theatre|dislike|unlike|subscribe|unsubscribe|follow|unfollow|volume)\b|"
    r"like\s+(?:it|this|that|the\s+video|video|song|track|short|post|channel)\b|"
    r"^like$|"
    # UI & DOM interaction
    r"(?:click|tap|double\s+click|right\s+click|press|hit|scroll|swipe|type|enter|fill|select|choose|uncheck|submit|upload|download|copy|paste|cut|print|take\s+(?:a\s+)?screenshot|screenshot|capture)\b|"
    # Files, storage & media editing
    r"(?:list|create|make|delete|remove|erase|wipe|clear|trash|rename|move|organize|sort|archive|extract|zip|unzip|save|write|edit|patch|trim)\b|"
    r"read\s+(?:the\s+|my\s+|this\s+|that\s+)?(?:file|document|doc|pdf|docx|txt|csv|json|md|email|emails|mail|inbox|gmail|whatsapp|messages?|page|tab|screen)\b|"
    # Messaging, email & calls
    r"(?:send|email|mail|whatsapp|sms|text|message|dm|draft|reply|forward|call|answer|hang\s+up)\b|"
    # Planner, memory, skills, diagrams, modes & automation
    r"(?:add|complete|finish|mark|set|remind|schedule|plan|build|generate|draw|visualize|render|sync|remember|note\s+that|forget|recall|"
    r"turn\s+(?:on|off)|enable|disable|activate|deactivate|toggle|verify|load|automate|post|publish|run)\b|"
    # Explicit tool searches & checks
    r"(?:google|search\s+(?:google|youtube|yt|chrome|browser|web|memory|memories|skills?|my\s+files?|desktop|documents|downloads)|"
    r"look\s+up\s+(?:on\s+)?(?:youtube|google|chrome))\b|"
    r"(?:check|show(?:\s+me)?)\s+(?:my\s+|the\s+)?(?:email|emails|mail|inbox|gmail|whatsapp|messages?|calendar|schedule|drive|tabs?|tasks?|checklist|reminders?|exams?|projects?|youtube|submission|files?|desktop|downloads|diagram)\b"
    r")",
    re.IGNORECASE,
)

_EMBEDDED_ACTION_RE = re.compile(
    r"(?:"
    r"(?:make|put|set|switch|turn|enter|toggle)\s+(?:it|this|the\s+video|video|player|screen|youtube|tab|window)?\s*(?:to\s+|into\s+|in\s+)?full[\s-]*screen|"
    r"\bfull[\s-]*screen\s+(?:it|this|the\s+video|video|mode)\b|"
    r"\b(?:like\s+(?:it|this|that|the\s+video|video)|like\s+and\s+subscribe|subscribe\s+(?:to\s+(?:it|this|the\s+channel|channel)|it)|hit\s+(?:like|subscribe|fullscreen))\b|"
    r"\b(?:send|draft|forward|reply\s+to)\s+(?:an?\s+|the\s+)?(?:email|mail|gmail|whatsapp|message|msg|sms|text|dm|file)\b|"
    r"\b(?:read|check|open|sync)\s+(?:my\s+|the\s+)?(?:email|emails|mail|inbox|gmail|whatsapp|messages|calendar|schedule|drive|youtube\s+channel|open\s+tabs)\b|"
    r"\b(?:clear|delete|wipe|erase)\s+(?:all\s+|our\s+|my\s+)?chat(?:\s+history|\s+messages)?\b|"
    r"\b(?:add|create|complete|finish)\s+(?:a\s+|an\s+|the\s+)?(?:task|todo|reminder|exam|project|folder|playlist|diagram|flowchart|timeline)\b|"
    r"\b(?:remember\s+that|note\s+that|save\s+memory|search\s+memory|what\s+do\s+you\s+remember)\b|"
    r"\b(?:turn\s+(?:on|off)|enable|disable|activate|deactivate)\s+(?:trusted|auto[\s-]*mode|confirm[\s-]*before[\s-]*act)\b|"
    r"\b(?:submit|verify)\s+(?:the\s+|my\s+|a\s+)?(?:file|submission|assignment|deliverable|lab)\b|"
    r"\b(?:automate|flow\s+tool|floe\s+tool|9:16|youtube\s+shorts|remove\s+(?:the\s+)?watermark|run\s+browser\s+agent)\b|"
    r"\b(?:copy|paste|cut|delete|remove|rename|move|organize)\s+(?:the\s+|this\s+|that\s+|my\s+)?(?:file|folder|document|pdf|desktop|downloads|text|link|url)\b|"
    r"\b(?:scroll\s+(?:up|down|to\s+(?:top|bottom))|skip\s+(?:the\s+)?ad|next\s+(?:video|song|track)|previous\s+(?:video|song|track)|volume\s+(?:up|down)|mute\s+(?:it|the\s+video|tab|youtube)|unmute\s+(?:it|the\s+video|tab|youtube))\b|"
    r"\bsearch\s+google\b"
    r")",
    re.IGNORECASE,
)


def _strip_polite_prefixes(text: str) -> str:
    cur = text.strip(" \t\r\n.!?")
    for _ in range(4):
        nxt = _POLITE_PREFIX_RE.sub("", cur).strip(" \t\r\n,:-")
        if nxt == cur:
            break
        cur = nxt
    return cur


def classify_intent(message: str) -> Literal["action", "casual", "rag"]:
    """Classify a user prompt into 'action', 'casual', or 'rag'."""
    raw = re.sub(r"\s+", " ", (message or "")).strip()
    if not raw:
        return "casual"

    low = raw.lower().strip(" .!?")
    if low in _CASUAL_EXACT:
        return "casual"

    stripped = _strip_polite_prefixes(raw)
    stripped_low = stripped.lower()

    # Informational/knowledge questions stay on RAG unless asking for Jennifer's personal connector tools.
    if _QUESTION_LEAD_RE.match(stripped_low) and not _PERSONAL_TOOL_QUESTION_RE.search(stripped_low):
        return "rag"

    if _EMBEDDED_ACTION_RE.search(stripped_low) or _PERSONAL_TOOL_QUESTION_RE.search(stripped_low):
        return "action"

    # Split compound commands ("open youtube, play bang bang and make it full screen")
    clauses = [c.strip() for c in re.split(r"[,;]+|\s+(?:and\s+then|and|then)\s+", stripped_low) if c.strip()]
    for clause in [stripped_low, *clauses]:
        clean_clause = _strip_polite_prefixes(clause)
        if _CLAUSE_ACTION_START_RE.match(clean_clause):
            return "action"

    if re.match(
        r"^i(?:'m|'ve|'ll|'d|\s+(?:am|was|were|have|had|did|do|prefer|like|love|hate|study|work|feel|live|think|need|want|miss|went|talked|got))\b",
        low,
    ):
        return "casual"

    if len(low.split()) <= 2:
        return "casual"

    return "rag"


def should_run_rag(message: str) -> bool:
    """Return True only when Auto-RAG should execute for this message."""
    return classify_intent(message) == "rag"
