# API interaction map

Railway runs two services for the WhatsApp demo. The booking app owns the SQLite file under `/data`. WAHA owns the linked WhatsApp session under `/app/.sessions`. Linking a device is a setup action. Each guest message thereafter follows the sequence below.

```mermaid
sequenceDiagram
    actor Guest
    participant W as WhatsApp / WAHA
    participant A as FastAPI
    participant DB as SQLite
    Guest->>W: hotel demo
    W->>A: POST /waha/webhook with signed event
    A->>A: Verify signature and select a direct chat
    A->>DB: Claim inbound ID, save menu IDs and queue reply
    A->>W: POST /api/sendText with API key
    W-->>A: HTTP success
    A->>DB: Delete delivered outbox row
    A-->>W: HTTP 200
    W-->>Guest: Numbered booking menu
```

## Inbound FastAPI routes

| Route | Caller and authentication | Accepted input and response |
|---|---|---|
| `GET /health` | Health probe, public | Returns `{"ok":true}`. Use the WAHA session status separately to check pairing. |
| `GET /webhook` | Meta subscription setup | Query fields `hub.mode`, `hub.verify_token` and `hub.challenge`. A matching subscribe request echoes the challenge. Mismatch returns 403. |
| `POST /webhook` | Meta, `X-Hub-Signature-256: sha256=<digest>` when APP_SECRET is set | Walks `entry[].changes[].value.messages[]`. Text bodies and interactive reply IDs reach the flow. The HTTP acknowledgment precedes background processing. Malformed JSON returns 400 and a bad signature returns 403. |
| `POST /telegram/webhook` | Telegram, `X-Telegram-Bot-Api-Secret-Token` | Private messages and callback queries are keyed by update ID. Returns 503 for missing configuration, 403 for a bad secret and 400 for a missing integer update ID on an accepted private chat. |
| `POST /waha/webhook` | WAHA, `X-Webhook-Hmac` containing the raw-body HMAC-SHA512 hex digest | Accepts a JSON object. Bad signature returns 403, malformed JSON or a non-object returns 400. Filtered events also receive 200. A 200 alone cannot establish that a guest received a reply. |

### Example WAHA message

```json
{"event":"message","session":"default","payload":{"id":"example-001","from":"12345@lid","fromMe":false,"body":"hotel demo"}}
```

The app stores this guest as `waha:12345@lid`. When replying it strips the prefix and posts `{"session":"default","chatId":"12345@lid","text":"…"}` to WAHA. Subsequent numbers are resolved against the most recent choices for that chat. WAHA also accepts digit-based direct sender IDs ending in `@c.us` or `@s.whatsapp.net`. Outgoing echoes, groups and status messages are ignored.

## Outbound requests and setup calls

| Caller → destination | Operation | Configuration and purpose |
|---|---|---|
| Booking app → WAHA | `POST {WAHA_URL}/api/sendText` | Uses `X-Api-Key` from WAHA_API_KEY. The demo uses Railway private networking for this call. WAHA_WEBHOOK_SECRET on the app matches WHATSAPP_HOOK_HMAC_KEY on the gateway. |
| Pairing client → WAHA | `POST /api/sessions`, `GET /api/sessions/default`, `GET /api/default/auth/qr` | Authenticated gateway operations create/start the default session, read its status and retrieve the current QR. Scan from the hotel's account, then wait for WORKING. Guests message it from another account. |
| Booking app → Meta | `POST https://graph.facebook.com/{WA_API_VERSION}/{WA_PHONE_ID}/messages` | WA_TOKEN supplies bearer authentication. The body selects text, interactive buttons or a list. |
| Booking app → Telegram | `POST https://api.telegram.org/bot<token>/<method>` | Uses setWebhook at startup, sendMessage for replies and answerCallbackQuery for button taps. The actual token belongs in TELEGRAM_BOT_TOKEN. |
| Booking app → Google Sheets | gspread workbook and worksheet reads, creates, clears and updates | SHEET_ID selects the workbook. GOOGLE_CREDS_JSON or GOOGLE_CREDS_FILE authenticates the service account. SQLite supplies the figures and reservations. |

**Delivery and failure boundaries.** Meta and Telegram senders log send failures. WAHA raises on failed sends and retains the pending outbox row. A repeated eligible WAHA event with the same ID can flush pending replies without running the booking flow again. There is no independent outbox worker. A crash between a successful network send and local deletion can repeat a reply. Claiming an inbound ID, changing a draft and queueing a reply use separate transactions.

**Sheets failures have two different effects.** With the Railway start command, a configured Sheets setup failure in `seed.py` prevents Uvicorn from starting. After a booking has committed, a background mirror failure is logged and the SQLite booking survives.

[Detailed function map](03-detailed-function-map.md) · [Project walkthrough](05-project-walkthrough.md)
