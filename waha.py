"""WAHA personal demo transport. Only direct chats that request the demo participate."""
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


def queue_text(chat, body):
    with db.tx() as c:
        c.execute("INSERT INTO waha_outbox(message_id, chat, body) VALUES(?, ?, ?)",
                  (_delivery.message_id, chat, body))


def _flush(message_id):
    with db.tx() as c:
        rows = c.execute("SELECT id, chat, body, poll_choices FROM waha_outbox WHERE message_id=? ORDER BY id",
                         (message_id,)).fetchall()
    for row in rows:
        body = row["body"]
        if row["poll_choices"]:
            options = json.loads(row["poll_choices"])
            body += "\n\n" + "\n".join(f"{i}. {label}" for i, label in enumerate(options, 1))
            with db.tx() as c:
                c.execute("INSERT OR REPLACE INTO waha_menus(chat, choices) VALUES(?,?)",
                          (row["chat"], json.dumps(list(options.values()))))
        _post(row["chat"], body)
        with db.tx() as c:
            c.execute("DELETE FROM waha_outbox WHERE id=?", (row["id"],))


def _send(chat, body, choices):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO waha_menus(chat, choices) VALUES(?, ?)",
                  (chat, json.dumps(choices)))
    queue_text(chat, body)


def send_text(chat, body):
    _send(chat, body, [])


def numbered_menu(body, rows):
    lines = [body, ""]
    for i, row in enumerate(rows, 1):
        detail = row.get("description")
        label = row["title"] + (f" — {detail}" if detail else "")
        lines.append(f"{i}. {label}")
    lines.append("Reply with the option number.")
    return "\n".join(lines), [row["id"] for row in rows]


def send_list(chat, body, button_label, rows):
    _send(chat, *numbered_menu(body, rows))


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
    if not isinstance(body, str) or not isinstance(mid, str) or not mid:
        return
    chat = "waha:" + sender
    body = body.strip()
    with _lock:
        with db.tx() as c:
            menu = c.execute("SELECT choices FROM waha_menus WHERE chat=? AND updated_at > datetime('now','-1 day')",
                             (chat,)).fetchone()
            start = body.casefold() == "hotel demo"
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
                message, choices = numbered_menu(prompt, hotels)
                data.update(date=day.isoformat(), start=start, end=end)
                data.pop("calendar_key", None)
                c.execute("UPDATE sessions SET step='HOTEL',data=?,updated_at=datetime('now') WHERE phone=?",
                          (json.dumps(data), row["phone"]))
                c.execute("INSERT OR REPLACE INTO waha_menus(chat,choices) VALUES(?, ?)", (row["phone"], json.dumps(choices)))
                c.execute("INSERT INTO waha_outbox(message_id,chat,body) VALUES(?,?,?)",
                          (message_id, row["phone"], message))
            elif not c.execute("SELECT 1 FROM waha_outbox WHERE message_id=?", (message_id,)).fetchone():
                return "expired"
        _flush(message_id)
    return "ok"
