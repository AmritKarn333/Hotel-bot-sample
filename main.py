import hashlib
import hmac
import json
import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

import config
import db
import flow
import sheets
import whatsapp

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
    if not mid or not phone:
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
