# Hotel Booking Bot (WhatsApp)

Guests book a hotel room for a time range ("from 9 AM to 12 PM") over WhatsApp.
The bot checks availability by room count, assigns the room by best-fit, and mirrors everything to Google Sheets for the owner.

## How it works
- **SQLite is the source of truth.** Google Sheets is a live display, updated in the background.
- **Availability** = for every hour requested, bookings overlapping that hour < number of rooms.
- **Room choice** = best-fit (tightest gap). If no single room is free but counts allow it, that day is repacked and the owner is told which booking moved rooms.
- **Double-booking is prevented** by a lock plus a database transaction (tested with 8 simultaneous requests).
- Booking window: this whole month plus the next 11 months. Max booking length: `MAX_HOURS` (default 8).

## Guest flow
hi -> Book a slot -> hotel -> date (typed: `25 Dec`, `25/12`, `tomorrow`) -> time of day -> start hour -> end hour -> name -> confirm.
Guests can send `cancel` or tap "My bookings" to cancel.

## Setup
1. `pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill it in.
3. Edit the hotel names and room counts in `seed.py` (default 4, 7 and 9 rooms), then run `python seed.py`.
4. Run the tests: `python test_flow.py`
5. Start: `uvicorn main:app --port 8000`
6. Local testing: `ngrok http 8000`, then in Meta dashboard > WhatsApp > Configuration set
   - Callback URL: `https://<ngrok-url>/webhook`
   - Verify token: the `VERIFY_TOKEN` from your `.env`
   - Subscribe to the `messages` field.

With no `WA_TOKEN` set, outgoing messages are only logged (dry run).

## Meta (WhatsApp Cloud API)
- Create an app at developers.facebook.com (type: Business), add WhatsApp.
- Copy the temporary token and Phone Number ID into `.env`. For production, create a permanent token via a System User.
- The free test number can only message numbers you add as recipients.
- The owner alert is a free-form message, so it only arrives if the owner messaged the bot in the last 24 hours. For reliable alerts, add a template message later (also needed for day-before reminders).

## Google Sheets (optional)
1. Google Cloud: create a project, enable the Google Sheets API, create a service account, download its JSON key.
2. Create a Google Sheet and share it (Editor) with the service account's email.
3. Put the sheet ID in `SHEET_ID` and the key path in `GOOGLE_CREDS_FILE` (or the JSON itself in `GOOGLE_CREDS_JSON`).
4. Run `python seed.py`. It creates one "<Hotel> - Occupancy" tab per hotel (rows = dates, columns = hours, cells like `3/7` or `FULL`) and a "Bookings" tab.

The sheet is display-only: edits made in it do not flow back into the bot.

## Deploy (Railway / Render)
- Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Add a persistent volume and point `DB_PATH` to it (otherwise bookings are lost on redeploy).
- Run a single instance only (the locking is per-process).
- Run `python seed.py` once after the first deploy.
- Set the webhook URL in Meta to `https://<your-app>/webhook`.

## Files
| File | Purpose |
|---|---|
| `main.py` | FastAPI webhook, de-duplication, daily housekeeping |
| `flow.py` | Conversation state machine |
| `booking.py` | Availability, best-fit allocation, repack, cancel |
| `db.py` | SQLite schema and locked transactions |
| `whatsapp.py` | Sends text, buttons and list messages |
| `sheets.py` | Google Sheets mirror and rolling 12-month rows |
| `seed.py` | Creates hotels, rooms and sheet tabs |
| `test_flow.py` | Tests for allocation, concurrency and a full chat |

## Not included yet
Day-before reminders (needs an approved message template), voice/image messages, multi-day stays, and two-way sheet sync.
