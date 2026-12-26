"""WAHA personal demo transport. Only direct chats that request the demo participate."""
import base64
import logging
from pathlib import Path
import hashlib
import hmac
import json
import os
import re
import threading
import time

import httpx

import db

_lock = threading.Lock()
_delivery = threading.local()


def valid_signature(raw, signature):
    key = os.getenv("WAHA_WEBHOOK_SECRET", "")
    if not key:
        return False
    expected = hmac.new(key.encode(), raw, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def _post(chat, body):
    response = httpx.post(
        os.environ["WAHA_URL"].rstrip("/") + "/api/sendText",
        headers={"X-Api-Key": os.environ["WAHA_API_KEY"]},
        json={"session": "default", "chatId": chat.removeprefix("waha:"), "text": body},
        timeout=15, trust_env=False,
    )
    response.raise_for_status()


ROOM_IMAGES = {"Hotel One": "hotel-one.jpg", "Hotel Two": "hotel-two.jpg", "Hotel Three": "hotel-three.jpg"}


def _post_image(chat, caption, filename):
    content = (Path(__file__).parent / "images" / filename).read_bytes()
    response = httpx.post(
        os.environ["WAHA_URL"].rstrip("/") + "/api/sendImage",
        headers={"X-Api-Key": os.environ["WAHA_API_KEY"]},
        json={"session": "default", "chatId": chat.removeprefix("waha:"), "caption": caption,
              "file": {"filename": filename, "mimetype": "image/jpeg",
                       "data": base64.b64encode(content).decode("ascii")}},
        timeout=20, trust_env=False,
    )
    response.raise_for_status()


def _queue_menu(c, message_id, chat, body, rows):
    for row in rows:
        if row["id"].startswith("h:") and row["title"] in ROOM_IMAGES:
            caption = row["title"] + " · " + row["description"]
            c.execute("INSERT INTO waha_outbox(message_id,chat,body,image) VALUES(?,?,?,?)",
                      (message_id, chat, caption, ROOM_IMAGES[row["title"]]))
    message, choices = numbered_menu(body, rows)
    logo = "logo.jpg" if choices == ["book", "mine"] else None
    c.execute("INSERT OR REPLACE INTO waha_menus(chat, choices, prompt) VALUES(?,?,?)",
              (chat, json.dumps(choices), json.dumps({"body": body, "rows": rows})))
    c.execute("INSERT INTO waha_outbox(message_id,chat,body,image) VALUES(?,?,?,?)",
              (message_id, chat, message, logo))


def queue_text(chat, body):
    with db.tx() as c:
        c.execute("INSERT INTO waha_outbox(message_id, chat, body) VALUES(?, ?, ?)",
                  (_delivery.message_id, chat, body))


def _flush(message_id):
    with db.tx() as c:
        rows = c.execute("SELECT id, chat, body, poll_choices, image FROM waha_outbox WHERE message_id=? ORDER BY id",
                         (message_id,)).fetchall()
    for row in rows:
        body = row["body"]
        if row["poll_choices"]:
            options = json.loads(row["poll_choices"])
            body += "\n\n" + "\n".join(f"{i}. {label}" for i, label in enumerate(options, 1))
            with db.tx() as c:
                c.execute("INSERT OR REPLACE INTO waha_menus(chat, choices) VALUES(?,?)",
                          (row["chat"], json.dumps(list(options.values()))))
        if row["image"]:
            try:
                _post_image(row["chat"], body, row["image"])
            except (httpx.HTTPError, OSError):
                logging.getLogger(__name__).warning("Could not send %s", row["image"])
                if row["image"] == "logo.jpg":
                    _post(row["chat"], body)
        else:
            _post(row["chat"], body)
        with db.tx() as c:
            c.execute("DELETE FROM waha_outbox WHERE id=?", (row["id"],))


def send_text(chat, body):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO waha_menus(chat, choices, prompt) VALUES(?, '[]', ?)",
                  (chat, json.dumps({"body": body})))
        c.execute("INSERT INTO waha_outbox(message_id,chat,body) VALUES(?,?,?)",
                  (_delivery.message_id, chat, body))


def repeat_prompt(chat):
    with db.tx() as c:
        row = c.execute("SELECT prompt FROM waha_menus WHERE chat=?", (chat,)).fetchone()
        if not row or not row["prompt"]:
            return False
        prompt = json.loads(row["prompt"])
        if "rows" in prompt:
            _queue_menu(c, _delivery.message_id, chat, prompt["body"], prompt["rows"])
        else:
            c.execute("INSERT INTO waha_outbox(message_id,chat,body) VALUES(?,?,?)",
                      (_delivery.message_id, chat, prompt["body"]))
    return True


def numbered_menu(body, rows):
    lines = [body, ""]
    for i, row in enumerate(rows, 1):
        detail = row.get("description")
        label = row["title"] + (f" — {detail}" if detail else "")
        lines.append(f"{i}. {label}")
    lines.append("Reply with the option number.")
    return "\n".join(lines), [row["id"] for row in rows]


def send_list(chat, body, button_label, rows):
    with db.tx() as c:
        _queue_menu(c, _delivery.message_id, chat, body, rows)


def send_buttons(chat, body, buttons):
    send_list(chat, body, "", [{"id": key, "title": title} for key, title in buttons])


def _account_number(jid):
    match = re.fullmatch(r"([1-9][0-9]{5,14})(?::[0-9]+)?@(c\.us|s\.whatsapp\.net)", str(jid))
    return match[1] if match else None


def return_chat_url():
    with db.tx() as c:
        number = db.get_meta(c, "waha_account_number")
    if not number:
        try:
            response = httpx.get(os.environ["WAHA_URL"].rstrip("/") + "/api/sessions/default",
                                 headers={"X-Api-Key": os.environ["WAHA_API_KEY"]}, timeout=3, trust_env=False)
            response.raise_for_status()
            number = _account_number((response.json().get("me") or {}).get("id"))
        except (httpx.HTTPError, ValueError, KeyError):
            return None
    return f"https://wa.me/{number}" if number else None


def receive(event, handle):
    if event.get("event") != "message" or event.get("session") != "default":
        return
    msg = event.get("payload") or {}
    if not isinstance(msg, dict) or msg.get("fromMe") is not False:
        return
    sender, body, mid = msg.get("from"), msg.get("body"), msg.get("id")
    if not isinstance(sender, str) or not re.fullmatch(r"[0-9]+@(c\.us|lid|s\.whatsapp\.net)", sender):
        return
    if not isinstance(body, str) or msg.get("hasMedia"):
        body = ""
    if not isinstance(mid, str) or not mid:
        return
    chat = "waha:" + sender
    body = body.strip()
    with _lock:
        with db.tx() as c:
            menu = c.execute("SELECT choices FROM waha_menus WHERE chat=? AND updated_at > datetime('now','-1 day')",
                             (chat,)).fetchone()
            start = body.casefold() in {"hi", "hotel demo"}
            if not start and not menu:
                return
            number = _account_number((event.get("me") or {}).get("id")) or _account_number(msg.get("to"))
            if number and number != db.get_meta(c, "waha_account_number"):
                db.set_meta(c, "waha_account_number", number)
            message_id = "waha:" + mid
            fresh = c.execute("INSERT OR IGNORE INTO seen_messages(id) VALUES(?)", (message_id,)).rowcount
        if fresh:
            _delivery.message_id = message_id
            if start:
                handle(chat, "text", "start")
            else:
                choices = json.loads(menu["choices"])
                if isinstance(choices, dict):
                    # A guest can still have the last menu from the previous UI.
                    action = next((v for k, v in choices.get("options", {}).items()
                                   if k.casefold() == body.casefold()), None)
                    if action:
                        handle(chat, "reply", action)
                    else:
                        handle(chat, "text", body)
                elif choices and re.fullmatch(r"[0-9]{1,4}", body) and 1 <= int(body) <= len(choices):
                    handle(chat, "reply", choices[int(body) - 1])
                else:
                    handle(chat, "text", body)
        _flush(message_id)

def calendar_session(c, token):
    key = hashlib.sha256(token.encode()).hexdigest()
    return c.execute(
        """SELECT phone, data FROM sessions WHERE step='DATE' AND phone LIKE 'waha:%'
           AND json_extract(data, '$.calendar_key')=?
           AND json_extract(data, '$.calendar_expires')>=?
           AND json_extract(data, '$.date_mode')='calendar'""", (key, int(time.time()))).fetchone()


def submit_calendar_stay(token, day, start, end, hotel_options, prompt):
    message_id = "calendar:" + hashlib.sha256(token.encode()).hexdigest()
    with _lock:
        with db.tx() as c:
            row = calendar_session(c, token)
            if row:
                data = json.loads(row["data"])
                hotels = hotel_options(c, day, start, end)
                if not hotels:
                    return "unavailable"
                data.update(date=day.isoformat(), start=start, end=end)
                data.pop("calendar_key", None)
                c.execute("UPDATE sessions SET step='HOTEL',data=?,updated_at=datetime('now') WHERE phone=?",
                          (json.dumps(data), row["phone"]))
                _queue_menu(c, message_id, row["phone"], prompt, hotels)
            elif not c.execute("SELECT 1 FROM waha_outbox WHERE message_id=?", (message_id,)).fetchone():
                return "expired"
        _flush(message_id)
    return "ok"
