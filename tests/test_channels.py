"""WhatsApp Cloud API channel + dashboard test chat (thread ids are namespaced, same brain as Messenger)."""
import json
import os
import sqlite3
import time

for k, v in {"ADMIN_TOKEN": "admintok", "APP_SECRET": "appsecret", "VERIFY_TOKEN": "fbverify", "WA_VERIFY_TOKEN": "waverify",
             "WA_ACCESS_TOKEN": "watoken", "WA_PHONE_NUMBER_ID": "123456", "DEMO_MODE": "false", "LLM_API_KEY": "",
             "LLM_MOCK": "1", "DB_PATH": ":memory:", "DRY_RUN": "1"}.items():
    os.environ[k] = v

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main as m  # noqa: E402
from app import messenger as mg  # noqa: E402
from app import whatsapp as wa_mod  # noqa: E402
from app.config import Settings  # noqa: E402
from app.memory import Memory  # noqa: E402

AUTH = {"Authorization": "Bearer admintok"}


def wa_payload(*messages, statuses=None):
    value = {"messaging_product": "whatsapp", "contacts": [{"wa_id": "2348011112222", "profile": {"name": "Ada"}}]}
    if messages:
        value["messages"] = list(messages)
    if statuses:
        value["statuses"] = statuses
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": value}]}]}


def text_msg(mid, body, ts=None):
    return {"from": "2348011112222", "id": mid, "timestamp": str(int(ts or time.time())), "type": "text", "text": {"body": body}}


def post_signed(client, payload, secret="appsecret"):
    raw = json.dumps(payload).encode()
    return client.post("/whatsapp/webhook", content=raw,
                       headers={"X-Hub-Signature-256": mg.sign(secret, raw), "Content-Type": "application/json"})


@pytest.fixture()
def env(monkeypatch):
    sent, reads = [], []

    async def fake_send(wa_id, text):
        sent.append((wa_id, text))
        return True

    async def fake_read(mid):
        reads.append(mid)

    monkeypatch.setattr(m.wa, "send_text", fake_send)
    monkeypatch.setattr(m.wa, "mark_read", fake_read)
    m.mem.reset_thread("wa:2348011112222")
    m.mem.reset_thread("test:web")
    for k in ("setting:bot_enabled", "setting:schedule_enabled"):
        m.mem.kv_set(k, "1" if k.endswith("enabled") and "bot" in k else "0")
    with TestClient(m.app) as c:
        yield c, sent, reads


# ---------------- verify ----------------
def test_wa_verify_ok_wrong_and_fallback(env):
    c, *_ = env
    q = {"hub.mode": "subscribe", "hub.verify_token": "waverify", "hub.challenge": "777"}
    r = c.get("/whatsapp/webhook", params=q)
    assert r.status_code == 200 and r.text == "777"
    assert c.get("/whatsapp/webhook", params={**q, "hub.verify_token": "nope"}).status_code == 403
    assert c.get("/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.challenge": "1"}).status_code == 403
    # falls back to VERIFY_TOKEN when WA_VERIFY_TOKEN is unset
    s = Settings(verify_token="fbverify", wa_verify_token_="")
    assert s.wa_verify_token == "fbverify"
    assert Settings(verify_token="fbverify", wa_verify_token_="wa").wa_verify_token == "wa"


# ---------------- signature ----------------
def test_wa_signature_rejected(env):
    c, sent, _ = env
    body = json.dumps(wa_payload(text_msg("wamid.sig1", "hello"))).encode()
    assert c.post("/whatsapp/webhook", content=body).status_code == 403                       # no header
    assert c.post("/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": "sha256=bad"}).status_code == 403
    assert post_signed(c, wa_payload(text_msg("wamid.sig1", "hello")), secret="wrong").status_code == 403
    assert sent == []


# ---------------- parsing ----------------
def test_parse_text_nontext_and_statuses():
    p = wa_payload(text_msg("w1", "hi there"),
                   {"from": "2348011112222", "id": "w2", "timestamp": "1700000000", "type": "image", "image": {"id": "x"}},
                   {"from": "2348011112222", "id": "w3", "timestamp": "1700000000", "type": "interactive",
                    "interactive": {"type": "button_reply", "button_reply": {"id": "b", "title": "Yes please"}}},
                   statuses=[{"id": "w0", "status": "delivered"}])
    evs = wa_mod.parse_messages(p)
    assert [(e.mid, e.text, e.kind) for e in evs] == [("w1", "hi there", "text"), ("w2", None, "image"),
                                                      ("w3", "Yes please", "interactive")]
    assert evs[0].thread == "wa:2348011112222" and evs[0].name == "Ada"
    bs = wa_mod.parse_messages(wa_payload({"from_user_id": "US.13491208655302741918", "id": "w9", "timestamp": "1700000000",
                                           "type": "text", "text": {"body": "hi"}}))
    assert bs[0].wa_id == "US.13491208655302741918" and bs[0].thread == "wa:US.13491208655302741918"   # username users
    assert wa_mod.parse_messages(wa_payload(statuses=[{"id": "w0", "status": "read"}])) == []   # statuses only
    assert wa_mod.parse_messages({"object": "page", "entry": []}) == []


# ---------------- dispatch ----------------
def test_wa_message_goes_through_brain_and_sends(env):
    c, sent, reads = env
    r = post_signed(c, wa_payload(text_msg("wamid.d1", "Hi, how much is the Corolla?")))
    assert r.status_code == 200
    assert reads == ["wamid.d1"]
    assert all(to == "2348011112222" for to, _ in sent)
    assert "N8.5m" in sent[-1][1]
    assert not any("automated assistant" in msg.lower() for _, msg in sent)
    hist = m.mem.history("wa:2348011112222")
    assert hist[0]["role"] == "user" and hist[-1]["role"] == "assistant"
    threads = {t["psid"]: t for t in m.mem.list_threads()}
    assert threads["wa:2348011112222"]["channel"] == "whatsapp"


def test_wa_dedupe_and_nontext_reply(env):
    c, sent, _ = env
    p = wa_payload(text_msg("wamid.dup", "hello"))
    post_signed(c, p)
    n = len(sent)
    assert n >= 1
    post_signed(c, p)                                  # Meta retry
    assert len(sent) == n
    img = {"from": "2348011112222", "id": "wamid.img", "timestamp": str(int(time.time())), "type": "audio", "audio": {}}
    post_signed(c, wa_payload(img))
    assert sent[-1][1] == wa_mod.NON_TEXT_REPLY and len(sent) == n + 1
    post_signed(c, wa_payload(statuses=[{"id": "x", "status": "sent"}]))
    assert len(sent) == n + 1


def test_wa_respects_switch_schedule_and_takeover(env):
    c, sent, _ = env
    m.mem.kv_set("setting:bot_enabled", "0")
    post_signed(c, wa_payload(text_msg("wamid.off", "hello")))
    assert sent == [] and m.mem.history("wa:2348011112222")[-1]["content"] == "hello"   # stored, not answered
    m.mem.kv_set("setting:bot_enabled", "1")
    m.mem.kv_set("setting:schedule_enabled", "1")
    m.mem.kv_set("setting:days", "")                   # closed every day
    m.mem.kv_set("setting:away_message", "We are away")
    post_signed(c, wa_payload(text_msg("wamid.away1", "hello?")))
    post_signed(c, wa_payload(text_msg("wamid.away2", "anyone?")))
    assert sent == [("2348011112222", "We are away")]  # away message only once per 6h
    m.mem.kv_set("setting:schedule_enabled", "0")
    m.mem.kv_set("setting:days", "mon,tue,wed,thu,fri,sat,sun")
    c.post("/api/thread/wa:2348011112222/pause", json={"paused": True}, headers=AUTH)
    sent.clear()
    post_signed(c, wa_payload(text_msg("wamid.held", "hi again")))
    assert sent == []
    c.post("/api/thread/wa:2348011112222/pause", json={"paused": False}, headers=AUTH)
    post_signed(c, wa_payload(text_msg("wamid.back", "hi again")))
    assert len(sent) >= 1
    m.mem.kv_set("setting:days", "mon,tue,wed,thu,fri,sat")


def test_wa_escalation_holds_thread(env):
    c, sent, _ = env
    post_signed(c, wa_payload(text_msg("wamid.esc", "I want to speak to a real person, this is a scam")))
    assert len(sent) >= 1
    assert m.mem.escalated_until("wa:2348011112222") > 0


def test_wa_send_request_shape(monkeypatch):
    import asyncio
    import httpx
    seen = {}

    def handler(req: httpx.Request):
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers["authorization"], json.loads(req.content)
        return httpx.Response(200, json={})

    s = Settings(wa_access_token="tok", wa_phone_number_id="999", graph_version="v26.0")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    w = wa_mod.WhatsApp(s, client)
    assert asyncio.run(w.send_text("wa:2348011112222", "hello"))
    assert seen["url"] == "https://graph.facebook.com/v26.0/999/messages"
    assert seen["auth"] == "Bearer tok"
    assert seen["body"]["messaging_product"] == "whatsapp" and seen["body"]["type"] == "text"
    assert seen["body"]["to"] == "2348011112222" and seen["body"]["text"]["body"] == "hello"
    assert asyncio.run(w.send_text("wa:US.134912", "hey"))
    assert seen["body"]["recipient"] == "US.134912" and "to" not in seen["body"]


# ---------------- health ----------------
def test_health_fields_no_secrets(env):
    c, *_ = env
    h = c.get("/health").json()
    assert h["whatsapp_configured"] is True and h["llm_configured"] is False and h["ok"] is True
    assert "watoken" not in json.dumps(h)


# ---------------- test chat ----------------
def test_test_chat_requires_token(env):
    c, *_ = env
    assert c.post("/api/test/message", json={"text": "hi"}).status_code == 401
    assert c.post("/api/test/reset").status_code == 401
    assert c.post("/api/test/message", json={"text": "hi"}, headers={"Authorization": "Bearer x"}).status_code == 401


def test_test_chat_mock_persona_and_reset(env):
    c, *_ = env
    r = c.post("/api/test/message", json={"text": "How much is the Corolla?", "persona": "funny"}, headers=AUTH).json()
    assert r["mock"] is True and "MOCK" in r["label"] and r["action"] == "reply"
    assert r["replies"] and not any(x.startswith("[") for x in r["replies"])   # no persona/mood labels
    assert not any("automated assistant" in x.lower() for x in r["replies"])
    flirty = c.post("/api/test/message", json={"text": "you are cute", "persona": "romantic"}, headers=AUTH).json()
    assert flirty["persona"] == "romantic" and flirty["replies"]
    assert [t["channel"] for t in c.get("/api/state", headers=AUTH).json()["threads"] if t["psid"] == "test:web"] == ["test"]
    assert c.post("/api/test/message", json={"text": "x", "persona": "bogus"}, headers=AUTH).status_code == 422
    assert c.post("/api/test/message", json={"text": "  "}, headers=AUTH).status_code == 422
    assert c.post("/api/test/reset", headers=AUTH).json() == {"reset": True}
    assert m.mem.history("test:web") == []


def test_test_chat_escalation_note(env):
    c, *_ = env
    r = c.post("/api/test/message", json={"text": "give me the manager now, you are useless"}, headers=AUTH).json()
    assert r["action"] == "escalate"
    held = c.post("/api/test/message", json={"text": "hello?"}, headers=AUTH).json()
    assert held["action"] == "skip" and "Reset" in held["replies"][0]
    c.post("/api/test/reset", headers=AUTH)
    assert c.post("/api/test/message", json={"text": "hello"}, headers=AUTH).json()["action"] == "reply"


# ---------------- DB migration ----------------
def test_old_db_gets_channel_column(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, psid TEXT NOT NULL, role TEXT NOT NULL, "
                "text TEXT NOT NULL, ts REAL NOT NULL)")
    con.execute("INSERT INTO messages(psid, role, text, ts) VALUES('PSID1','user','old msg',1)")
    con.commit()
    con.close()
    mem = Memory(db)
    mem.add_message("wa:1", "user", "new", 2)
    ch = {t["psid"]: t["channel"] for t in mem.list_threads()}
    assert ch == {"PSID1": "messenger", "wa:1": "whatsapp"}


def test_test_chat_bot_question_always_replies(env):
    """A sincere bot/AI/real-person question must never come back empty, including Pidgin and common variants."""
    c, *_ = env
    c.post("/api/test/reset", headers=AUTH)
    questions = [
        "are you a bot?",
        "is this a robot",
        "am I talking to a human",
        "are you a real person?",
        "is this AI?",
        "you be bot?",
        "na bot you be?",
    ]
    for q in questions:
        r = c.post("/api/test/message", json={"text": q, "persona": "default"}, headers=AUTH)
        assert r.status_code == 200, q
        body = r.json()
        assert body["replies"] and all(x.strip() for x in body["replies"]), (q, body)
        blob = " ".join(body["replies"]).lower()
        assert "auto-reply" in blob or "read this myself" in blob or "read am myself" in blob, (q, body)
        assert "automated assistant" not in blob
        c.post("/api/test/reset", headers=AUTH)


def test_test_chat_name_is_george(env):
    c, *_ = env
    c.post("/api/test/reset", headers=AUTH)
    r = c.post("/api/test/message", json={"text": "what's your name?", "persona": "warm"}, headers=AUTH).json()
    assert r["replies"] and any("George" in x for x in r["replies"])
