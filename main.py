import hashlib
import hmac
import json
import logging
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
import re

from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

import config
import db
import flow
import sheets
import telegram
import whatsapp
import waha
from starlette.concurrency import run_in_threadpool

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")

scheduler = BackgroundScheduler(timezone=config.TZ)


def _daily_jobs():
    try:
        sheets.ensure_rows()  # keeps the 12-month window rolling forward
    except Exception:
        log.exception("ensure_rows failed")
    with db.tx() as c:
        c.execute("DELETE FROM seen_messages WHERE ts < datetime('now', '-3 days')")
        c.execute("DELETE FROM sessions WHERE updated_at < datetime('now', '-1 days')")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    telegram.register_webhook()
    scheduler.add_job(_daily_jobs, "cron", hour=3, minute=0)
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/webhook")
def verify(
    mode: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    challenge: str = Query("", alias="hub.challenge"),
):
    """Meta calls this once when you save the webhook URL in the dashboard."""
    if mode == "subscribe" and hmac.compare_digest(token, config.VERIFY_TOKEN):
        return PlainTextResponse(challenge)
    raise HTTPException(status_code=403, detail="Verification failed")


def _signature_ok(raw: bytes, header: str | None) -> bool:
    if not config.APP_SECRET:
        return True  # signature check disabled
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(config.APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


def _process(payload: dict) -> None:
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []) or []:
                try:
                    _handle_message(msg)
                except Exception:
                    log.exception("Failed handling message %s", msg.get("id"))


def _handle_message(msg: dict) -> None:
    mid, phone = msg.get("id"), msg.get("from")
    if not mid or not isinstance(phone, str) or not phone.isdigit():
        return
    with db.tx() as c:  # Meta retries deliveries; process each message once
        cur = c.execute("INSERT OR IGNORE INTO seen_messages(id) VALUES(?)", (mid,))
        if cur.rowcount == 0:
            return

    mtype = msg.get("type")
    if mtype == "text":
        flow.handle(phone, "text", msg["text"]["body"])
    elif mtype == "interactive":
        inter = msg["interactive"]
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        flow.handle(phone, "reply", reply.get("id", ""))
    else:  # image, voice note, sticker, ...
        whatsapp.send_text(phone, "Sorry, I can only read text and button taps. Send *hi* to start.")


@app.post("/webhook")
async def incoming(request: Request, background: BackgroundTasks):
    raw = await request.body()
    if not _signature_ok(raw, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=403, detail="Bad signature")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Bad JSON")
    background.add_task(_process, payload)  # reply 200 to Meta immediately
    return {"status": "ok"}


@app.post("/telegram/webhook")
def telegram_incoming(update: dict, request: Request):
    secret = config.TELEGRAM_WEBHOOK_SECRET
    if not secret or not config.TELEGRAM_BOT_TOKEN:
        raise HTTPException(503, "Telegram is not configured")
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(secret.encode(), supplied.encode()):
        raise HTTPException(403, "Bad webhook secret")
    callback = update.get("callback_query") or {}
    message = callback.get("message") or update.get("message") or {}
    chat = message.get("chat", {})
    if chat.get("type") != "private" or not isinstance(chat.get("id"), int):
        return {"ok": True}
    update_id = update.get("update_id")
    if not isinstance(update_id, int):
        raise HTTPException(400, "Missing update ID")
    with db.tx() as c:
        inserted = c.execute("INSERT OR IGNORE INTO seen_messages(id) VALUES(?)", (f"tg:{update_id}",))
        if not inserted.rowcount:
            return {"ok": True}
    guest = f"tg:{chat['id']}"
    if callback:
        telegram.answer_callback(callback["id"])
        if isinstance(callback.get("data"), str):
            flow.handle(guest, "reply", callback["data"])
    elif isinstance(message.get("text"), str):
        value = message["text"]
        flow.handle(guest, "text", "start" if value.split()[:1] == ["/start"] else value)
    else:
        telegram.send_text(guest, "Send /start to open the booking menu.")
    return {"ok": True}


@app.post("/waha/webhook")
async def waha_incoming(request: Request):
    raw = await request.body()
    if not waha.valid_signature(raw, request.headers.get("X-Webhook-Hmac", "")):
        raise HTTPException(403, "Bad webhook signature")
    try:
        event = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "Invalid JSON")
    if not isinstance(event, dict):
        raise HTTPException(400, "Invalid event")
    await run_in_threadpool(waha.receive, event, flow.handle)
    return {"ok": True}

class CalendarDay(BaseModel):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    day: date


class CalendarSelection(CalendarDay):
    start: int = Field(ge=0, le=23)
    checkout: date
    end: int = Field(ge=0, le=23)


@app.get("/calendar", response_class=HTMLResponse)
def calendar_page():
    template = Path(__file__).with_name("calendar.html").read_text(encoding="utf8")
    return HTMLResponse(template.replace("{{min}}", config.today().isoformat())
                        .replace("{{max}}", config.window_end().isoformat()),
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "X-Frame-Options": "DENY"})


@app.post("/calendar/options")
def calendar_options(request: CalendarDay):
    with db.tx() as c:
        session = waha.calendar_session(c, request.token)
        if not session:
            raise HTTPException(410, "Expired link")
        slots = flow.calendar_slots(c, json.loads(session["data"])["hotel_id"], request.day)
    return {start: [{"day": request.day + timedelta(days=end // 24), "hour": end % 24}
                    for end in ends] for start, ends in slots.items() if ends}


@app.post("/calendar/select")
def calendar_select(selection: CalendarSelection):
    end = (selection.checkout - selection.day).days * 24 + selection.end
    result = waha.submit_calendar_stay(selection.token, selection.day, selection.start, end,
                                       flow.calendar_slots, flow.NAME_PROMPT)
    if result == "expired":
        raise HTTPException(410, "Expired link")
    if result == "unavailable":
        raise HTTPException(409, "That time is unavailable")
    return {"ok": True, "chat_url": waha.return_chat_url()}
