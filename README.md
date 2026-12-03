# Messenger auto-reply bot (business use, your own Facebook Page)

A customer-support auto-reply bot for **your own business Facebook Page**, built on Meta's **official Messenger Platform**
(webhooks + Send API). It reads each customer's emotion, keeps a natural multi-turn conversation, follows **your** rules in
`guidelines.yaml` strictly, and hands over to you when it should. No app-store publishing; one Page, one owner.

```
Messenger ──webhook──▶ FastAPI /webhook (signature check, dedupe, 200 fast)
                         └─ background task ─▶ Brain
                              1 safety (distress) + owner keywords → escalate
                              2 LLM: emotion / intensity / intent / language / on-topic (JSON)
                              3 escalation rules (emotion thresholds, intents, low confidence)
                              4 off-topic / do-not-answer → fallback reply
                              5 draft: safety + facts + FAQ + language + persona + owner voice + adaptive format
                              6 self-check (guidelines, safety, character) + deterministic safety net
                         ◀─ Send API reply  (+ owner alert on escalation: log, optional PSID/webhook/email)
```

## Files
`app/` main · messenger · brain · guidelines · persona · safety · reply_format · lang · memory · admin · config ·
`guidelines.yaml` (your rulebook) · `presets/` (witty_buddy, warm_friend, tough_coach, flirty_friend) ·
`owner_voice/` (samples.txt, voice_profile.yaml, learn_voice.py) · `reply_format.txt` · `simulate.py` · `tests/`

## Setup (about 10 steps)

1. **Create a Meta developer app** at <https://developers.facebook.com/apps> → *Create app* → use case *Other* → app type **Business**. Note the **App ID** and, under *App settings → Basic*, the **App secret** (`APP_SECRET`).
2. **Add the Messenger product** (*Add product → Messenger → Set up*). Under *Messenger API settings → Generate access tokens*, **connect your Facebook Page** (you must be an admin). Approve the `pages_messaging` permission when asked.
3. **Get a Page access token.** Click *Generate token* for the Page (works for development). For a token that doesn't expire, create a **System User** in *Business settings → System users*, assign the Page and the app, and generate a token with `pages_messaging` + `pages_show_list`; or exchange a user token for a long-lived one and then request the Page token. Put it in `PAGE_ACCESS_TOKEN`.
4. **Configure the project:** `python3.11 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`, then `cp .env.example .env` and fill `APP_SECRET`, `VERIFY_TOKEN` (any random string), `PAGE_ACCESS_TOKEN`, `LLM_*` (any OpenAI-compatible API: OpenAI, xAI…), and `ADMIN_TOKEN`.
5. **Edit `guidelines.yaml`** (business facts, tone, topics, escalation, FAQs, persona). Try it locally first: `python simulate.py --mock` (no key) or `python simulate.py` (real LLM).
6. **Run and expose it:** `uvicorn app.main:app --port 8000`, then `ngrok http 8000` for a quick test, or deploy to Render/Fly (start command `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, add your env vars, and mount a disk for `DB_PATH`).
7. **Set the webhook:** *Messenger API settings → Configure webhooks* → callback URL `https://YOUR-HOST/webhook`, verify token = your `VERIFY_TOKEN`. Meta calls `GET /webhook` and the bot answers the challenge.
8. **Subscribe to fields** `messages` and `messaging_postbacks` (optionally `message_echoes` so the bot steps back when you reply by hand). Make sure the **Page is subscribed to the app**: *Add subscriptions* next to your Page in the dashboard, or  
   `curl -X POST "https://graph.facebook.com/v26.0/PAGE_ID/subscribed_apps" -d "subscribed_fields=messages,messaging_postbacks,message_echoes" -d "access_token=PAGE_TOKEN"`
9. **Test with a role-holder account** (admin/developer/tester on the app or Page): message the Page from that Facebook account. **App Review is not required** while only people with a role on the app or Page use it, which covers your own Page and staff.
10. **Go live for customers.** Switch the app to *Live* mode and mark the Page's Messenger automation as **hybrid**. **Important:** with Standard Access, Meta only delivers messages from people who have a role on the app/Page (admin, developer, tester). To let ordinary customers message the bot you normally need **Advanced Access for `pages_messaging`** (Business Verification + App Review, with a short screencast of your own use case). Rules change, so check Meta's current docs. Until then the bot is fully usable for you and your staff.

**Only needed for the public (and for other people's Pages):** Advanced Access, Business Verification and App Review. Own-Page testing by role-holders needs none of them.


## Deploy to Render (free tier)

This is the right way to try the **web dashboard** on your iPhone. The included `Dockerfile` and `render.yaml` blueprint start a free web service in **demo mode** (mock replies, no real Messenger sends).

**Free-tier limits (read these first)**
* The service **sleeps after about 15 minutes** with no traffic.
* The first request after a sleep is a **cold start of about 50 seconds**. If Safari shows a loading page or an error, wait about 50 seconds and refresh.
* There is **no persistent disk** on the free plan, so the SQLite database (sample chats, on/off switch, schedule) **resets every time the service restarts, redeploys, or wakes on a fresh instance**. Use this only for testing.
* To run the bot for real around the clock, switch the service to the **Starter** plan (about $7/month) and add a 1 GB disk for `DB_PATH`.

**How to deploy**
1. Push this repo to GitHub (or use Render's "New Blueprint" on a connected repo).
2. In [Render](https://render.com), create a Blueprint from `render.yaml`, or a new Web Service from the `Dockerfile`, plan **Free**.
3. `DEMO_MODE` is already `true`. Render will generate `ADMIN_TOKEN` and `VERIFY_TOKEN`. You do **not** need `APP_SECRET`, `PAGE_ACCESS_TOKEN`, or `LLM_API_KEY` in demo mode (leave those blank).
4. After the first deploy, open **Environment** in the Render dashboard and copy `ADMIN_TOKEN`.
5. Open `https://YOUR-SERVICE.onrender.com/admin` in Safari on your iPhone (the site root redirects there). Paste the token on the login screen; it is stored in the phone's localStorage until you sign out.
6. Tap **Share → Add to Home Screen**. The page is a small PWA (manifest, apple-touch-icon, standalone display), so it opens like an app.

**How to wake it if it has gone to sleep**
1. Open `https://YOUR-SERVICE.onrender.com/health` or `/admin`.
2. Wait about 50 seconds if the page is slow or errors, then refresh.
3. Sign in again if the sample chats look empty — the free instance often comes back with a blank database.

**Going live later:** set `DEMO_MODE=false`, fill `APP_SECRET`, `PAGE_ACCESS_TOKEN`, `VERIFY_TOKEN`, and `LLM_API_KEY`, add a persistent disk, then point Meta's webhook at `https://YOUR-SERVICE.onrender.com/webhook`.

## Messenger rules the bot follows
* **Official APIs only:** Send API with `messaging_type: RESPONSE`, signature-verified webhooks (`X-Hub-Signature-256` with `APP_SECRET`), message-id dedupe, echoes/receipts ignored.
* **Disclosure is off by default.** Set `disclosure.enabled: true` in `guidelines.yaml` if you want a one-line note at the start of a chat and again after `repeat_after_hours`. When it's off, nothing is inserted. The bot speaks in first person as the owner (`owner.name`, default George Anderson) and does not introduce itself as an assistant or bot. If a customer sincerely asks whether they're talking to a bot, AI or a real person, it answers honestly in first person (e.g. "This is my auto-reply right now, I'll read this myself and get back to you") and then carries on — it never claims to be there in person.
* **Hybrid labelling:** mark the bot as *hybrid* in Page settings; escalation silences the bot on that thread for `hold_hours` and alerts you.
* **24-hour standard messaging window:** the bot only replies to incoming messages, so it is normally always inside it; as a guard it skips sending if the customer's last message is more than 24h old.
* **Costs:** Messenger messaging has no per-message fee. You pay for hosting and the LLM (roughly $0.0003-$0.02 per incoming message depending on model and memory size).

## Escalation and owner alerts
Triggers: your `keywords`, emotions above a threshold (e.g. anger ≥ 7), intents (`human_request`, `complaint`), low model confidence, and built-in distress/self-harm signals. The bot sends the holding message and stays silent for `hold_hours`. You are notified by a **log/console entry** always, plus optional: `OWNER_PSID` (Messenger message to yourself; you must have messaged the Page in the last 24h), `OWNER_WEBHOOK_URL` (JSON `{"text": …}`, works with ntfy/Slack/Zapier), and `OWNER_EMAIL` + `SMTP_*`.

## Persona layer (the Page's brand voice)
`persona.preset` in `guidelines.yaml` picks a ready voice from `presets/`: **witty_buddy**, **warm_friend**, **tough_coach**, **flirty_friend** (PG only). Any key you write under `persona:` overrides the preset: name, backstory, traits, humour/sarcasm/warmth (0-10), emoji, slang and Pidgin levels, rhythm, signature phrases, words to avoid, `emotional_range` (how to react to each detected emotion), `mood` (allowed moods that shift within limits and decay back to default), and `example_exchanges` (few-shot samples). To make your own, copy a preset file and set `persona.preset` to its name. Mood is stored per thread so the voice stays consistent.

**Owner safety always overrides the persona.** Non-editable defaults: never volunteer that this is an auto-reply, but never deny it when sincerely asked, and never claim to be a human; no sexual content, romantic/flirty tones stay light and PG, and **no romance, teasing or funnel pressure at all** toward anyone who seems to be a minor; no harassment, insults or threats ("angry" means firmness, never abuse); distress or self-harm signals stop the persona and escalate with a caring holding message (mentions 112). You can **add** rules under `safety.extra_rules` and `safety.extra_escalation_keywords`, never remove the defaults. A deterministic filter checks every draft in addition to the LLM self-check.

## Owner voice (optional)
Put 20-100 of your real past replies in `owner_voice/samples.txt` (the shipped file is an **EXAMPLE**), then run `python owner_voice/learn_voice.py` (add `--llm` for an LLM-written style summary). It writes `owner_voice/voice_profile.yaml` (set `enabled: false` to switch off). The profile shapes style only; safety and facts win.

## Adaptive conversation format (`reply_format`)
Your format is a **guide delivered progressively**, not a script. Each reply first answers what the customer actually said, in persona and emotion; only when the conversation warrants it does it weave in the **next pending step**. Put your steps in `guidelines.yaml` (or in `reply_format.txt`, which replaces them when it contains steps). Per step: `id`, `goal`, optional `example` wording, optional `advance_when`, and `required`.
* The model returns JSON `{reply, on_format, advanced_step_id}` and judges readiness. Code enforces: **never on the first reply** (`never_on_first_reply`), **deferred when the customer is upset or off-topic**, **at most one new step per reply**, steps in order (a non-required step may be skipped; a required one may not), **completed steps never repeat**. A reply that breaks this is retried once, then the step claim is dropped. `strict_wording: false` lets the bot use its own words.
* Progress (completed steps) is stored per thread in SQLite.
* **Off-format flexibility:** the bot may reply fully off-guide (small talk, a joke, an emotional moment, an unrelated question). Each such reply adds to `off_format_streak`; at `max_off_format_streak` (default 2) the next reply steers naturally back to the pending step (`resume_format: true`), unless safety/escalation applies or the customer is upset/distressed. Any on-format reply resets the counter.

## Languages
`languages.preferred` lists 20 languages: en, ig, pcm, ro, es, pl, da, fr, de, it, pt, ar, ru, zh, ja, uk, hi, ko, tr, nl. Default `en`. The model detects the customer's language and replies in it. `unlisted_policy`: `reply_in_detected` (default: other languages still get an answer in their language) or `fallback_default`. `low_resource: [efi]`: Efik gets only short phrases the bot is sure of, with the facts alongside in another language. Igbo and Nigerian Pidgin are **medium-resource**: expect good everyday replies, double-check prices and terms. Ukrainian vs Russian is fixed by script (і ї є ґ vs ы э ё ъ) so Ukrainian is never answered as Russian. **Romanized Hindi (Hinglish) is detected and answered in the same Latin letters**, native-script Hindi in Devanagari.

## Admin dashboard and JSON API
Disabled until `ADMIN_TOKEN` is set. `/admin` is a small installable PWA (manifest + service worker) that uses the API with your token (stored in the browser):
`GET /api/state` · `POST /api/toggle {"enabled":bool}` · `POST /api/thread/{psid}/pause {"paused":bool,"hours":n}` · `GET|POST /api/settings` (schedule: hours, days, timezone default Africa/Lagos, away message; auto-takeover). All need `Authorization: Bearer ADMIN_TOKEN`. Set `ADMIN_CORS_ORIGIN` to allow one browser/mobile-wrapper origin. When you reply by hand in Page Inbox (needs the `message_echoes` field), auto-takeover pauses that thread. Use HTTPS in production; the token is the only protection.

## WhatsApp (Cloud API) and the dashboard test chat
The same brain (emotion, persona, owner voice, adaptive format, guidelines/safety/escalation, 20 languages, memory) also answers on **WhatsApp** through Meta's official Cloud API. Messenger behaviour is unchanged. The bot switch, schedule/away message and per-chat takeover apply to WhatsApp too. Threads are tagged `messenger` / `whatsapp` / `test` in the Chats list (WhatsApp thread ids look like `wa:<number>`).

**Env vars** (all optional until you use WhatsApp): `WA_ACCESS_TOKEN`, `WA_PHONE_NUMBER_ID`, `WA_VERIFY_TOKEN` (falls back to `VERIFY_TOKEN`). `APP_SECRET` is shared with Messenger and signs both webhooks. Real LLM replies need `LLM_API_KEY` set, `DEMO_MODE=false` and `LLM_MOCK` not `1`; `LLM_BASE_URL` / `LLM_MODEL` default to OpenAI / `gpt-4o-mini` and only need setting for another provider or model. Real WhatsApp sends need `WA_ACCESS_TOKEN` + `WA_PHONE_NUMBER_ID`, `DEMO_MODE=false` and `DRY_RUN` off. `GET /health` reports `whatsapp_configured` and `llm_configured` (booleans only, never secrets).

**Test-number setup (Meta, checked Dec 2026):**
1. developers.facebook.com > your app (a Business-type app is fine). Left menu **Use cases > Add use cases > "Connect with customers through WhatsApp"** (or create a new app and pick that use case). Pick or create a business portfolio.
2. Use cases > Connect on WhatsApp > **Customize > API Setup** (first time: **Start using the API**, then connect or create a Messaging / WhatsApp Business account). Meta creates a free **test number** (US +1 555...). The **Phone number ID** is shown under the test number in the *From* box (it is not the phone number itself). Put it in `WA_PHONE_NUMBER_ID`.
3. Click **Generate access token** and put it in `WA_ACCESS_TOKEN`. This temporary token expires after about 24 hours, so you must regenerate it daily. For lasting use, create a **System User** token in Business Settings > System users (assign your app and WhatsApp account with Full control; permissions `whatsapp_business_messaging`, `whatsapp_business_management`, `business_management`).
4. In the *To* box choose **Manage phone number list**, add your own WhatsApp number with country code, and enter the code WhatsApp sends you. The test number can message **up to 5 verified recipients** only (others fail with error 131030).
5. **Use cases > Customize > Configuration > Webhooks**: Callback URL `https://<your-host>/whatsapp/webhook`, Verify token = your `WA_VERIFY_TOKEN` (or `VERIFY_TOKEN`), **Verify and save**, then subscribe to the **messages** field.
6. Send the sample `hello_world` template to yourself from API Setup (a business-initiated first message must be a template), then **reply from your phone**: that opens the 24-hour customer service window and the bot answers every message you send. Customers who message first can always be answered inside 24 hours; after 24 hours of silence only approved templates can be sent (the bot does not send templates).

The bot ignores delivery/read statuses, replies politely to images/audio/stickers ("please type it out"), de-duplicates Meta retries and returns 200 immediately.

**Test chat** (`/admin` > Test chat): type as a customer, pick a persona (default, romantic, angry, funny, warm), tap Reset to start over. API: `POST /api/test/message {"text":"...","persona":"funny"}` and `POST /api/test/reset` (Bearer `ADMIN_TOKEN`). With no real LLM configured the replies are canned and labelled **MOCK**.

## Run the tests
`pytest -q` (offline; uses a mock LLM). `python simulate.py --mock` chats with the brain locally.

## Limits
Text only (attachments are ignored on Messenger; WhatsApp media gets a polite "please type it" reply); one Page and one WhatsApp number; the WhatsApp test number reaches only 5 verified recipients; the self-check is an LLM judging an LLM, so keep guidelines specific and review logs; emotion/language detection can be wrong on short or mixed messages; "sounds human" never means claiming to be human; the owner PSID alert only works within 24h of your last message to the Page; SQLite suits one small instance.
