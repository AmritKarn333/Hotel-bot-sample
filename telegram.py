"""Telegram Bot API transport for private booking chats."""
import json
import logging
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import config


def _post(method, payload):
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/{method}"
    request = Request(url, data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except (HTTPError, URLError, TimeoutError) as exc:
        # The request URL contains the token.
        logging.getLogger(__name__).error("Telegram %s failed (%s)", method, getattr(exc, "code", type(exc).__name__))


def send_text(to, body):
    _post("sendMessage", {"chat_id": to.removeprefix("tg:"), "text": body[:4096]})


def send_buttons(to, body, buttons):
    keyboard = [[{"text": title, "callback_data": key}] for key, title in buttons]
    _post("sendMessage", {"chat_id": to.removeprefix("tg:"), "text": body[:4096],
                          "reply_markup": {"inline_keyboard": keyboard}})


def send_list(to, body, button_label, rows):
    send_buttons(to, body, [(row["id"], " — ".join(filter(None, (row["title"], row.get("description"))))) for row in rows])


def answer_callback(callback_id):
    _post("answerCallbackQuery", {"callback_query_id": callback_id})


def register_webhook():
    if not all((config.TELEGRAM_WEBHOOK_URL, config.TELEGRAM_WEBHOOK_SECRET, config.TELEGRAM_BOT_TOKEN)):
        return
    result = _post("setWebhook", {
        "url": config.TELEGRAM_WEBHOOK_URL,
        "secret_token": config.TELEGRAM_WEBHOOK_SECRET,
        "allowed_updates": ["message", "callback_query"],
        "max_connections": 1,
    })
    if result and result.get("ok"):
        logging.getLogger(__name__).info("Telegram webhook registered")
    else:
        logging.getLogger(__name__).error("Telegram webhook registration failed")
