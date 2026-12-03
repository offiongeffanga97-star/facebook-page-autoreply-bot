"""FastAPI app: Messenger webhook (verify + signed events), background processing, admin API."""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse

from . import admin as admin_mod
from . import messenger as mg
from .brain import Brain
from .config import Settings, load_settings
from .memory import Memory

settings: Settings = load_settings()
logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot.main")

mem = Memory(settings.db_path)
brain = Brain(settings, mem)
messenger = mg.Messenger(settings)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.demo_mode:
        n = admin_mod.seed_demo_conversations(mem)
        log.warning("DEMO MODE on: mock LLM, dry-run Meta sends, PAGE_ACCESS_TOKEN/APP_SECRET not required; seeded %s sample chat(s)", n)
    log.info("Messenger bot up | demo=%s | LLM=%s | send=%s | admin=%s",
             settings.demo_mode, "MOCK" if settings.use_mock_llm else settings.llm_model,
             "LIVE" if settings.send_enabled else "DRY-RUN", "on" if settings.admin_token else "off")
    yield


app = FastAPI(title="Messenger auto-reply bot", lifespan=lifespan)
if settings.admin_cors_origin:   # lets a mobile wrapper / hosted PWA call /api/* from its own origin
    app.add_middleware(CORSMiddleware, allow_origins=[settings.admin_cors_origin], allow_methods=["GET", "POST"],
                       allow_headers=["Authorization", "Content-Type"])
app.include_router(admin_mod.build_router(settings, mem))


@app.get("/")
def root():
    return RedirectResponse("/admin")


@app.get("/health")
def health():
    return {"ok": True, "demo": settings.demo_mode}


@app.get("/webhook")
def verify(request: Request):
    """Meta's one-time GET handshake when you save the webhook URL."""
    challenge = mg.verify_challenge(dict(request.query_params), settings.verify_token)
    if challenge is None:
        return Response("verification failed", status_code=403)
    return PlainTextResponse(challenge)


@app.post("/webhook")
async def receive(request: Request, background: BackgroundTasks):
    raw = await request.body()
    if not mg.accept_webhook(settings.app_secret, raw, request.headers.get("X-Hub-Signature-256"),
                             demo_mode=settings.demo_mode):
        log.warning("rejected webhook: bad or missing signature")
        return Response("invalid signature", status_code=403)
    try:
        payload = await request.json()
    except ValueError:
        return Response("bad json", status_code=400)
    background.add_task(process_payload, payload)     # return 200 fast; Meta retries slow responders
    return {"status": "ok"}


async def process_payload(payload: dict) -> None:
    try:
        cfg = admin_mod.get_settings_dict(mem)
        if cfg["auto_takeover"] == "1":
            for psid in mg.parse_human_echoes(payload):    # owner replied by hand -> bot steps back
                mem.escalate(psid, float(cfg["takeover_hours"]), "human replied in Page Inbox")
                log.info("human takeover on %s for %sh", psid, cfg["takeover_hours"])
        for ev in mg.parse_events(payload):                # echoes / receipts are already dropped here
            if mem.seen_before(ev.mid):
                log.info("duplicate %s ignored", ev.mid)
                continue
            await handle_message(ev)
    except Exception:  # noqa: BLE001
        log.exception("processing failed")


async def handle_message(ev: mg.Incoming) -> None:
    cfg = admin_mod.get_settings_dict(mem)
    now = time.time()
    if not mg.within_window(ev.ts_ms, now):
        log.info("skip %s: customer's last message is older than %sh (outside standard window)", ev.psid, mg.WINDOW_HOURS)
        mem.add_message(ev.psid, "user", ev.text, ev.ts_ms / 1000)
        return
    if cfg["bot_enabled"] != "1":
        log.info("bot is switched off in the dashboard; not replying to %s", ev.psid)
        mem.add_message(ev.psid, "user", ev.text, ev.ts_ms / 1000)
        return
    if not admin_mod.schedule_open(cfg):
        mem.add_message(ev.psid, "user", ev.text, ev.ts_ms / 1000)
        key = f"away:{ev.psid}"
        if cfg["away_message"] and now - float(mem.kv_get(key, "0")) > 6 * 3600:
            mem.kv_set(key, str(now))
            await messenger.send_text(ev.psid, cfg["away_message"])
        return
    await messenger.action(ev.psid, "mark_seen")
    await messenger.action(ev.psid, "typing_on")
    res = await brain.respond(ev.psid, ev.text, ev.ts_ms, now)
    log.info("thread=%s action=%s reason=%s emotion=%s", ev.psid, res.action, res.reason,
             (res.classification or {}).get("emotion"))
    for r in res.replies:
        await messenger.send_text(ev.psid, r)
    if res.action == "escalate":
        await messenger.notify_owner(res.notify_text)
