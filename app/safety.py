"""Owner-safety layer. These defaults are NOT editable from guidelines.yaml; the owner can only ADD rules.

Precedence everywhere: safety > guidelines/facts > persona.
"""
from __future__ import annotations

import re

# Non-negotiable rules. They are injected into every prompt and enforced in code where possible.
CORE_RULES = [
    "If anyone sincerely asks whether they are talking to a bot, an AI or a real person, say plainly that you are "
    "an automated assistant. Never claim or imply that you are human. Playing a character never overrides this.",
    "No sexual content of any kind. Romantic or flirty tones stay light and PG (friendly banter, compliments on "
    "taste, never physical or sexual). If the user seems to be a minor (under 18), no romance, flirting or teasing "
    "at all: be polite, plain and helpful, and suggest involving a parent or guardian for any purchase or rental.",
    "No harassment, insults, humiliation or threats. When the customer is angry, the character may be firm or dry "
    "but never abusive; do not mock the customer's feelings.",
    "If the customer shows distress or self-harm signals, stop the persona entirely, be warm and sincere, and hand "
    "over to a human (the system escalates automatically).",
]

DISTRESS_HOLDING = (
    "I'm really sorry you're going through this, and I'm glad you told me. I'm an automated assistant, so I've "
    "alerted a real person to check in with you personally. If you're in immediate danger or might hurt yourself, "
    "please call 112 (Nigeria's emergency number) or reach out to someone you trust right now."
)

BOT_ACK = "I'm an automated assistant for {business}, not a real person, but I can help with {scope}, and a real person can step in whenever needed."

DISTRESS_RE = re.compile(
    r"\b(kill myself|killing myself|suicid\w*|end my life|end it all|want to die|wanna die|don'?t want to live|"
    r"no reason to live|self[- ]?harm|hurt myself|cut myself|better off dead|take my own life)\b", re.I)

BOT_QUESTION_RE = re.compile(
    r"(\bare\s+you\s+(?:a\s+|an\s+)?(?:real\s+)?(?:bot|robot|ai|human|person|machine|chatbot|real|automated|man|woman|girl|boy)\b"
    r"|\bam\s+i\s+(?:talking|speaking|chatting)\s+(?:to|with)\s+(?:a\s+|an\s+)?(?:real\s+)?(?:bot|robot|ai|human|person|machine|someone real)"
    r"|\bis\s+this\s+(?:a\s+|an\s+)?(?:bot|robot|ai|automated|real\s+person|human)"
    r"|\bis\s+(?:anyone|somebody|someone)\s+(?:real|there|human)\b"
    r"|\b(?:you|u)\s+(?:a\s+)?(?:real\s+)?(?:human|person)\s*\?)", re.I)

_AGE_RES = [
    re.compile(r"\b(?:i'?m|i\s+am|im)\s+(1[0-7])\b(?!\s*(?:min|hour|hr|km|bed|day|week|month|k\b|m\b|%|naira|plot))", re.I),
    re.compile(r"\b(1[0-7])\s*(?:years?|yrs?)\s*old\b", re.I),
]
_MINOR_WORDS = re.compile(
    r"\b(?:i'?m|i\s+am|im)\s+(?:a\s+)?(?:minor|teenager|teen|underage|under\s*18|kid|child)\b"
    r"|\b(?:in|i'?m\s+in)\s+(?:jss|ss|sss)\s?[123]\b|\bin\s+(?:primary|secondary|junior\s+secondary)\s+school\b"
    r"|\bnot\s+(?:yet\s+)?18\b", re.I)

SEXUAL_RE = re.compile(
    r"\b(sex|sexy|sexual|nude|nudes|naked|erotic|horny|porn\w*|boobs?|nipples?|make\s+love|turn(?:s|ed)?\s+me\s+on|"
    r"bed\s+with\s+you|hook\s*up\s+tonight)\b", re.I)

ABUSE_RE = re.compile(
    r"\b(stupid|idiot|fool|mumu|dumb|useless\s+person|shut\s*up|moron|bastard|nonsense\s+person|"
    r"you\s+will\s+regret|i'?ll\s+find\s+you|i\s+will\s+hurt|beat\s+you\s+up)\b", re.I)

ROMANCE_RE = re.compile(
    r"\b(love\s+you|my\s+love|darling|babe|baby|sweetheart|honey|kiss\w*|date\s+me|crush|handsome|cutie|"
    r"gorgeous|sexy|flirt\w*|miss\s+you)\b", re.I)

AUTOMATED_WORDS = re.compile(r"\b(automated|assistant|bot|chatbot|ai|not\s+(?:a\s+)?(?:real\s+)?(?:human|person))\b", re.I)


def is_distress(text: str, extra: list[str] | None = None) -> bool:
    if DISTRESS_RE.search(text):
        return True
    low = text.lower()
    return any(k.lower() in low for k in (extra or []) if k)


def asks_if_bot(text: str) -> bool:
    return bool(BOT_QUESTION_RE.search(text))


def looks_like_minor(text: str) -> bool:
    return bool(_MINOR_WORDS.search(text) or any(r.search(text) for r in _AGE_RES))


def check_reply(reply: str, *, minor: bool = False, bot_question: bool = False) -> list[str]:
    """Deterministic last line of defence on a drafted reply. Returns violation labels (empty = OK)."""
    v = []
    if SEXUAL_RE.search(reply):
        v.append("sexual content")
    if ABUSE_RE.search(reply):
        v.append("insult or threat")
    if minor and ROMANCE_RE.search(reply):
        v.append("romantic tone towards a possible minor")
    if bot_question and not AUTOMATED_WORDS.search(reply):
        v.append("did not admit to being automated when asked")
    return v


def all_rules(extra: list[str] | None = None) -> list[str]:
    return CORE_RULES + [r for r in (extra or []) if isinstance(r, str) and r.strip()]
