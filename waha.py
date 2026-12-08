"""WAHA personal demo transport. Only direct chats that request the demo participate."""
import hashlib
import hmac
import json
import os
import re
import threading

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
        rows = c.execute("SELECT id, chat, body FROM waha_outbox WHERE message_id=? ORDER BY id",
                         (message_id,)).fetchall()
    for row in rows:
        _post(row["chat"], row["body"])
        with db.tx() as c:
            c.execute("DELETE FROM waha_outbox WHERE id=?", (row["id"],))


def _send(chat, body, choices):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO waha_menus(chat, choices) VALUES(?, ?)",
                  (chat, json.dumps(choices)))
    queue_text(chat, body)


def send_text(chat, body):
    _send(chat, body, [])


def send_list(chat, body, button_label, rows):
    lines = [body, ""]
    for i, row in enumerate(rows, 1):
        detail = row.get("description")
        label = row["title"] + (f" — {detail}" if detail else "")
        lines.append(f"{i}. {label}")
    lines.append("Reply with the option number.")
    _send(chat, "\n".join(lines), [row["id"] for row in rows])


def send_buttons(chat, body, buttons):
    send_list(chat, body, "", [{"id": key, "title": title} for key, title in buttons])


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
            message_id = "waha:" + mid
            fresh = c.execute("INSERT OR IGNORE INTO seen_messages(id) VALUES(?)", (message_id,)).rowcount
        if fresh:
            _delivery.message_id = message_id
            if start:
                handle(chat, "text", "start")
            else:
                choices = json.loads(menu["choices"])
                if choices and re.fullmatch(r"[0-9]{1,4}", body) and 1 <= int(body) <= len(choices):
                    handle(chat, "reply", choices[int(body) - 1])
                else:
                    handle(chat, "text", body)
        _flush(message_id)
