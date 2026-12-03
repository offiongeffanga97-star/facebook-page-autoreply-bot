"""Admin: JSON API (bearer token) + a tiny PWA dashboard that uses it. Meant to also back a later mobile wrapper.

Endpoints: GET /api/state, POST /api/toggle, POST /api/thread/{psid}/pause, GET|POST /api/settings,
GET /admin (dashboard), /admin/manifest.webmanifest, /admin/sw.js, /admin/icon.svg, /admin/apple-touch-icon.png
"""
from __future__ import annotations

import hmac
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from .config import Settings
from .memory import Memory

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULTS = {
    "bot_enabled": "1",
    "schedule_enabled": "0",          # when on, the bot only auto-replies inside the hours below
    "start": "08:00", "end": "20:00",
    "days": "mon,tue,wed,thu,fri,sat",
    "tz": "Africa/Lagos",
    "away_message": "Thanks for your message. We're away right now and will reply when we're back.",
    "auto_takeover": "1",             # pause a thread when the owner replies by hand in Page Inbox
    "takeover_hours": "8",
}


def get_settings_dict(mem: Memory) -> dict:
    return {k: mem.kv_get(f"setting:{k}", d) for k, d in DEFAULTS.items()}


def schedule_open(cfg: dict, now_utc: datetime | None = None) -> bool:
    """True if auto-replies are allowed right now under the owner's schedule."""
    if cfg.get("schedule_enabled") != "1":
        return True
    try:
        tz = ZoneInfo(cfg.get("tz") or "Africa/Lagos")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("Africa/Lagos")
    now = (now_utc or datetime.now(ZoneInfo("UTC"))).astimezone(tz)
    if DAYS[now.weekday()] not in [d.strip() for d in cfg.get("days", "").split(",")]:
        return False
    hm = now.strftime("%H:%M")
    start, end = cfg.get("start", "00:00"), cfg.get("end", "23:59")
    return start <= hm < end if start <= end else (hm >= start or hm < end)   # overnight windows allowed


class SettingsIn(BaseModel):
    bot_enabled: bool | None = None
    schedule_enabled: bool | None = None
    start: str | None = None
    end: str | None = None
    days: list[str] | None = None
    tz: str | None = None
    away_message: str | None = None
    auto_takeover: bool | None = None
    takeover_hours: float | None = None


class ToggleIn(BaseModel):
    enabled: bool


TEST_THREAD = "test:web"
# dashboard persona picker -> presets/*.yaml ("default" = whatever guidelines.yaml sets)
TEST_PERSONAS = {"romantic": "flirty_friend", "angry": "tough_coach", "funny": "witty_buddy", "warm": "warm_friend",
                 "default": None}


class TestIn(BaseModel):
    text: str
    persona: str | None = None


class PauseIn(BaseModel):
    paused: bool
    hours: float | None = None


def build_router(settings: Settings, mem: Memory, brain=None) -> APIRouter:
    r = APIRouter()

    def auth(authorization: str | None = Header(default=None)) -> None:
        if not settings.admin_token:
            raise HTTPException(503, "admin is disabled: set ADMIN_TOKEN in .env")
        tok = (authorization or "").removeprefix("Bearer ").strip()
        if not tok or not hmac.compare_digest(tok, settings.admin_token):
            raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"})

    @r.get("/api/state", dependencies=[Depends(auth)])
    def state():
        cfg = get_settings_dict(mem)
        return {"settings": cfg, "open_now": schedule_open(cfg), "threads": mem.list_threads(), "server_time": time.time()}

    @r.post("/api/toggle", dependencies=[Depends(auth)])
    def toggle(body: ToggleIn):
        mem.kv_set("setting:bot_enabled", "1" if body.enabled else "0")
        return {"bot_enabled": body.enabled}

    @r.post("/api/thread/{psid}/pause", dependencies=[Depends(auth)])
    def pause(psid: str, body: PauseIn):
        if body.paused:
            hours = body.hours or float(get_settings_dict(mem)["takeover_hours"])
            mem.escalate(psid, hours, "manual takeover (dashboard)")
        else:
            mem.clear_escalation(psid)
        return {"psid": psid, "paused": body.paused}

    @r.post("/api/test/message", dependencies=[Depends(auth)])
    async def test_message(body: TestIn):
        """Dashboard test chat: same brain, thread 'test:web'. Ignores the bot on/off switch and schedule on purpose."""
        text = body.text.strip()[:2000]
        if not text:
            raise HTTPException(422, "text is empty")
        persona = (body.persona or "default").lower()
        if persona not in TEST_PERSONAS:
            raise HTTPException(422, f"persona must be one of {', '.join(TEST_PERSONAS)}")
        if brain is None:
            raise HTTPException(503, "brain not available")
        res = await brain.respond(TEST_THREAD, text, persona_preset=TEST_PERSONAS[persona])
        mock = settings.use_mock_llm
        replies = list(res.replies)
        if res.action == "skip":
            replies = ["(The bot is holding this chat for the owner after an escalation. Tap Reset to start over.)"]
        elif res.action == "escalate":
            replies.append("(Test note: in a real chat the owner would now be alerted and the bot would pause. "
                           "Tap Reset to keep testing.)")
        return {"replies": replies, "action": res.action, "reason": res.reason, "persona": persona, "mock": mock,
                "emotion": (res.classification or {}).get("emotion"),
                "label": "MOCK reply (no real LLM configured)" if mock else "live LLM"}

    @r.post("/api/test/reset", dependencies=[Depends(auth)])
    def test_reset():
        mem.reset_thread(TEST_THREAD)
        return {"reset": True}

    @r.get("/api/settings", dependencies=[Depends(auth)])
    def read_settings():
        return get_settings_dict(mem)

    @r.post("/api/settings", dependencies=[Depends(auth)])
    def write_settings(body: SettingsIn):
        data = body.model_dump(exclude_none=True)
        if "days" in data:
            data["days"] = ",".join(d for d in data["days"] if d in DAYS)
        for k in ("start", "end"):
            if k in data:
                try:
                    datetime.strptime(data[k], "%H:%M")
                except ValueError:
                    raise HTTPException(422, f"{k} must be HH:MM") from None
        if "tz" in data:
            try:
                ZoneInfo(data["tz"])
            except Exception:  # noqa: BLE001
                raise HTTPException(422, "unknown timezone") from None
        for k, v in data.items():
            mem.kv_set(f"setting:{k}", ("1" if v else "0") if isinstance(v, bool) else str(v))
        return get_settings_dict(mem)

    # --- PWA shell -------------------------------------------------------------
    @r.get("/admin", response_class=HTMLResponse)
    def page():
        html = _html()
        banner = ('<div class="banner">DEMO MODE — sample chats only; nothing is sent to Messenger</div>'
                  if settings.demo_mode else "")
        html = html.replace("<!--BANNER-->", banner)
        html = html.replace("/*DEMO*/ false /*ENDDEMO*/", "true" if settings.demo_mode else "false")
        return html

    @r.get("/admin/manifest.webmanifest")
    def manifest():
        return JSONResponse({"name": "Messenger Bot Admin", "short_name": "BotAdmin", "start_url": "/admin",
                             "scope": "/admin", "display": "standalone", "background_color": "#101820",
                             "theme_color": "#101820",
                             "icons": [
                                 {"src": "/admin/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"},
                                 {"src": "/admin/icon.svg", "sizes": "any", "type": "image/svg+xml"},
                             ]},
                            media_type="application/manifest+json")

    @r.get("/admin/sw.js")
    def sw():
        return Response("self.addEventListener('install',e=>self.skipWaiting());"
                        "self.addEventListener('fetch',()=>{});", media_type="application/javascript")

    @r.get("/admin/icon.svg")
    def icon():
        return Response('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" '
                        'fill="#101820"/><path d="M12 46V20a6 6 0 0 1 6-6h28a6 6 0 0 1 6 6v16a6 6 0 0 1-6 6H24z" '
                        'fill="#2dd4bf"/></svg>', media_type="image/svg+xml")

    @r.get("/admin/apple-touch-icon.png")
    def apple_icon():
        path = Path(__file__).resolve().parent / "static" / "apple-touch-icon.png"
        return Response(path.read_bytes(), media_type="image/png")

    return r


def _html() -> str:
    return Path(__file__).with_name("admin.html").read_text(encoding="utf-8")


DEMO_SEED_KEY = "demo:seeded"

# Sample chats for the /admin dashboard when DEMO_MODE=true (Calabar cars + flats, matching the sample guidelines).
_DEMO_THREADS = (
    (
        "demo-ada",
        (
            ("user", "Hi, how much is the 2018 Corolla?"),
            ("assistant", "Hi! I'm an automated assistant for Effanga Motors & Homes. The 2018 Corolla is listed at \u20a67.8m, clean Lagos papers. Want me to check if it's still available for a viewing?"),
        ),
        None,
    ),
    (
        "demo-chinedu",
        (
            ("user", "Abeg, una get 2-bedroom for Calabar? Something near the university."),
            ("assistant", "Yes o, we have a 2-bed at Marian and another close to UNICAL, both self-con. Budget range you dey look at?"),
            ("user", "Marian one how much for a year?"),
        ),
        None,
    ),
    (
        "demo-maria",
        (
            ("user", "This is the third time the viewing has been cancelled. This is unacceptable."),
            ("assistant", "I'm really sorry about the cancelled viewings. I'm handing this to the owner now so they can sort a firm time with you."),
        ),
        "customer complaint (demo)",
    ),
)


def seed_demo_conversations(mem: Memory, now: float | None = None) -> int:
    """Insert 3 sample threads if the database is empty. Returns how many threads were added."""
    if mem.kv_get(DEMO_SEED_KEY) or mem.list_threads(now=now or time.time()):
        return 0
    now = now or time.time()
    for i, (psid, messages, reason) in enumerate(_DEMO_THREADS):
        for j, (role, text) in enumerate(messages):
            mem.add_message(psid, role, text, now - (len(_DEMO_THREADS) - i) * 600 + j * 30)
        if reason:
            mem.escalate(psid, 6, reason, now=now)
    mem.kv_set(DEMO_SEED_KEY, "1")
    return len(_DEMO_THREADS)
