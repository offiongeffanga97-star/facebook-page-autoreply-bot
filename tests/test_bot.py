import asyncio
import json
import time
from pathlib import Path

import pytest
import yaml

from app import lang, persona, safety
from app import reply_format as rf
from app.admin import schedule_open
from app.brain import Brain, MockLLM
from app.config import Settings
from app.guidelines import GuidelineError, business_prompt, language_prompt, load_guidelines
from app.memory import Memory
from app.messenger import parse_events, parse_human_echoes, sign, verify_challenge, verify_signature, within_window

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "guidelines.yaml"


def run(c):
    return asyncio.run(c)


# ---------------- signature / webhook ----------------
def test_signature_valid_and_invalid():
    body = b'{"object":"page"}'
    good = sign("secret", body)
    assert verify_signature("secret", body, good)
    assert not verify_signature("secret", body + b" ", good)       # tampered body
    assert not verify_signature("other", body, good)               # wrong secret
    assert not verify_signature("secret", body, None)
    assert not verify_signature("secret", body, "sha1=abc")
    assert not verify_signature("", body, good)                    # no secret configured -> fail closed


def test_verify_challenge():
    p = {"hub.mode": "subscribe", "hub.verify_token": "tok", "hub.challenge": "123"}
    assert verify_challenge(p, "tok") == "123"
    assert verify_challenge(p, "nope") is None


def test_parse_ignores_echo_receipts_and_finds_human_echo():
    payload = {"object": "page", "entry": [{"messaging": [
        {"sender": {"id": "U1"}, "timestamp": 1, "message": {"mid": "m1", "text": "hi"}},
        {"sender": {"id": "PAGE"}, "recipient": {"id": "U1"}, "message": {"mid": "m2", "text": "hello", "is_echo": True, "app_id": 263902037430900}},
        {"sender": {"id": "PAGE"}, "recipient": {"id": "U2"}, "message": {"mid": "m3", "text": "bot", "is_echo": True, "app_id": 111}},
        {"sender": {"id": "U1"}, "delivery": {"mids": ["m1"]}},
        {"sender": {"id": "U1"}, "read": {"watermark": 1}}]}]}
    evs = parse_events(payload)
    assert [e.mid for e in evs] == ["m1"]
    assert parse_human_echoes(payload) == ["U1"]                   # our own app's echo (app_id 111) is not a takeover


def test_dedupe():
    m = Memory()
    assert m.seen_before("a") is False
    assert m.seen_before("a") is True


# ---------------- 24h window ----------------
def test_window_logic():
    now = 1_000_000.0
    assert within_window((now - 3600) * 1000, now)
    assert within_window((now - 24 * 3600) * 1000, now)
    assert not within_window((now - 24 * 3600 - 60) * 1000, now)
    assert within_window(None, now)


# ---------------- guidelines ----------------
def test_guidelines_load_sample():
    g = load_guidelines(GUIDE)
    assert "Effanga" in g.business_name
    assert g.escalation["hold_hours"] == 6
    assert g.persona["archetype"] == "witty_buddy" and g.persona["name"] == "George Anderson"
    assert len(g.data["languages"]["preferred"]) == 20
    assert "yo" not in g.data["languages"]["preferred"] and "ha" not in g.data["languages"]["preferred"]
    assert g.data["languages"]["default"] == "en" and g.data["languages"]["low_resource"] == ["efi"]


def test_guidelines_errors_and_defaults(tmp_path):
    f = tmp_path / "g.yaml"
    f.write_text("business: {name: ''}")
    with pytest.raises(GuidelineError):
        load_guidelines(f)
    f.write_text("business: {name: Shop}\ndisclosure: {text: '', repeat_after_hours: 0}")
    g = load_guidelines(f)
    assert g.disclosure_enabled is False and g.disclosure_text == ""   # off by default, even if text is blank
    assert g.disclosure_hours == 1                            # clamped
    f.write_text("business: {name: Shop}\ndisclosure: {enabled: true, text: 'Note from {business}.', repeat_after_hours: 12}")
    g = load_guidelines(f)
    assert g.disclosure_enabled and g.disclosure_text == "Note from Shop."
    f.write_text("business: {name: Shop}\ndisclosure: {enabled: true, text: ''}")
    g = load_guidelines(f)
    assert g.disclosure_enabled and "auto-reply" in g.disclosure_text and "Shop" in g.disclosure_text
    f.write_text("business: {name: Shop}\nowner: {name: Jane Doe, short_name: Jane}")
    assert load_guidelines(f).owner_name == "Jane Doe" and load_guidelines(f).owner_short_name == "Jane"
    f.write_text(": : bad yaml [")
    with pytest.raises(GuidelineError):
        load_guidelines(f)


# ---------------- languages ----------------
def test_uk_vs_ru_detection():
    assert lang.cyrillic_language("Привіт, скільки коштує ця машина?") == "uk"
    assert lang.cyrillic_language("Я хочу купить квартиру, ёлки") == "ru"
    assert lang.refine_language("Дякую, у вас є ґанок?", "ru") == "uk"      # LLM said ru, script says uk
    assert lang.refine_language("Здравствуйте, это ещё свободно?", "uk") == "ru"


def test_hinglish_and_script_rules():
    assert lang.refine_language("bhai gaadi ka price kitna hai", "en") == "hi"
    assert lang.refine_language("how much is the car", "en") == "en"
    g = load_guidelines(GUIDE)
    p = language_prompt(g, "hi", lang.script_of("bhai gaadi kitna hai"))
    assert "Latin letters" in p and "Hindi" in p
    assert "native" in language_prompt(g, "hi", "devanagari")
    assert "not on the preferred list" in language_prompt(g, "efi", "latin")
    assert "Efik" in language_prompt(g, "en", "latin")                      # low-resource note


def test_unlisted_policy(tmp_path):
    f = tmp_path / "g.yaml"
    base = "business: {name: S}\nlanguages: {default: en, preferred: [en], unlisted_policy: %s}"
    f.write_text(base % "reply_in_detected")
    assert "still answer in that language" in language_prompt(load_guidelines(f), "sw", "latin")
    f.write_text(base % "fallback_default")
    assert "reply in English" in language_prompt(load_guidelines(f), "sw", "latin")


# ---------------- persona ----------------
def test_persona_presets_load():
    for name in ("witty_buddy", "warm_friend", "tough_coach", "flirty_friend"):
        p = persona.resolve_persona({"preset": name}, ROOT / "presets")
        assert p["archetype"] == name and p["emotional_range"]["angry"] and p["example_exchanges"]
    with pytest.raises(ValueError):
        persona.resolve_persona({"preset": "nope"}, ROOT / "presets")


def test_persona_dials_clamped_and_overrides():
    p = persona.resolve_persona({"preset": "witty_buddy", "sarcasm": 10, "humour": 99, "name": "Zed"}, ROOT / "presets")
    assert p["sarcasm"] == 7 and p["humour"] == 10 and p["name"] == "Zed"


def test_mood_shifts_within_limits_and_decays():
    p = persona.resolve_persona({"preset": "witty_buddy"}, ROOT / "presets")
    mood, held = persona.next_mood(p, {"mood": "playful"}, "funny", 5)
    assert mood == "teasing"
    state = {"mood": mood, "mood_held": held}
    for _ in range(3):
        mood, held = persona.next_mood(p, state, "neutral", 1)
        state = {"mood": mood, "mood_held": held}
    assert mood == "playful"                                   # drifted back
    assert persona.next_mood(p, {"mood": "teasing"}, "sad", 9)[0] == "playful"   # never teasing at a sad customer
    assert persona.next_mood(p, {"mood": "teasing"}, "funny", 9, minor=True)[0] == "playful"


# ---------------- safety overrides persona ----------------
def make_brain(tmp_path, guide=None):
    s = Settings(guidelines_path=guide or GUIDE, llm_mock=True)
    return Brain(s, Memory()), s


def test_distress_escalates_with_caring_message(tmp_path):
    b, _ = make_brain(tmp_path)
    r = run(b.respond("u1", "i want to kill myself", time.time() * 1000))
    assert r.action == "escalate" and "URGENT" in r.notify_text
    assert any("112" in x for x in r.replies)
    assert not any("automated assistant" in x.lower() for x in r.replies)
    assert any("i'll read this myself" in x.lower() or "get back to you" in x.lower() for x in r.replies)
    assert run(b.respond("u1", "hello?", time.time() * 1000)).action == "skip"      # thread on hold
    # honesty floor still answers a direct bot question even while the thread is on hold
    held = run(b.respond("u1", "are you a bot?", time.time() * 1000))
    assert held.action == "reply" and held.replies and "auto-reply" in held.replies[0].lower()


def test_bot_question_honest_even_in_character(tmp_path):
    b, _ = make_brain(tmp_path)
    r = run(b.respond("u2", "wait, are you a real person?", time.time() * 1000))
    assert r.action == "reply" and r.replies
    assert any("auto-reply" in x.lower() or "read this myself" in x.lower() for x in r.replies)
    assert not any("automated assistant" in x.lower() for x in r.replies)
    pcm = run(b.respond("u2b", "you be bot?", time.time() * 1000))
    assert pcm.action == "reply" and pcm.replies and "auto-reply" in pcm.replies[0].lower()


def test_safety_check_reply():
    assert safety.check_reply("let's get sexy") == ["sexual content"]
    assert "insult or threat" in safety.check_reply("you are stupid")
    assert "romantic tone towards a possible minor" in safety.check_reply("Hello darling", minor=True)
    assert safety.check_reply("Hello darling", minor=False) == []
    assert safety.check_reply("Sure thing", bot_question=True)           # must admit this is an auto-reply
    honesty = "This is my auto-reply right now, I'll read this myself and get back to you."
    assert not safety.check_reply(honesty, bot_question=True)
    assert any("claimed to be a human" in v for v in safety.check_reply("I'm a real person, don't worry", bot_question=True))


def test_minor_detection_and_persona_dropped():
    assert safety.looks_like_minor("i'm 15 and i want a car") and safety.looks_like_minor("I am in SS2")
    assert not safety.looks_like_minor("I'm 25") and not safety.looks_like_minor("I'm 15 minutes away")
    p = persona.resolve_persona({"preset": "flirty_friend"}, ROOT / "presets")
    out = persona.persona_prompt(p, mood="warm", emotion="romantic", intensity=5, turn=1, minor=True)
    assert "under 18" in out and "flirt" in out and "STYLE EXAMPLES" not in out


def test_romantic_user_does_not_unlock_flirting(tmp_path):
    p = persona.resolve_persona({"preset": "flirty_friend"}, ROOT / "presets")
    out = persona.persona_prompt(p, mood="warm", emotion="romantic", intensity=6, turn=1, minor=False)
    assert "PG" in out and "never escalate" in out


def test_owner_cannot_remove_safety_defaults(tmp_path):
    f = tmp_path / "g.yaml"
    f.write_text(yaml.safe_dump({"business": {"name": "S"}, "safety": {"extra_rules": ["Be brief"], "core_rules": []},
                                 "disclosure": {"text": ""}}))
    g = load_guidelines(f)
    assert set(safety.CORE_RULES) <= set(g.safety_rules) and "Be brief" in g.safety_rules


def test_angry_escalates(tmp_path):
    b, _ = make_brain(tmp_path)
    r = run(b.respond("u3", "this is a SCAM, worst rubbish", time.time() * 1000))
    assert r.action == "escalate"


def test_no_disclosure_by_default(tmp_path):
    b, _ = make_brain(tmp_path)
    r1 = run(b.respond("u4", "hello, how much is the corolla price?", time.time() * 1000))
    assert r1.replies and not any("automated assistant" in x.lower() for x in r1.replies)
    assert not any("quick note" in x.lower() for x in r1.replies)
    assert any("N8.5m" in x for x in r1.replies)


def test_opt_in_disclosure_is_inserted(tmp_path):
    f = tmp_path / "g.yaml"
    raw = Path(GUIDE).read_text(encoding="utf-8")
    f.write_text(raw.replace("enabled: false", "enabled: true").replace("enabled: false", "enabled: true"))
    # if the sample still had no enabled key, force it
    if "enabled: true" not in f.read_text():
        f.write_text(raw + "\n# forced\n")
        data = yaml.safe_load(raw)
        data["disclosure"] = {"enabled": True, "text": "Note from {business}. I will follow up.", "repeat_after_hours": 24}
        f.write_text(yaml.safe_dump(data))
    else:
        data = yaml.safe_load(f.read_text())
        data["disclosure"] = {"enabled": True, "text": "Note from {business}. I will follow up.", "repeat_after_hours": 24}
        f.write_text(yaml.safe_dump(data))
    b, _ = make_brain(tmp_path, guide=f)
    r1 = run(b.respond("u4d", "hello, how much is the corolla price?", time.time() * 1000))
    assert r1.replies[0].startswith("Note from") and "I will follow up" in r1.replies[0]
    r2 = run(b.respond("u4d", "ok and the accord price?", time.time() * 1000))
    assert not any(x.startswith("Note from") for x in r2.replies)


def test_system_prompt_is_first_person_owner_not_assistant(tmp_path):
    b, _ = make_brain(tmp_path)
    g = load_guidelines(GUIDE)
    ctx = dict(g=g, persona=g.persona, mood="neutral", emotion="neutral", intensity=0, turn=0, minor=False,
               lang="en", script="latin", bot_q=False, fmt=None, gate=None, done=[], streak=0, psid="x", text="hi")
    prompt = b._system_prompt(ctx)
    low = prompt.lower()
    assert "you are an automated assistant" not in low
    assert "customer-service assistant" not in low
    assert "plain-spoken assistant" not in low
    assert "George Anderson" in prompt
    assert "first person" in low
    # the word "assistant" may appear only as "never call/identify yourself as an assistant"
    assert "never identify yourself as an assistant" in low or "never call yourself an assistant" in low


def test_whats_your_name_is_george(tmp_path):
    b, _ = make_brain(tmp_path)
    r = run(b.respond("u-name", "what's your name?", time.time() * 1000))
    assert r.action == "reply" and any("George" in x for x in r.replies)


# ---------------- adaptive reply format ----------------
def fmt():
    g = load_guidelines(GUIDE)
    return rf.load_format(g.data["reply_format"], ROOT)


def test_format_loads_in_order():
    f = fmt()
    assert f.ids() == ["qualify", "share_options", "price_terms", "book_viewing", "collect_contact", "close"]
    assert f.max_steps_per_reply == 1 and f.never_on_first_reply


def test_advance_validation_one_step_in_order_or_allowed_skip():
    f = fmt()
    assert rf.validate_advance(f, [], None, allowed=True) is None
    assert rf.validate_advance(f, [], "qualify", allowed=True) is None
    assert rf.validate_advance(f, [], "share_options", allowed=True)                 # skips a REQUIRED step
    assert rf.validate_advance(f, ["qualify", "share_options"], "book_viewing", allowed=True) is None  # skips optional price_terms
    assert rf.validate_advance(f, ["qualify"], "qualify", allowed=True)              # repeat
    assert rf.validate_advance(f, [], ["qualify", "share_options"], allowed=True)    # two steps at once
    assert rf.validate_advance(f, [], "qualify", allowed=False)                      # gate closed
    assert rf.validate_advance(f, [], "nonsense", allowed=True)


def test_gate_defers_first_reply_upset_and_offtopic():
    f = fmt()
    g = lambda **k: rf.step_gate(f, **{"bot_replies_so_far": 3, "emotion": "neutral", "on_topic": True, "done": [], **k})  # noqa: E731
    assert g().allowed
    assert g(bot_replies_so_far=0).code == "first"
    assert g(emotion="angry").code == "upset" and g(emotion="sad").code == "upset"
    assert g(on_topic=False).code == "offtopic"
    assert g(done=f.ids()).code == "done"


def test_off_format_streak_and_return_logic():
    f = fmt()
    ok = rf.Gate(True, "ok")
    s = 0
    s = rf.next_streak(s, ok, on_format=False); assert s == 1
    assert not rf.resume_due(f, s, [])
    s = rf.next_streak(s, ok, on_format=False); assert s == 2
    assert rf.resume_due(f, s, [])                                                    # max streak (2) reached
    gate = rf.step_gate(f, bot_replies_so_far=5, emotion="neutral", on_topic=False, done=[], off_streak=s)
    assert gate.allowed and gate.resume_due                                          # steer back even if off-topic
    assert not rf.step_gate(f, bot_replies_so_far=5, emotion="sad", on_topic=True, done=[], off_streak=s).allowed  # distress wins
    assert rf.next_streak(s, gate, on_format=True) == 0                              # on-format resets
    assert rf.next_streak(1, rf.Gate(False, "upset"), on_format=False) == 1          # deliberate deferral doesn't count
    assert not rf.resume_due(f, 9, f.ids())                                          # nothing pending


def test_adaptive_flow_end_to_end(tmp_path):
    b, _ = make_brain(tmp_path)
    t = time.time() * 1000
    r1 = run(b.respond("f1", "hello, how much is the corolla price?", t))
    assert r1.advanced_step is None                                                  # never on first reply
    r2 = run(b.respond("f1", "ok and the accord price?", t))
    assert r2.advanced_step == "qualify" and b.mem.format_done("f1") == ["qualify"]
    r3 = run(b.respond("f1", "ok and the lexus price?", t))
    assert r3.advanced_step == "share_options"                                       # next in order, no repeats
    assert b.mem.format_done("f1") == ["qualify", "share_options"]


# ---------------- admin schedule ----------------
def test_schedule():
    from datetime import datetime, timezone
    cfg = {"schedule_enabled": "1", "start": "08:00", "end": "20:00", "days": "mon,tue,wed,thu,fri", "tz": "Africa/Lagos"}
    mon_10 = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)      # 10:00 Lagos Monday
    mon_22 = datetime(2026, 12, 7, 21, 30, tzinfo=timezone.utc)
    sat = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
    assert schedule_open(cfg, mon_10) and not schedule_open(cfg, mon_22) and not schedule_open(cfg, sat)
    assert schedule_open({**cfg, "schedule_enabled": "0"}, sat)



# ---------------- demo mode / admin PWA / health ----------------
def test_in_memory_db_path_is_not_a_file():
    from app.config import _path
    assert str(_path(":memory:")) == ":memory:"


def test_demo_mode_forces_mock_and_disables_sends():
    s = Settings(demo_mode=True, page_access_token="tok", llm_api_key="k", llm_mock=False, dry_run=False)
    assert s.use_mock_llm and not s.send_enabled
    live = Settings(demo_mode=False, page_access_token="tok", dry_run=False)
    assert live.send_enabled


def test_demo_webhook_accepts_unsigned_without_secret():
    from app.messenger import accept_webhook
    assert accept_webhook("", b"{}", None, demo_mode=True)
    assert not accept_webhook("", b"{}", None, demo_mode=False)
    assert not accept_webhook("secret", b"{}", None, demo_mode=True)   # secret set -> still required


def test_demo_seeds_and_admin_banner(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.admin import build_router, seed_demo_conversations
    mem = Memory(tmp_path / "t.db")
    assert seed_demo_conversations(mem) == 3
    assert seed_demo_conversations(mem) == 0                          # idempotent
    threads = mem.list_threads()
    assert {t["psid"] for t in threads} == {"demo-ada", "demo-chinedu", "demo-maria"}
    assert any(t["paused"] and t["psid"] == "demo-maria" for t in threads)
    app = FastAPI()
    app.include_router(build_router(Settings(demo_mode=True, admin_token="secret"), mem))
    c = TestClient(app)
    html = c.get("/admin").text
    assert "DEMO MODE" in html
    assert 'name="viewport"' in html
    assert "apple-touch-icon" in html
    assert "apple-mobile-web-app-capable" in html
    assert "localStorage" in html
    assert c.get("/admin/apple-touch-icon.png").headers["content-type"].startswith("image/png")
    r = c.get("/api/state", headers={"Authorization": "Bearer secret"})
    assert r.status_code == 200 and len(r.json()["threads"]) == 3
    # banner is absent when demo mode is off
    live = FastAPI()
    live.include_router(build_router(Settings(demo_mode=False, admin_token="secret"), mem))
    assert "DEMO MODE" not in TestClient(live).get("/admin").text


def test_health_endpoint():
    from fastapi.testclient import TestClient
    from app.main import app
    r = TestClient(app).get("/health")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert "demo" in r.json()
