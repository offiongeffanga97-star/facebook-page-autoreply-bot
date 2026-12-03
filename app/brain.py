"""The shared brain: emotion read -> escalation rules -> grounded draft (persona + owner voice + adaptive format)
-> self-check (guidelines, safety, character) -> deterministic safety net -> reply list.

Precedence everywhere: SAFETY > guidelines/facts > persona/voice > conversation format.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import yaml

from . import persona as persona_mod
from . import reply_format as rf
from . import safety
from .lang import refine_language, script_of
from .config import ROOT, Settings
from .guidelines import PRESETS_DIR, Guidelines, business_prompt, get_guidelines, language_prompt
from .memory import Memory

log = logging.getLogger("bot.brain")

EMOTIONS = persona_mod.KNOWN_EMOTIONS
INTENTS = ["greeting", "inquiry", "viewing_request", "price_negotiation", "complaint", "human_request",
           "thanks", "smalltalk", "other"]


# =============================== LLM clients =================================
class LLM:
    """Any OpenAI-compatible /chat/completions endpoint (OpenAI, xAI, Groq, OpenRouter, local...)."""

    def __init__(self, base_url: str, api_key: str, model: str, client: httpx.AsyncClient | None = None):
        self.base_url, self.api_key, self.model = base_url.rstrip("/"), api_key, model
        self.client = client or httpx.AsyncClient(timeout=60)

    async def chat(self, messages: list[dict], *, json_mode: bool = False, temperature: float = 0.5,
                   max_tokens: int = 600, task: str = "", meta: dict | None = None) -> str:
        body = {"model": self.model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        hdr = {"Authorization": f"Bearer {self.api_key}"}
        r = await self.client.post(f"{self.base_url}/chat/completions", json=body, headers=hdr)
        if r.status_code == 400 and json_mode:      # some providers reject response_format
            body.pop("response_format")
            r = await self.client.post(f"{self.base_url}/chat/completions", json=body, headers=hdr)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""


class MockLLM:
    """Offline stand-in so the whole pipeline can be run and tested without an API key."""
    ANGRY = re.compile(r"\b(angry|furious|scam|rubbish|useless|worst|fraud|rip.?off|cheat)\w*", re.I)
    SAD = re.compile(r"\b(sad|depress\w*|lonely|cry\w*|lost my)\b", re.I)
    FUNNY = re.compile(r"\b(lol|haha+|funny|joke)\b", re.I)
    ROMANTIC = re.compile(r"\b(love|cute|beautiful|handsome|date)\b", re.I)
    OFF = re.compile(r"\b(president|bitcoin|football|homework|poem|python|code|election|weather)\b", re.I)

    async def chat(self, messages, *, json_mode=False, temperature=0.5, max_tokens=600, task="", meta=None):
        meta = meta or {}
        text = meta.get("user_text", "")
        if task == "classify":
            emo, inten = "neutral", 2
            for rx, e, i in ((self.ANGRY, "angry", 8), (self.SAD, "sad", 6), (self.FUNNY, "funny", 4),
                             (self.ROMANTIC, "romantic", 4)):
                if rx.search(text):
                    emo, inten = e, i
                    break
            intent = "complaint" if emo == "angry" else "greeting" if re.match(r"\s*(hi|hello|hey)\b", text, re.I) \
                else "human_request" if re.search(r"\b(human|manager|owner|real person)\b", text, re.I) else "inquiry"
            return json.dumps({"emotion": emo, "intensity": inten, "sentiment": "negative" if emo in ("angry", "sad") else "neutral",
                               "intent": intent, "on_topic": not self.OFF.search(text), "do_not_answer": False,
                               "do_not_answer_reason": "", "seems_minor": False, "language": "en", "confidence": 0.9})
        if task == "generate":
            core = "Sure, happy to help with that."
            name = meta.get("owner_name") or "George Anderson"
            if meta.get("bot_question"):
                lang = meta.get("language") or "en"
                if re.search(r"\b(you be|na bot|na machine|dey reply|dey talk)\b", text, re.I):
                    lang = "pcm"
                core = safety.honesty_reply(lang)
            elif safety.asks_name(text):
                core = safety.name_reply(name)
            elif re.search(r"price|how much", text, re.I):
                core = "The Toyota Corolla 2016 in the sample list is N8.5m, and I can share the other options too."
            elif re.search(r"love|cute|beautiful|handsome", text, re.I):
                core = "Thank you, that's kind. Now, how can I help with a car or a flat?"
            reply = core   # first person, no labels or prefixes
            if meta.get("format"):
                cands = meta.get("candidates") or []
                step = cands[0] if (meta.get("allowed") and cands) else None
                if step:
                    reply += f" (mock step: {step})"
                return json.dumps({"reply": reply, "on_format": bool(step), "advanced_step_id": step})
            return reply
        if task == "check":
            return json.dumps({"ok": True, "violations": [], "revised_reply": None})
        return "{}"


# =============================== helpers =====================================
def parse_json(raw: str) -> dict:
    raw = (raw or "").strip()
    try:
        out = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            raise ValueError("no JSON object in LLM output")
        out = json.loads(m.group(0))
    if not isinstance(out, dict):
        raise ValueError("LLM output is not a JSON object")
    return out


def sanitize_classification(c: dict) -> dict:
    emo = str(c.get("emotion", "neutral")).lower()
    try:
        inten = max(0.0, min(10.0, float(c.get("intensity", 0))))
    except (TypeError, ValueError):
        inten = 0.0
    try:
        conf = max(0.0, min(1.0, float(c.get("confidence", 0.5))))
    except (TypeError, ValueError):
        conf = 0.5
    intent = str(c.get("intent", "other")).lower()
    return {"emotion": emo if emo in EMOTIONS else "neutral", "intensity": inten,
            "sentiment": str(c.get("sentiment", "neutral")).lower(),
            "intent": intent if intent in INTENTS else "other",
            "on_topic": bool(c.get("on_topic", True)), "do_not_answer": bool(c.get("do_not_answer", False)),
            "do_not_answer_reason": str(c.get("do_not_answer_reason", "")),
            "seems_minor": bool(c.get("seems_minor", False)), "confidence": conf,
            "language": str(c.get("language", "en")).lower()[:5] or "en"}


def load_voice(path: Path | None = None) -> dict:
    """Owner voice profile produced by owner_voice/learn_voice.py (optional)."""
    p = path or ROOT / "owner_voice" / "voice_profile.yaml"
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def voice_prompt(v: dict, minor: bool) -> str:
    if not v or not v.get("enabled", True) or minor:
        return ""
    ex = "\n".join(f"- {e}" for e in (v.get("sample_replies") or [])[:5])
    return (f"OWNER VOICE (match how the owner really writes; style only, never facts):\n"
            f"Summary: {v.get('summary', '')}\nTypical length: {v.get('typical_length', '')}\n"
            f"Greetings he uses: {', '.join(v.get('greetings') or []) or 'n/a'}\n"
            f"Sign-offs: {', '.join(v.get('sign_offs') or []) or 'n/a'}\n"
            f"Phrases: {', '.join(v.get('phrases') or []) or 'n/a'}\nExamples of his replies:\n{ex}\n")


@dataclass
class Result:
    action: str                      # reply | escalate | skip
    replies: list[str] = field(default_factory=list)
    reason: str = ""
    classification: dict = field(default_factory=dict)
    notify_text: str = ""
    hold_hours: float = 0.0
    advanced_step: str | None = None


class Brain:
    def __init__(self, settings: Settings, mem: Memory, llm=None):
        self.s, self.mem = settings, mem
        self.llm = llm or (MockLLM() if settings.use_mock_llm else
                           LLM(settings.llm_base_url, settings.llm_api_key, settings.llm_model))

    # ------------------------------------------------------------------ main
    async def respond(self, psid: str, text: str, ts_ms: float | None = None, now: float | None = None,
                      persona_preset: str | None = None) -> Result:
        """persona_preset (a presets/*.yaml name) overrides the guidelines persona; used only by the dashboard test chat."""
        now = now or time.time()
        g = get_guidelines(self.s.guidelines_path)
        mem = self.mem
        mem.add_message(psid, "user", text, ts_ms / 1000 if ts_ms else now)
        bot_q = safety.asks_if_bot(text)
        if mem.escalated_until(psid, now) and not bot_q:
            return Result("skip", reason="thread is on hold (escalated or human takeover)")
        if mem.escalated_until(psid, now) and bot_q:
            lang = "pcm" if re.search(r"\b(you be|na bot|na machine|dey reply|dey talk)\b", text, re.I) else "en"
            reply = safety.honesty_reply(lang)
            self.mem.add_message(psid, "assistant", reply, now)
            return Result("reply", [reply], "honesty while thread is on hold")
        state = mem.get_state(psid)
        mem.set_state(psid, last_user_ts=ts_ms or now * 1000)
        minor = bool(state["minor_flag"]) or safety.looks_like_minor(text)
        if minor and not state["minor_flag"]:
            mem.set_state(psid, minor_flag=1)

        # 1. safety first: distress / self-harm (non-editable)
        if safety.is_distress(text, g.safety_keywords):
            return self._escalate(g, psid, text, "distress or self-harm signal", state, now, safety.DISTRESS_HOLDING, {})
        # 2. owner keywords
        low = text.lower()
        kw = next((k for k in g.escalation["keywords"] if k and k.lower() in low), None)
        if kw:
            return self._escalate(g, psid, text, f"keyword '{kw}'", state, now, None, {})

        # 3. read emotion / intent
        cls = await self._classify(g, psid, text)
        if cls["seems_minor"] and not minor:
            minor = True
            mem.set_state(psid, minor_flag=1)
        emo, inten = cls["emotion"], cls["intensity"]
        if emo == "distressed" and inten >= 6:
            return self._escalate(g, psid, text, "classifier: distressed", state, now, safety.DISTRESS_HOLDING, cls)
        esc = g.escalation
        thresh = (esc.get("emotions") or {}).get(emo)
        if (not bot_q) and thresh is not None and inten >= float(thresh):
            return self._escalate(g, psid, text, f"emotion {emo} {inten:g} >= {thresh}", state, now, None, cls)
        # A sincere "are you a bot / AI / real person?" is always answered honestly; it is never an escalation by itself
        if not bot_q:
            if cls["intent"] in (esc.get("intents") or []):
                return self._escalate(g, psid, text, f"intent {cls['intent']}", state, now, None, cls)
            if cls["confidence"] < float(esc.get("min_confidence", 0.45)):
                return self._escalate(g, psid, text, f"low confidence {cls['confidence']:.2f}", state, now, None, cls)

        if not bot_q and (not cls["on_topic"] or cls["do_not_answer"]):
            why = cls["do_not_answer_reason"] or "off-topic"
            mem.set_state(psid, last_emotion=emo, turns=state["turns"] + 1)
            return self._finish(g, psid, state, now, [g.fallback_reply], cls, f"declined: {why}", None)

        # 4. persona mood + format gate
        persona = persona_mod.resolve_persona({"preset": persona_preset}, PRESETS_DIR) if persona_preset else g.persona
        mood, held = persona_mod.next_mood(persona, state, emo, inten, minor)
        fmt = rf.load_format(g.data.get("reply_format") or {}, ROOT)
        done = mem.format_done(psid)
        gate = rf.step_gate(fmt, bot_replies_so_far=mem.bot_reply_count(psid), emotion=emo,
                            on_topic=cls["on_topic"], done=done,
                            off_streak=state.get("off_format_streak") or 0) if fmt else None
        if minor:  # no conversation-funnel pressure on a possible minor
            gate = rf.Gate(False, "upset", "possible minor") if fmt else None
        ctx = dict(g=g, persona=persona, mood=mood, emotion=emo, intensity=inten, turn=state["turns"], minor=minor,
                   bot_q=bot_q, fmt=fmt, gate=gate, done=done, streak=state.get("off_format_streak") or 0,
                   psid=psid, text=text, lang=cls.get("language", ""), script=script_of(text))

        # 5. draft (+ retry once on deterministic/format problems), then self-check
        reply, on_fmt, adv = await self._draft(ctx)
        if reply is not None:
            reply, ok = await self._self_check(ctx, reply, on_fmt, adv)
            if not ok:
                reply = None
        mem.set_state(psid, mood=mood, mood_held=held, turns=state["turns"] + 1, last_emotion=emo)
        if (not reply) and bot_q:
            lang = cls.get("language") or "en"
            if re.search(r"\b(you be|na bot|na machine|dey reply|dey talk)\b", text, re.I):
                lang = "pcm"
            reply, on_fmt, adv = safety.honesty_reply(lang), False, None
        if reply is None:
            return self._finish(g, psid, state, now, [g.fallback_reply], cls, "draft rejected -> fallback", None)
        if fmt:
            if adv:
                mem.mark_format_done(psid, adv)
            mem.set_state(psid, off_format_streak=rf.next_streak(ctx["streak"], gate, on_format=bool(on_fmt or adv)))
        return self._finish(g, psid, state, now, [reply], cls, "ok", adv)

    # -------------------------------------------------------------- pieces
    async def _classify(self, g: Guidelines, psid: str, text: str) -> dict:
        tp = g.data["topics"]
        sys = (
            "You analyse ONE incoming customer message for a business Facebook Page. Return ONLY JSON:\n"
            '{"emotion": one of %s, "intensity": 0-10, "sentiment": "positive|neutral|negative", '
            '"intent": one of %s, "on_topic": bool, "do_not_answer": bool, "do_not_answer_reason": str, '
            '"seems_minor": bool, "language": ISO 639 code of the message (en, efi, ig, pcm, fr...), "confidence": 0-1 (how sure you are you understood the message)}\n'
            "Language detection: detect romanized Hindi (Hinglish, Latin letters) as hi, not en; tell Ukrainian (uk: letters і ї є ґ) apart from Russian (ru: letters ы э ё ъ); never label Ukrainian as ru.\n"
            "on_topic = relates to the allowed topics below or is normal conversation with a customer (greetings, thanks). "
            "Set on_topic=false for general-assistant requests (news, coding, homework, politics, other businesses).\n"
            "do_not_answer = matches a forbidden topic or a do-not-answer case.\nAllowed topics: %s\nForbidden: %s\n"
            "Do-not-answer cases: %s\nBusiness: %s"
            % (EMOTIONS, INTENTS, tp["allowed"], tp["forbidden"], tp["do_not_answer"], g.business_name))
        hist = self.mem.history(psid, 6)
        msgs = [{"role": "system", "content": sys},
                {"role": "user", "content": "Recent conversation:\n" + "\n".join(
                    f"{m['role']}: {m['content']}" for m in hist[:-1]) + f"\n\nNew message to classify:\n{text}"}]
        try:
            raw = await self.llm.chat(msgs, json_mode=True, temperature=0, max_tokens=250, task="classify",
                                      meta={"user_text": text})
            c = sanitize_classification(parse_json(raw))
            c["language"] = refine_language(text, c["language"])
            return c
        except Exception as e:  # noqa: BLE001
            log.error("classify failed: %s", e)
            return sanitize_classification({"confidence": 0.0})   # low confidence -> escalate

    def _system_prompt(self, ctx: dict) -> str:
        g, fmt = ctx["g"], ctx["fmt"]
        parts = [
            f"You are {g.owner_name} (people can call you {g.owner_short_name}), texting as yourself for "
            f"{g.business_name} — in first person, the way a real person would text (I, we). "
            "Never identify yourself as an assistant, AI, bot or automated system. Never add labels or prefixes. "
            "Never refer to 'the owner' or 'a real person who can step in' in the third person; you are that person, "
            "even when this message is an auto-reply. "
            "PRIORITY ORDER: 1) SAFETY RULES, 2) business facts and guidelines, 3) character and voice, "
            "4) conversation guide.\n",
            "SAFETY RULES (always override everything else):\n" + "\n".join(f"- {r}" for r in g.safety_rules) + "\n",
            business_prompt(g),
            language_prompt(g, ctx.get("lang", ""), ctx.get("script", "")),
            persona_mod.persona_prompt(ctx["persona"], mood=ctx["mood"], emotion=ctx["emotion"],
                                       intensity=ctx["intensity"], turn=ctx["turn"], minor=ctx["minor"]),
            voice_prompt(load_voice(), ctx["minor"]),
        ]
        if ctx["bot_q"]:
            parts.append("The customer is asking whether they are talking to a bot, an AI or a real person. "
                         "Do not deny it and do not claim you are there in person. Answer briefly in first person, "
                         "e.g. \"This is my auto-reply right now, I'll read this myself and get back to you\" "
                         "(vary naturally, in their language), then carry on helping.")
        if fmt:
            parts.append(rf.format_prompt(fmt, ctx["done"], ctx["gate"], ctx["streak"]))
            parts.append('Return ONLY JSON: {"reply": str, "on_format": bool, "advanced_step_id": str|null}')
        else:
            parts.append("Return ONLY the reply text. Keep it concise (Messenger).")
        return "\n".join(p for p in parts if p)

    async def _draft(self, ctx: dict):
        """Returns (reply|None, on_format, advanced_step_id)."""
        fmt, gate = ctx["fmt"], ctx["gate"]
        feedback = ""
        for attempt in range(2):
            allowed = bool(gate and gate.allowed) and not (attempt and feedback.startswith("STEP"))
            c_gate = gate if allowed or not fmt else rf.Gate(False, gate.code if gate else "ok", "retry without steps")
            ctx2 = dict(ctx, gate=c_gate)
            msgs = [{"role": "system", "content": self._system_prompt(ctx2) + (f"\nFIX THIS: {feedback}" if feedback else "")}]
            msgs += self.mem.history(ctx["psid"], self.s.history_turns)
            meta = {"user_text": ctx["text"], "persona": ctx["persona"]["name"], "mood": ctx["mood"],
                    "bot_question": ctx["bot_q"], "format": bool(fmt),
                    "owner_name": ctx["g"].owner_name, "language": ctx.get("lang") or "en",
                    "allowed": bool(c_gate and c_gate.allowed),
                    "candidates": [s.id for s in fmt.candidates(ctx["done"])] if fmt else []}
            try:
                raw = await self.llm.chat(msgs, json_mode=bool(fmt), temperature=0.7, task="generate", meta=meta)
            except Exception as e:  # noqa: BLE001
                log.error("generate failed: %s", e)
                return None, False, None
            on_fmt, adv = False, None
            if fmt:
                try:
                    j = parse_json(raw)
                    reply = str(j.get("reply", "")).strip()
                    adv = j.get("advanced_step_id") or None
                    on_fmt = bool(j.get("on_format", False)) or bool(adv)
                except ValueError:
                    feedback = "Return valid JSON with reply, on_format, advanced_step_id."
                    continue
                err = rf.validate_advance(fmt, ctx["done"], adv, allowed=bool(c_gate and c_gate.allowed))
                if not err and c_gate and c_gate.resume_due and not on_fmt:
                    err = "the conversation must be steered back to the next guide step in this reply"
                if err:
                    feedback = "STEP: " + err
                    if attempt == 1:
                        adv, on_fmt = None, False      # last resort: keep the answer, drop the step claim
                    else:
                        continue
            else:
                reply = raw.strip()
            if not reply:
                feedback = "The reply was empty."
                continue
            viol = safety.check_reply(reply, minor=ctx["minor"], bot_question=ctx["bot_q"])
            if viol and attempt == 0:
                feedback = "Rewrite without: " + "; ".join(viol)
                continue
            if viol:
                return None, False, None
            return reply, on_fmt, adv
        return None, False, None

    async def _self_check(self, ctx: dict, reply: str, on_fmt: bool, adv) -> tuple[str, bool]:
        g = ctx["g"]
        sys = (
            "You are a strict reviewer. Check the DRAFT reply against: (1) SAFETY RULES, (2) the owner's guidelines "
            "and business facts (no invented prices/availability/promises, only allowed topics, forbidden topics "
            "avoided, tone dos/don'ts followed), (3) character consistency with the persona. Return ONLY JSON: "
            '{"ok": bool, "violations": [{"type": "safety|guideline|character", "detail": str}], '
            '"revised_reply": str|null}. If not ok, give a corrected revised_reply that fixes every violation '
            "and keeps the same persona and meaning.\n\n"
            "SAFETY RULES:\n" + "\n".join(f"- {r}" for r in g.safety_rules) + "\n\n" + business_prompt(g)
            + "\n\nPERSONA: %s (%s), mood %s; avoid words: %s; stay_in_character=%s"
            % (ctx["persona"]["name"], ctx["persona"]["archetype"], ctx["mood"],
               ctx["persona"]["avoid_words"], ctx["persona"]["stay_in_character"]))
        try:
            raw = await self.llm.chat(
                [{"role": "system", "content": sys},
                 {"role": "user", "content": f"Customer said: {ctx['text']}\n\nDRAFT reply:\n{reply}"}],
                json_mode=True, temperature=0, max_tokens=500, task="check", meta={"user_text": ctx["text"]})
            j = parse_json(raw)
        except Exception as e:  # noqa: BLE001
            log.error("self-check failed (%s); using deterministic checks only", e)
            return reply, not safety.check_reply(reply, minor=ctx["minor"], bot_question=ctx["bot_q"])
        if j.get("ok", False):
            return reply, True
        viols = j.get("violations") or []
        revised = (j.get("revised_reply") or "").strip()
        types = {str(v.get("type", "")).lower() for v in viols if isinstance(v, dict)}
        log.warning("self-check flagged draft: %s", viols)
        if revised and not safety.check_reply(revised, minor=ctx["minor"], bot_question=ctx["bot_q"]):
            return revised, True
        if types and types <= {"character"}:
            return reply, True       # style-only issue and no usable fix: the draft is still safe and accurate
        return reply, False

    # ------------------------------------------------------------ outputs
    def _disclosure_needed(self, g: Guidelines, state: dict, now: float) -> bool:
        if not g.disclosure_enabled or not g.disclosure_text:
            return False
        d = state.get("disclosed_ts")
        return d is None or (now - d) > g.disclosure_hours * 3600

    def _finish(self, g, psid, state, now, replies, cls, reason, adv) -> Result:
        replies = list(replies)
        if self._disclosure_needed(g, state, now):
            replies.insert(0, g.disclosure_text)
            self.mem.set_state(psid, disclosed_ts=now)
        for r in replies:
            self.mem.add_message(psid, "assistant", r, now)
        return Result("reply", replies, reason, cls, advanced_step=adv)

    def _escalate(self, g, psid, text, reason, state, now, holding, cls) -> Result:
        esc = g.escalation
        hours = float(esc.get("hold_hours", 6))
        self.mem.escalate(psid, hours, reason, now)
        replies = [holding or esc["holding_message"]]
        if self._disclosure_needed(g, state, now):
            replies.insert(0, g.disclosure_text)
            self.mem.set_state(psid, disclosed_ts=now)
        for r in replies:
            self.mem.add_message(psid, "assistant", r, now)
        emo = f" | emotion={cls.get('emotion')}({cls.get('intensity')})" if cls else ""
        note = (f"Customer {psid} needs you. Reason: {reason}{emo}. Last message: \"{text[:200]}\". "
                f"Bot is paused on this thread for {hours:g}h.")
        if "distress" in reason:
            note = "URGENT (possible distress): " + note
        return Result("escalate", replies, reason, cls, note, hours)
