"""WAHA personal demo transport. Only direct chats that request the demo participate."""
import hashlib
import hmac
import json
import os
import re
import threading
from urllib.parse import quote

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
        json={"session": "default", "chatId": chat.removeprefix("waha:"), "text": body, "linkPreview": False},
        timeout=15, trust_env=False,
    )
    response.raise_for_status()


def _phone(jid):
    match = re.fullmatch(r"([1-9][0-9]{5,14})(?::[0-9]+)?@(c\.us|s\.whatsapp\.net)", str(jid))
    return match[1] if match else None


def _menu_text(question, options):
    number = _delivery.number
    if not number:
        response = httpx.get(os.environ["WAHA_URL"].rstrip("/") + "/api/sessions/default",
                             headers={"X-Api-Key": os.environ["WAHA_API_KEY"]}, timeout=10, trust_env=False)
        response.raise_for_status()
        number = _phone((response.json().get("me") or {}).get("id"))
    if not number:
        return question + "\n\nReply with a choice:\n" + "\n".join(options)
    lines = [question, "", "Tap a link, then press Send."]
    for label in options:
        lines.extend([label, f"https://wa.me/{number}?text={quote(label, safe='')}"])
    return "\n".join(lines)


def queue_text(chat, body):
    with db.tx() as c:
        c.execute("INSERT INTO waha_outbox(message_id, chat, body) VALUES(?, ?, ?)",
                  (_delivery.message_id, chat, body))


def _flush(message_id):
    with db.tx() as c:
        rows = c.execute("SELECT id, chat, body, poll_choices FROM waha_outbox WHERE message_id=? ORDER BY id",
                         (message_id,)).fetchall()
    for row in rows:
        choices = json.loads(row["poll_choices"]) if row["poll_choices"] else None
        body = _menu_text(row["body"], choices) if choices else row["body"]
        _post(row["chat"], body)
        with db.tx() as c:
            if choices:
                menu = {"options": choices}
                c.execute("INSERT OR REPLACE INTO waha_menus(chat, choices) VALUES(?, ?)",
                          (row["chat"], json.dumps(menu)))
            c.execute("DELETE FROM waha_outbox WHERE id=?", (row["id"],))


def _send(chat, body, choices):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO waha_menus(chat, choices) VALUES(?, ?)",
                  (chat, json.dumps(choices)))
    queue_text(chat, body)


def send_text(chat, body):
    _send(chat, body, [])


def send_list(chat, body, button_label, rows):
    options = {}
    for row in rows:
        label = row["title"]
        if row.get("description"):
            label += " — " + row["description"]
        if row["id"].startswith("cx:"):
            label += " #" + row["id"][3:]
        options[label] = row["id"]
    if len(options) < 2:
        options["Main menu"] = "menu"
    _queue_choices(chat, body, options)


def _queue_choices(chat, body, options):
    with db.tx() as c:
        c.execute("INSERT INTO waha_outbox(message_id, chat, body, poll_choices) VALUES(?,?,?,?)",
                  (_delivery.message_id, chat, body, json.dumps(options)))


def send_buttons(chat, body, buttons):
    send_list(chat, body, "", [{"id": key, "title": title} for key, title in buttons])


def receive(event, handle):
    if event.get("event") != "message" or event.get("session") != "default":
        return
    msg = event.get("payload") or {}
    if not isinstance(msg, dict) or msg.get("fromMe") is not False:
        return
    sender, body, mid = msg.get("from"), msg.get("body", ""), msg.get("id")
    if not isinstance(sender, str) or not re.fullmatch(r"[0-9]+@(c\.us|lid|s\.whatsapp\.net)", sender):
        return
    if not isinstance(body, str) or not isinstance(mid, str) or not mid:
        return
    chat = "waha:" + sender
    body = body.strip()
    _delivery.number = _phone((event.get("me") or {}).get("id")) or _phone(msg.get("to"))
    with _lock:
        with db.tx() as c:
            menu = c.execute("SELECT choices FROM waha_menus WHERE chat=? AND updated_at > datetime('now','-1 day')",
                             (chat,)).fetchone()
            start = body.casefold() == "hotel demo"
            if not start and not menu:
                return
            message_id = "waha:" + mid
            fresh = c.execute("INSERT OR IGNORE INTO seen_messages(id) VALUES(?)", (message_id,)).rowcount
        if fresh:
            _delivery.message_id = message_id
            if start:
                handle(chat, "text", "start")
            else:
                choices = json.loads(menu["choices"])
                options = choices.get("options", {}) if isinstance(choices, dict) else {}
                choice = next((value for label, value in options.items() if label.casefold() == body.casefold()), None)
                if choice:
                    handle(chat, "reply", choice)
                elif isinstance(choices, list) and choices and re.fullmatch(r"[0-9]{1,4}", body) and 1 <= int(body) <= len(choices):
                    handle(chat, "reply", choices[int(body) - 1])
                else:
                    handle(chat, "text", body)
        _flush(message_id)
