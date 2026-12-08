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


def _post(chat, body, choices=None):
    path = "/api/sendPoll" if choices else "/api/sendText"
    payload = {"poll": {"name": body, "multipleAnswers": False, "options": list(choices)}} if choices else {"text": body}
    response = httpx.post(
        os.environ["WAHA_URL"].rstrip("/") + path,
        headers={"X-Api-Key": os.environ["WAHA_API_KEY"]},
        json={"session": "default", "chatId": chat.removeprefix("waha:"), **payload},
        timeout=15, trust_env=False,
    )
    response.raise_for_status()
    if choices:
        return response.json()["id"]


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
        poll_id = _post(row["chat"], row["body"], choices)
        with db.tx() as c:
            if choices:
                menu = {"poll": poll_id, "question": row["body"], "options": choices}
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
    _queue_poll(chat, body, options)


def _queue_poll(chat, body, options):
    with db.tx() as c:
        c.execute("INSERT INTO waha_outbox(message_id, chat, body, poll_choices) VALUES(?,?,?,?)",
                  (_delivery.message_id, chat, body, json.dumps(options)))


def send_buttons(chat, body, buttons):
    send_list(chat, body, "", [{"id": key, "title": title} for key, title in buttons])


def receive(event, handle):
    event_type = event.get("event")
    if event_type not in {"message", "poll.vote", "poll.vote.failed"} or event.get("session") != "default":
        return
    msg = event.get("payload") or {}
    is_vote = event_type != "message"
    poll = {}
    if is_vote and isinstance(msg, dict):
        poll, msg = msg.get("poll") or {}, msg.get("vote") or {}
        if poll.get("fromMe") is not True:
            return
    if not isinstance(msg, dict) or msg.get("fromMe") is not False:
        return
    sender, body, mid = msg.get("from"), msg.get("body", ""), msg.get("id")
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
            start = not is_vote and body.casefold() == "hotel demo"
            if not start and not menu:
                return
            message_id = "waha:" + mid
            fresh = c.execute("INSERT OR IGNORE INTO seen_messages(id) VALUES(?)", (message_id,)).rowcount
        if fresh:
            _delivery.message_id = message_id
            if is_vote:
                saved = json.loads(menu["choices"])
                if isinstance(saved, dict) and saved.get("poll") == poll.get("id"):
                    selected = msg.get("selectedOptions") or []
                    if event_type == "poll.vote.failed":
                        _queue_poll(chat, saved["question"], saved["options"])
                    elif len(selected) == 1 and selected[0] in saved["options"]:
                        handle(chat, "reply", saved["options"][selected[0]])
            elif start:
                handle(chat, "text", "start")
            else:
                choices = json.loads(menu["choices"])
                if isinstance(choices, list) and choices and re.fullmatch(r"[0-9]{1,4}", body) and 1 <= int(body) <= len(choices):
                    handle(chat, "reply", choices[int(body) - 1])
                else:
                    handle(chat, "text", body)
        _flush(message_id)
