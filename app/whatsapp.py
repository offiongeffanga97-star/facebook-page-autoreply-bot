"""WhatsApp Cloud API adapter (official Meta API only): payload parsing and the Send API.

Webhook verification (GET) and X-Hub-Signature-256 checking are identical to Messenger and reuse messenger.py.
Thread ids are namespaced as 'wa:<wa_id>' so they can never collide with Messenger PSIDs.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

from .config import Settings
from .messenger import split_text

log = logging.getLogger("bot.whatsapp")

WA_MAX_TEXT = 3800          # Cloud API text body limit is 4096 chars
NON_TEXT_REPLY = ("Thanks for that! I can only read text messages for now. "
                  "Could you type what you need and I'll help right away?")


@dataclass
class WAIncoming:
    wa_id: str            # sender's WhatsApp number (digits, no +)
    mid: str              # wamid.xxx
    text: str | None      # None for non-text (image, audio, sticker, location...)
    kind: str             # message type from Meta
    ts_ms: float
    name: str = ""

    @property
    def thread(self) -> str:
        return f"wa:{self.wa_id}"


def parse_messages(payload: dict) -> list[WAIncoming]:
    """entry[].changes[].value.messages[]. Statuses (sent/delivered/read) are ignored."""
    out: list[WAIncoming] = []
    if payload.get("object") != "whatsapp_business_account":
        return out
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            names = {}
            for c in value.get("contacts") or []:
                nm = (c.get("profile") or {}).get("name", "")
                names[c.get("wa_id")] = names[c.get("user_id")] = nm
            for m in value.get("messages") or []:        # value.statuses is deliberately never read
                # Meta's username rollout: `from` (phone) can be absent; `from_user_id` (BSUID, e.g. "US.123...") is then the id
                sender = m.get("from") or m.get("from_user_id")
                if not sender:
                    continue
                kind = m.get("type", "")
                text: str | None = None
                if kind == "text":
                    text = (m.get("text") or {}).get("body") or None
                elif kind == "button":                                    # template quick-reply
                    text = (m.get("button") or {}).get("text") or None
                elif kind == "interactive":                               # reply-button / list taps
                    i = m.get("interactive") or {}
                    text = ((i.get("button_reply") or {}).get("title")
                            or (i.get("list_reply") or {}).get("title") or None)
                try:
                    ts_ms = float(m.get("timestamp")) * 1000
                except (TypeError, ValueError):
                    ts_ms = time.time() * 1000
                out.append(WAIncoming(str(sender), m.get("id", ""), text, kind, ts_ms, names.get(sender, "")))
    return out


class WhatsApp:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.client = client or httpx.AsyncClient(timeout=15)
        self.sent: list[tuple[str, str]] = []

    @property
    def url(self) -> str:
        return f"https://graph.facebook.com/{self.s.graph_version}/{self.s.wa_phone_number_id}/messages"

    async def _post(self, body: dict) -> bool:
        if not self.s.wa_send_enabled:
            log.info("[DRY-RUN] WhatsApp Cloud API <- %s", body)
            return True
        r = await self.client.post(self.url, json=body, headers={"Authorization": f"Bearer {self.s.wa_access_token}"})
        if r.status_code >= 400:
            log.error("WhatsApp send error %s: %s", r.status_code, r.text[:300])
            return False
        return True

    async def mark_read(self, message_id: str) -> None:
        if not message_id:
            return
        try:
            await self._post({"messaging_product": "whatsapp", "status": "read", "message_id": message_id})
        except httpx.HTTPError as e:
            log.warning("mark read failed: %s", e)

    async def send_text(self, wa_id: str, text: str) -> bool:
        wa_id = wa_id.removeprefix("wa:")
        to_key = "to" if wa_id.isdigit() else "recipient"       # BSUIDs (country code + '.') go in `recipient`
        ok = True
        for part in split_text(text, WA_MAX_TEXT):
            try:
                ok = await self._post({"messaging_product": "whatsapp", "recipient_type": "individual", to_key: wa_id,
                                       "type": "text", "text": {"preview_url": False, "body": part}}) and ok
            except httpx.HTTPError as e:
                log.error("WhatsApp request failed: %s", e)
                ok = False
            self.sent.append((wa_id, part))
        return ok
