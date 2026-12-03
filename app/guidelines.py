"""Loads guidelines.yaml on every message (hot reload) and turns it into prompt text."""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .lang import NON_LATIN_NATIVE

from . import persona as persona_mod
from . import safety

log = logging.getLogger("bot.guidelines")

PRESETS_DIR = Path(__file__).resolve().parent.parent / "presets"

DEFAULTS: dict = {
    "business": {"name": "My Business", "description": "", "location": "", "hours": "", "contact": ""},
    "tone": {"style": "friendly, clear and respectful", "language": "English; mirror light Nigerian Pidgin if the customer uses it",
             "dos": [], "donts": []},
    "topics": {"allowed": [], "forbidden": [], "do_not_answer": []},
    "escalation": {
        "hold_hours": 6,
        "keywords": [],
        "emotions": {"angry": 7, "frustrated": 8},
        "intents": ["human_request", "complaint"],
        "min_confidence": 0.45,
        "holding_message": "Thanks for your message. I've passed this to the owner, who will reply personally as soon as possible.",
    },
    "faqs": [],
    "disclosure": {"text": "", "repeat_after_hours": 24},
    "fallback_reply": "Sorry, I can't help with that here, but the owner will be happy to. Please leave your question and a contact number.",
    "languages": {"default": "en", "preferred": ["en"], "unlisted_policy": "reply_in_detected", "low_resource": []},
    "reply_format": {},
    "persona": {},
    "safety": {"extra_rules": [], "extra_escalation_keywords": []},
}


class GuidelineError(Exception):
    pass


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        elif v is not None:
            out[k] = v
    return out


@dataclass
class Guidelines:
    data: dict
    persona: dict = field(default_factory=dict)
    path: str = ""

    # convenient accessors ------------------------------------------------
    @property
    def business_name(self) -> str:
        return self.data["business"]["name"]

    @property
    def escalation(self) -> dict:
        return self.data["escalation"]

    @property
    def fallback_reply(self) -> str:
        return self.data["fallback_reply"]

    @property
    def safety_rules(self) -> list[str]:
        return safety.all_rules(self.data["safety"].get("extra_rules"))

    @property
    def safety_keywords(self) -> list[str]:
        return list(self.data["safety"].get("extra_escalation_keywords") or [])

    @property
    def disclosure_text(self) -> str:
        t = (self.data["disclosure"].get("text") or "").strip()
        if not t:  # the disclosure can't be switched off by leaving it blank
            t = ("Quick note: I'm an automated assistant for {business}. A real person can step in whenever "
                 "needed.")
        return t.replace("{business}", self.business_name)

    @property
    def disclosure_hours(self) -> float:
        try:
            h = float(self.data["disclosure"].get("repeat_after_hours", 24))
        except (TypeError, ValueError):
            h = 24
        return min(max(h, 1), 168)  # clamp: never "never"

    @property
    def scope_phrase(self) -> str:
        allowed = self.data["topics"]["allowed"]
        return ", ".join(allowed[:3]) if allowed else "questions about the business"


LANG_NAMES = {"en": "English", "efi": "Efik", "ig": "Igbo", "pcm": "Nigerian Pidgin", "ro": "Romanian", "es": "Spanish",
              "pl": "Polish", "da": "Danish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese",
              "ar": "Arabic", "ru": "Russian", "zh": "Chinese", "ja": "Japanese", "uk": "Ukrainian", "hi": "Hindi", "ko": "Korean", "tr": "Turkish", "nl": "Dutch", "yo": "Yoruba", "ha": "Hausa"}
UNLISTED_POLICIES = ("reply_in_detected", "fallback_default")


def language_prompt(g: "Guidelines", detected: str = "", script: str = "") -> str:
    """Language rules for the prompt. `detected` is the classifier's ISO code for the customer's message."""
    L = g.data["languages"]
    default = str(L.get("default", "en"))
    policy = L.get("unlisted_policy", "reply_in_detected")
    if policy not in UNLISTED_POLICIES:
        policy = "reply_in_detected"
    pref = [str(x) for x in (L.get("preferred") or [default])]
    low = [str(x) for x in (L.get("low_resource") or [])]
    name = lambda c: LANG_NAMES.get(c, c)  # noqa: E731
    lines = [f"LANGUAGE: default {name(default)}. Preferred (fully supported): {', '.join(name(c) for c in pref)}.",
             "Reply in the language the customer writes in (mirror light code-switching naturally)."]
    d = (detected or "").lower()
    if d and d not in pref:
        lines.append(
            f"The customer's language ({name(d)}) is not on the preferred list: " +
            ("still answer in that language, keeping sentences simple and the facts exact." if policy == "reply_in_detected"
             else f"reply in {name(default)} and politely say you can continue in {name(default)}."))
    if script == "latin" and d in NON_LATIN_NATIVE:
        lines.append(f"SCRIPT: the customer typed {name(d)} in Latin letters (romanized, e.g. Hinglish). Reply in "
                     f"{name(d)} written in the same Latin letters, in their casual style. Do NOT switch to the "
                     "native script.")
    elif script in ("devanagari", "arabic", "cyrillic", "cjk", "hangul"):
        lines.append(f"SCRIPT: the customer wrote in the native {script} script; reply in that same script.")
    if low:
        lines.append(f"Low-resource languages ({', '.join(name(c) for c in low)}): use only short, simple phrases you are "
                     f"sure are correct (greetings, thanks). Never guess prices, dates or terms in them; give the facts in "
                     f"{name(default)} (or the customer's other language) alongside, so nothing important is lost.")
    return "\n".join(lines)


def _bullets(items) -> str:
    return "\n".join(f"- {i}" for i in items) if items else "- (none)"


def load_guidelines(path: str | Path, presets_dir: Path = PRESETS_DIR) -> Guidelines:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError as e:
        raise GuidelineError(f"guidelines file not found: {path}") from e
    except yaml.YAMLError as e:
        raise GuidelineError(f"guidelines YAML is invalid: {e}") from e
    if not isinstance(raw, dict):
        raise GuidelineError("guidelines.yaml must be a mapping at the top level")
    data = _merge(DEFAULTS, raw)
    if not str(data["business"].get("name", "")).strip():
        raise GuidelineError("business.name is required")
    for key in ("topics", "escalation", "tone", "disclosure", "safety", "business"):
        if not isinstance(data[key], dict):
            raise GuidelineError(f"'{key}' must be a mapping")
    if not isinstance(data["faqs"], list):
        raise GuidelineError("'faqs' must be a list")
    persona = persona_mod.resolve_persona(data.get("persona") or {}, presets_dir)
    return Guidelines(data=data, persona=persona, path=str(path))


_last_good: dict[str, Guidelines] = {}


def get_guidelines(path: str | Path) -> Guidelines:
    """Re-read the file on every call. If the owner saves a broken edit, keep serving the last good copy."""
    key = str(path)
    try:
        g = load_guidelines(path)
        _last_good[key] = g
        return g
    except GuidelineError as e:
        if key in _last_good:
            log.error("guidelines reload failed (%s); using last good version", e)
            return _last_good[key]
        raise


def business_prompt(g: Guidelines) -> str:
    d = g.data
    b, t, tp = d["business"], d["tone"], d["topics"]
    faqs = "\n".join(f"Q: {f.get('q')}\nA: {f.get('a')}" for f in d["faqs"] if isinstance(f, dict))
    return f"""BUSINESS FACTS (the only source of truth; never invent prices, availability, addresses or promises)
Name: {b['name']}
About: {b['description']}
Location: {b['location']}
Hours: {b['hours']}
Contact: {b['contact']}

FAQ (use these answers; stay consistent with them):
{faqs or '(none)'}

TONE (owner's rules)
Style: {t['style']}
Language: {t['language']}
Do:
{_bullets(t['dos'])}
Don't:
{_bullets(t['donts'])}

ALLOWED TOPICS (you are a customer-service assistant for this business, NOT a general-purpose assistant):
{_bullets(tp['allowed'])}
FORBIDDEN TOPICS (politely decline; never discuss):
{_bullets(tp['forbidden'])}
DO-NOT-ANSWER CASES (do not answer; use the fallback reply or hand over):
{_bullets(tp['do_not_answer'])}

If you do not know something from the facts above, say you will check with the owner. Do not guess."""
