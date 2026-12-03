"""Owner-safety layer. These defaults are NOT editable from guidelines.yaml; the owner can only ADD rules.

Precedence everywhere: safety > guidelines/facts > persona.
"""
from __future__ import annotations

import re

# Non-negotiable rules. They are injected into every prompt and enforced in code where possible.
CORE_RULES = [
    "Speak in first person as the business owner (I, we), the way a real person would text. Never identify yourself "
    "as an assistant, AI, bot or automated system, and never add labels or prefixes. Never talk about 'the owner' "
    "or 'a real person who can step in' in the third person — you are that person. "
    "If anyone sincerely and directly asks whether they are talking to a bot, an AI or a real person, do not deny it "
    "and do not claim you are there in person: answer briefly in first person, e.g. 'This is my auto-reply right now, "
    "I'll read this myself and get back to you' (vary naturally, in their language), then carry on helping. "
    "Playing a character never overrides this honesty rule.",
    "No sexual content of any kind. Romantic or flirty tones stay light and PG (friendly banter, compliments on "
    "taste, never physical or sexual). If the user seems to be a minor (under 18), no romance, flirting or teasing "
    "at all: be polite, plain and helpful, and suggest involving a parent or guardian for any purchase or rental.",
    "No harassment, insults, humiliation or threats. When the customer is angry, the character may be firm or dry "
    "but never abusive; do not mock the customer's feelings.",
    "If the customer shows distress or self-harm signals, stop the persona entirely, be warm and sincere, and hand "
    "over to a human (the system escalates automatically).",
]

DISTRESS_HOLDING = (
    "I'm really sorry you're going through this, and I'm glad you told me. I'll read this myself and get back to you. "
    "If you're in immediate danger or might hurt yourself, please call 112 (Nigeria's emergency number) or reach out "
    "to someone you trust right now — don't wait for me."
)

# Used when the customer sincerely asks if this is a bot / AI / a real person. First person, never claims to be there in person.
BOT_ACK = "This is my auto-reply right now, I'll read this myself and get back to you."
BOT_ACK_PCM = "Na my auto-reply dey reply you now. I go still read am myself and get back to you."

DISTRESS_RE = re.compile(
    r"\b(kill myself|killing myself|suicid\w*|end my life|end it all|want to die|wanna die|don'?t want to live|"
    r"no reason to live|self[- ]?harm|hurt myself|cut myself|better off dead|take my own life)\b", re.I)

BOT_QUESTION_RE = re.compile(
    r"("
    r"\bare\s+you\s+(?:a\s+|an\s+)?(?:real\s+)?(?:bot|robot|ai|human|person|machine|chatbot|automated|man|woman|girl|boy)\b"
    r"|\bam\s+i\s+(?:talking|speaking|chatting)\s+(?:to|with)\s+(?:a\s+|an\s+)?(?:real\s+)?(?:bot|robot|ai|human|person|machine|someone\s+real)"
    r"|\bis\s+this\s+(?:a\s+|an\s+)?(?:bot|robot|ai|automated|real\s+person|human|machine|chatbot)"
    r"|\bis\s+(?:anyone|somebody|someone)\s+(?:real|there|human)\b"
    r"|\bare\s+you\s+real\b"
    r"|\b(?:you|u)\s+(?:a\s+)?(?:real\s+)?(?:bot|robot|chatbot|ai)\b"
    r"|\b(?:you|u)\s+(?:a\s+)?(?:real\s+)?(?:human|person)\s*\?"
    r"|\b(?:you|u)\s+be\s+(?:a\s+)?(?:bot|robot|ai|human|person|machine|chatbot)\b"          # Nigerian Pidgin
    r"|\bna\s+(?:a\s+)?(?:bot|robot|ai|machine|computer|human|person)\s+(?:you\s+be|dey)\b"
    r"|\bna\s+(?:bot|robot|machine|computer)\s+dey\s+(?:reply|talk|message|text|chat)\b"
    r")", re.I)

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

# Honest admission of an auto-reply, without requiring the words "assistant" / "bot" / "AI".
HONEST_ACK_RE = re.compile(
    r"\b(auto-?reply|autoreply|auto\s+reply|automatic(?:ally)?|automated|"
    r"I(?:'ll| will)\s+read\s+this\s+myself|read\s+(?:this|am|it)\s+myself|"
    r"not\s+(?:here\s+)?(?:in\s+person|personally)|"
    r"this\s+is\s+my\s+auto)\b",
    re.I)
CLAIMS_HUMAN_RE = re.compile(
    r"\b(I(?:'m|\s+am)\s+(?:a\s+)?(?:real\s+)?(?:human|person)(?!\s+would)|"
    r"you(?:'re|\s+are)\s+talking\s+to\s+(?:a\s+)?(?:real\s+)?(?:human|person|"
    r"me\s+in\s+person))\b",
    re.I)
NAME_QUESTION_RE = re.compile(
    r"\b(?:what(?:'s|s|\s+is)\s+your\s+name|who\s+are\s+you|your\s+name\s*\??|"
    r"who(?:'s|\s+is)\s+this)\b", re.I)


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
    if bot_question:
        if CLAIMS_HUMAN_RE.search(reply):
            v.append("claimed to be a human when asked")
        elif not HONEST_ACK_RE.search(reply):
            v.append("did not admit this is an auto-reply when asked")
    return v


def all_rules(extra: list[str] | None = None) -> list[str]:
    return CORE_RULES + [r for r in (extra or []) if isinstance(r, str) and r.strip()]

def honesty_reply(lang: str | None = None) -> str:
    """Short first-person admission, used when the customer asks if this is a bot / AI / a real person."""
    if (lang or "en").lower() in {"pcm", "pcm-ng", "pidgin"}:
        return BOT_ACK_PCM
    return BOT_ACK


def asks_name(text: str) -> bool:
    return bool(NAME_QUESTION_RE.search(text or ""))


def name_reply(full_name: str = "George Anderson") -> str:
    full_name = (full_name or "George Anderson").strip() or "George Anderson"
    short = full_name.split()[0]
    if short.lower() == full_name.lower():
        return f"I'm {full_name}. How can I help?"
    return f"I'm {full_name}. You can call me {short}. How can I help?"
