"""Messenger Platform adapter: webhook signature, verify challenge, event parsing, Send API, owner alerts."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import smtplib
import time
from dataclasses import dataclass
from email.message import EmailMessage

import httpx

from .config import Settings

log = logging.getLogger("bot.messenger")

WINDOW_HOURS = 24          # Meta's standard messaging window
MAX_TEXT = 1900            # Send API text limit is 2000 chars


# --- webhook security -------------------------------------------------------
def verify_signature(app_secret: str, raw_body: bytes, header: str | None) -> bool:
    """Validate X-Hub-Signature-256 ('sha256=<hex>') over the RAW request body. Fails closed if no secret."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1].strip())


def sign(app_secret: str, raw_body: bytes) -> str:
    return "sha256=" + hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()


def accept_webhook(app_secret: str, raw_body: bytes, header: str | None, *, demo_mode: bool = False) -> bool:
    """Signature check, except in demo mode with no APP_SECRET (unsigned test posts are allowed)."""
    if demo_mode and not app_secret:
        return True
    return verify_signature(app_secret, raw_body, header)


def verify_challenge(params: dict, verify_token: str) -> str | None:
    """GET webhook verification: return hub.challenge if mode/token match, else None."""
    if params.get("hub.mode") == "subscribe" and verify_token and \
            hmac.compare_digest(str(params.get("hub.verify_token", "")), verify_token):
        return str(params.get("hub.challenge", ""))
    return None


# --- 24h window guard -------------------------------------------------------
def within_window(last_user_ts_ms: float | None, now_s: float | None = None, hours: float = WINDOW_HOURS) -> bool:
    """True if the customer's last message is <= `hours` old. Unknown timestamp -> assume inside."""
    if not last_user_ts_ms:
        return True
    now_s = time.time() if now_s is None else now_s
    return (now_s - last_user_ts_ms / 1000.0) <= hours * 3600


# --- parsing ----------------------------------------------------------------
@dataclass
class Incoming:
    psid: str
    mid: str
    text: str
    ts_ms: float


def parse_events(payload: dict) -> list[Incoming]:
    """Extract customer text messages and postbacks. Ignores echoes, delivery/read receipts and non-text."""
    out: list[Incoming] = []
    if payload.get("object") != "page":
        return out
    for entry in payload.get("entry", []):
        for ev in entry.get("messaging", []):
            sender = (ev.get("sender") or {}).get("id")
            if not sender:
                continue
            ts = ev.get("timestamp") or time.time() * 1000
            msg = ev.get("message")
            if msg:
                if msg.get("is_echo"):
                    continue
                text = msg.get("text") or (msg.get("quick_reply") or {}).get("payload")
                if text:
                    out.append(Incoming(sender, msg.get("mid", ""), text, ts))
                continue
            pb = ev.get("postback")
            if pb:
                text = pb.get("title") or pb.get("payload")
                if text:
                    out.append(Incoming(sender, pb.get("mid") or f"pb:{sender}:{ts}", text, ts))
            # delivery / read / reaction events fall through and are ignored
    return out


HUMAN_ECHO_APP_IDS = {"", "None", "263902037430900"}   # Page Inbox / Business Suite replies carry no app or this id


def parse_human_echoes(payload: dict) -> list[str]:
    """PSIDs of customers the owner just replied to by hand (echo from Page Inbox, not from our own app)."""
    out: list[str] = []
    if payload.get("object") != "page":
        return out
    for entry in payload.get("entry", []):
        for ev in entry.get("messaging", []):
            msg = ev.get("message") or {}
            if msg.get("is_echo") and str(msg.get("app_id") or "") in HUMAN_ECHO_APP_IDS:
                rid = (ev.get("recipient") or {}).get("id")
                if rid:
                    out.append(rid)
    return out


def split_text(text: str, limit: int = MAX_TEXT) -> list[str]:
    text = text.strip()
    parts = []
    while len(text) > limit:
        cut = text.rfind(" ", 0, limit)
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        parts.append(text)
    return parts


# --- Send API ---------------------------------------------------------------
class Messenger:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.client = client or httpx.AsyncClient(timeout=15)
        self.sent: list[tuple[str, str]] = []   # kept for dry-run/tests

    @property
    def base(self) -> str:
        return f"https://graph.facebook.com/{self.s.graph_version}"

    async def _post(self, body: dict) -> bool:
        if not self.s.send_enabled:
            log.info("[DRY-RUN] Send API <- %s", body)
            return True
        r = await self.client.post(f"{self.base}/me/messages", json=body,
                                   headers={"Authorization": f"Bearer {self.s.page_access_token}"})
        if r.status_code >= 400:
            log.error("Send API error %s: %s", r.status_code, r.text[:300])
            return False
        return True

    async def action(self, psid: str, action: str) -> None:
        """action: mark_seen | typing_on | typing_off"""
        try:
            await self._post({"recipient": {"id": psid}, "sender_action": action})
        except httpx.HTTPError as e:
            log.warning("sender_action failed: %s", e)

    async def send_text(self, psid: str, text: str) -> bool:
        """Reply inside the standard window (messaging_type RESPONSE)."""
        ok = True
        for part in split_text(text):
            try:
                ok = await self._post({"recipient": {"id": psid}, "messaging_type": "RESPONSE",
                                       "message": {"text": part}}) and ok
            except httpx.HTTPError as e:
                log.error("Send API request failed: %s", e)
                ok = False
            self.sent.append((psid, part))
        return ok

    # --- owner notification --------------------------------------------------
    async def notify_owner(self, text: str) -> None:
        log.warning("ESCALATION >> %s", text)   # always
        s = self.s
        if s.owner_psid:
            try:
                await self._post({"recipient": {"id": s.owner_psid}, "messaging_type": "RESPONSE",
                                  "message": {"text": text[:MAX_TEXT]}})
            except httpx.HTTPError as e:
                log.error("owner PSID notify failed: %s", e)
        if s.owner_webhook_url:
            try:
                await self.client.post(s.owner_webhook_url, json={"text": text})
            except httpx.HTTPError as e:
                log.error("owner webhook notify failed: %s", e)
        if s.owner_email and s.smtp_host:
            await asyncio.to_thread(self._email, text)

    def _email(self, text: str) -> None:
        try:
            msg = EmailMessage()
            msg["Subject"] = "Messenger bot: customer needs you"
            msg["From"] = self.s.smtp_user or self.s.owner_email
            msg["To"] = self.s.owner_email
            msg.set_content(text)
            with smtplib.SMTP(self.s.smtp_host, self.s.smtp_port, timeout=15) as smtp:
                smtp.starttls()
                if self.s.smtp_user:
                    smtp.login(self.s.smtp_user, self.s.smtp_password)
                smtp.send_message(msg)
        except Exception as e:  # noqa: BLE001 - notification must never crash the bot
            log.error("owner email failed: %s", e)
