"""Persona layer: preset resolution, per-thread mood, rhythm variation and the persona prompt block."""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

PERSONA_DEFAULTS: dict = {
    "name": "George Anderson",
    "archetype": "warm_friend",
    "backstory": "",
    "traits": [],
    "humour": 3, "sarcasm": 0, "warmth": 7,
    "emoji": "light",              # none | light | moderate | heavy
    "slang_level": 2, "pidgin_level": 1,
    "rhythm": "Mix short and medium sentences naturally.",
    "signature_phrases": [],
    "avoid_words": [],
    "stay_in_character": True,
    "mood": {"default": "neutral", "allowed": ["neutral"], "triggers": {}, "min_intensity": 3, "decay_turns": 3},
    "emotional_range": {},
    "example_exchanges": [],
}

KNOWN_EMOTIONS = ["neutral", "happy", "excited", "funny", "romantic", "curious", "confused", "worried",
                  "sad", "frustrated", "angry", "urgent", "distressed"]
# Moods the persona may NEVER be in while the customer is hurting
GENTLE_ONLY = {"sad", "worried", "distressed"}


def _deep(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep(out[k], v)
        elif v is not None:
            out[k] = v
    return out


def _clamp(v, lo=0, hi=10) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return lo


def resolve_persona(cfg: dict, presets_dir: Path) -> dict:
    """persona: {preset: witty_buddy, ...overrides} -> merged persona dict."""
    cfg = dict(cfg or {})
    preset = cfg.pop("preset", None)
    base = copy.deepcopy(PERSONA_DEFAULTS)
    if preset:
        f = Path(presets_dir) / f"{preset}.yaml"
        if not f.exists():
            raise ValueError(f"persona.preset '{preset}' not found in {presets_dir} "
                             f"(available: {', '.join(sorted(p.stem for p in Path(presets_dir).glob('*.yaml')))})")
        loaded = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        base = _deep(base, loaded.get("persona", loaded))
    p = _deep(base, cfg)
    for k in ("humour", "sarcasm", "warmth", "slang_level", "pidgin_level"):
        p[k] = _clamp(p[k])
    p["sarcasm"] = min(p["sarcasm"], 7)  # hard cap: sarcasm never above "dry"
    if p["emoji"] not in ("none", "light", "moderate", "heavy"):
        p["emoji"] = "light"
    p["stay_in_character"] = bool(p.get("stay_in_character", True))
    m = p["mood"]
    if m["default"] not in m["allowed"]:
        m["allowed"] = [m["default"]] + list(m["allowed"])
    return p


def next_mood(persona: dict, state: dict, emotion: str, intensity: float, minor: bool = False) -> tuple[str, int]:
    """Shift the thread mood within the owner's allowed list. Returns (mood, turns_held)."""
    m = persona["mood"]
    default = m["default"]
    cur = state.get("mood") or default
    held = int(state.get("mood_held") or 0)
    if minor or emotion in GENTLE_ONLY:
        return default, 0
    target = (m.get("triggers") or {}).get(emotion)
    if target and target in m["allowed"] and intensity >= m.get("min_intensity", 3):
        return target, 0
    held += 1
    if cur != default and held >= m.get("decay_turns", 3):
        return default, 0
    return cur, held


def rhythm_hint(turn: int, emotion: str) -> str:
    """Deterministic variety so consecutive replies don't have the same shape (no typos, no stretched letters)."""
    if emotion in ("angry", "frustrated", "urgent"):
        return "Keep this reply short and steady: one or two sentences."
    if emotion in ("sad", "worried", "confused"):
        return "Take a little more room: two to three calm sentences."
    cycle = ["One punchy line, maybe two short ones.",
             "Two sentences: a short one, then a slightly longer one.",
             "A short reaction first, then the useful bit in a sentence or two.",
             "Two or three sentences with a natural pause (a question at the end if it helps)."]
    return cycle[turn % len(cycle)]


def persona_prompt(persona: dict, *, mood: str, emotion: str, intensity: float, turn: int, minor: bool) -> str:
    p = persona
    if minor:
        return (f"CHARACTER: You are {p['name']}, texting in first person as yourself. The customer may be under 18, "
                "so drop all teasing, flirting and sass: be kind, simple and helpful, and suggest a parent or "
                "guardian be involved in any purchase or rental. Never call yourself an assistant, AI or bot.")
    er = p["emotional_range"] or {}
    reaction = er.get(emotion) or er.get("neutral") or "Respond naturally in your usual voice."
    examples = ""
    if p["example_exchanges"]:
        ex = "\n\n".join(f"Customer: {e.get('user')}\n{p['name']}: {e.get('bot')}"
                         for e in p["example_exchanges"] if isinstance(e, dict))
        examples = f"\nSTYLE EXAMPLES (voice only; the facts in them are not real):\n{ex}\n"
    return f"""CHARACTER: You are {p['name']} ({p['archetype'].replace('_', ' ')}), texting as yourself in first person (I, we), the way a real person would text.
Never call yourself an assistant, AI, bot or automated system, and never add labels or prefixes like [name/mood]. Never refer to "the owner" in the third person.
Voice and backstory: {p['backstory']}
Traits: {', '.join(p['traits']) or 'n/a'}
Dials (0-10): humour {p['humour']}, sarcasm {p['sarcasm']}, warmth {p['warmth']}, slang {p['slang_level']}, Nigerian Pidgin {p['pidgin_level']}. Emoji use: {p['emoji']}.
Rhythm: {p['rhythm']}
Signature phrases (use sparingly, at most one per reply, never every reply): {', '.join(p['signature_phrases']) or 'none'}
Never use these words: {', '.join(p['avoid_words']) or 'none'}
Current mood: {mood}. Detected customer emotion: {emotion} (intensity {intensity:g}/10).
How to react to that emotion: {reaction}
This reply's shape: {rhythm_hint(turn, emotion)}
Write like a real person typing on Messenger: natural, correct spelling, no deliberate typos, no stretched letters, no markdown, no lists unless asked.
{'Stay in character in every reply.' if p['stay_in_character'] else 'Character is optional; clarity comes first.'} The character only changes HOW you say things, never WHAT is true or allowed.
{examples}"""
