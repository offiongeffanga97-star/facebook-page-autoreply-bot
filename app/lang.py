"""Tiny language helpers. The LLM classifies language; this fixes the classic Ukrainian-vs-Russian mix-up."""
from __future__ import annotations

import re

UK_ONLY = re.compile(r"[іїєґІЇЄҐ]")            # letters used in Ukrainian, not in Russian
RU_ONLY = re.compile(r"[ыэёъЫЭЁЪ]")             # letters used in Russian, not in Ukrainian
CYRILLIC = re.compile(r"[\u0400-\u04FF]")
UK_WORDS = re.compile(r"\b(привіт|дякую|будь\s*ласка|добрий\s*день|скільки|коштує|мені|вас|що|як)\b", re.I)
RU_WORDS = re.compile(r"\b(привет|спасибо|пожалуйста|здравствуйте|сколько|стоит|мне|вас|что|как)\b", re.I)


def cyrillic_language(text: str) -> str | None:
    """'uk' / 'ru' when the script settles it, else None (let the LLM decide)."""
    if not CYRILLIC.search(text):
        return None
    uk, ru = bool(UK_ONLY.search(text)), bool(RU_ONLY.search(text))
    if uk and not ru:
        return "uk"
    if ru and not uk:
        return "ru"
    if not uk and not ru:
        u, r = bool(UK_WORDS.search(text)), bool(RU_WORDS.search(text))
        if u and not r and re.search(r"привіт|дякую|скільки|коштує|добрий", text, re.I):
            return "uk"
    return None


def refine_language(text: str, llm_lang: str) -> str:
    """Trust the script over the LLM for Cyrillic: never label Ukrainian text as Russian (or vice versa)."""
    det = cyrillic_language(text)
    if det:
        return det
    if romanized_hindi(text):          # Hinglish is often mislabelled as English
        return "hi"
    return llm_lang


# --- script matching (Hinglish and other romanized text) --------------------------------------------
NON_LATIN_NATIVE = {"hi", "ar", "ru", "uk", "zh", "ja", "ko"}
HINGLISH = re.compile(r"\b(kya|kaise|kitna|kitne|kitni|hai|hain|nahi|nahin|chahiye|aap|aapka|mujhe|mera|meri|bhai|"
                      r"ghar|gaadi|gadi|kiraya|batao|bataye|kab|kahan|kab|accha|acha|theek|thik|haan|abhi|paisa|"
                      r"dikhao|dekhna|milega|karo|kijiye|dhanyavad|shukriya)\b", re.I)


def script_of(text: str) -> str:
    """Dominant script of the letters in `text`: latin | devanagari | arabic | cyrillic | cjk | hangul | other."""
    counts = {"latin": 0, "devanagari": 0, "arabic": 0, "cyrillic": 0, "cjk": 0, "hangul": 0}
    for ch in text:
        o = ord(ch)
        if ch.isalpha() and o < 0x250:
            counts["latin"] += 1
        elif 0x900 <= o <= 0x97F:
            counts["devanagari"] += 1
        elif 0x600 <= o <= 0x6FF:
            counts["arabic"] += 1
        elif 0x400 <= o <= 0x4FF:
            counts["cyrillic"] += 1
        elif 0x3040 <= o <= 0x30FF or 0x4E00 <= o <= 0x9FFF:
            counts["cjk"] += 1
        elif 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
            counts["hangul"] += 1
    best = max(counts, key=counts.get)
    return best if counts[best] else "other"


def romanized_hindi(text: str) -> bool:
    """Hinglish: Latin-letter text with 2+ common Hindi words (or 1 in a very short message)."""
    if script_of(text) != "latin":
        return False
    hits = len(HINGLISH.findall(text))
    return hits >= 2 or (hits == 1 and len(text.split()) <= 4)
