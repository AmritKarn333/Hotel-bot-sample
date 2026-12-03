"""Thin client for the WhatsApp Cloud API. With no WA_TOKEN set it just logs (dry run)."""
import logging

import httpx

import config

log = logging.getLogger("whatsapp")


def _post(payload: dict) -> None:
    if not config.WA_TOKEN or not config.WA_PHONE_ID:
        log.info("DRY RUN -> %s", payload)
        return
    url = f"https://graph.facebook.com/{config.WA_API_VERSION}/{config.WA_PHONE_ID}/messages"
    try:
        r = httpx.post(
            url, json=payload, timeout=15,
            headers={"Authorization": f"Bearer {config.WA_TOKEN}"},
        )
        if r.status_code >= 300:
            log.error("WhatsApp send failed %s: %s", r.status_code, r.text)
    except httpx.HTTPError as exc:
        log.error("WhatsApp send error: %s", exc)


def _base(to: str) -> dict:
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to}


def send_text(to: str, body: str) -> None:
    _post({**_base(to), "type": "text", "text": {"body": body[:4096]}})


def send_buttons(to: str, body: str, buttons: list[tuple[str, str]]) -> None:
    """buttons: [(id, title)], max 3, title max 20 chars."""
    _post({
        **_base(to), "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body[:1024]},
            "action": {"buttons": [
                {"type": "reply", "reply": {"id": i, "title": t[:20]}} for i, t in buttons[:3]
            ]},
        },
    })


def send_list(to: str, body: str, button_label: str, rows: list[dict], section: str = "Options") -> None:
    """rows: [{"id", "title", "description"?}], max 10 rows, title max 24 chars."""
    clean = []
    for r in rows[:10]:
        row = {"id": r["id"], "title": r["title"][:24]}
        if r.get("description"):
            row["description"] = r["description"][:72]
        clean.append(row)
    _post({
        **_base(to), "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": body[:1024]},
            "action": {"button": button_label[:20], "sections": [{"title": section[:24], "rows": clean}]},
        },
    })
