"""Conversation state machine.

Steps: HOTEL -> DATE -> PERIOD -> START -> END -> NAME -> CONFIRM
The guest picks the hotel and date, then a time-of-day block (keeps every list under
WhatsApp's 10-row limit), then "from" and "to" hours, then gives a name and confirms.
"""
import hashlib
import json
import secrets
import time
import logging
import re
from datetime import date, timedelta

import booking
import config
import db
import sheets
import telegram
import whatsapp
import waha


def _sender(phone):
    if phone.startswith('waha:'):
        return waha
    return telegram if phone.startswith('tg:') else whatsapp

log = logging.getLogger("flow")

PERIODS = [(0, 6, "Night"), (6, 12, "Morning"), (12, 18, "Afternoon"), (18, 24, "Evening")]
GREETINGS = {"hi", "hii", "hello", "hey", "menu", "start", "namaste", "hlo"}
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


# ---------- formatting / parsing ----------
def hr(h: int) -> str:
    if h > 24:
        return hr(h % 24) + f" (+{h // 24}d)"
    if h == 24:
        return "12 AM (+1d)"
    return f"{(h % 12) or 12} {'AM' if h < 12 else 'PM'}"


def fmt_date(d: date) -> str:
    return d.strftime("%a, %d %b %Y")


def parse_date(text: str, today: date) -> date | None:
    t = text.strip().lower()
    if t == "today":
        return today
    if t in ("tomorrow", "tmrw", "tom"):
        return today + timedelta(days=1)

    day = mon = yr = None
    m = re.fullmatch(r"(\d{1,2})[/\-. ](\d{1,2})(?:[/\-. ](\d{2,4}))?", t)
    if m:
        day, mon, yr = int(m[1]), int(m[2]), m[3]
    else:
        m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?[\s\-/]*([a-z]{3,9})\.?(?:[\s,\-/]*(\d{2,4}))?", t)
        if m and m[2][:3] in MONTHS:
            day, mon, yr = int(m[1]), MONTHS[m[2][:3]], m[3]
        else:
            m = re.fullmatch(r"([a-z]{3,9})\.?\s*(\d{1,2})(?:st|nd|rd|th)?(?:[\s,]+(\d{2,4}))?", t)
            if m and m[1][:3] in MONTHS:
                day, mon, yr = int(m[2]), MONTHS[m[1][:3]], m[3]
    if day is None:
        return None
    try:
        if yr:
            y = int(yr)
            return date(y + 2000 if y < 100 else y, mon, day)
        d = date(today.year, mon, day)
        return d if d >= today else date(today.year + 1, mon, day)
    except ValueError:
        return None


# ---------- session storage ----------
def _get(phone):
    with db.tx() as c:
        r = c.execute("SELECT step, data FROM sessions WHERE phone=?", (phone,)).fetchone()
    return (r["step"], json.loads(r["data"])) if r else (None, {})


def _set(phone, step, data):
    with db.tx() as c:
        c.execute(
            "INSERT INTO sessions(phone, step, data, updated_at) VALUES(?,?,?,datetime('now')) "
            "ON CONFLICT(phone) DO UPDATE SET step=excluded.step, data=excluded.data, "
            "updated_at=excluded.updated_at",
            (phone, step, json.dumps(data)),
        )


def _clear(phone):
    with db.tx() as c:
        c.execute("DELETE FROM sessions WHERE phone=?", (phone,))


# ---------- availability context ----------
def _hour_counts(c, hotel_id, day):
    counts, rooms = booking.occupancy(c, hotel_id, day)
    for extra_day in booking.occupied_dates(day, 23 + config.MAX_HOURS)[1:]:
        if extra_day <= config.window_end():
            counts.extend(booking.occupancy(c, hotel_id, extra_day)[0])
    earliest = config.now().hour + 1 if day == config.today() else 0
    return counts, rooms, earliest


def _context(data):
    day = date.fromisoformat(data["date"])
    with db.tx() as c:
        return day, *_hour_counts(c, data["hotel_id"], day)


def calendar_slots(c, hotel_id, day):
    if not config.today() <= day <= config.window_end():
        return {}
    counts, rooms, earliest = _hour_counts(c, hotel_id, day)
    return {start: booking.valid_ends(counts, rooms, start)
            for start in booking.valid_starts(counts, rooms, earliest)}


NAME_PROMPT = "Almost done! What name should the booking be under?"


# ---------- prompts ----------
def ask(phone, step, data, note=""):
    pre = f"{note}\n\n" if note else ""

    if step == "HOTEL":
        with db.tx() as c:
            hotels = booking.get_hotels(c)
        rows = [{"id": f"h:{h['id']}", "title": h["name"]} for h in hotels]
        _sender(phone).send_list(phone, pre + "Which hotel would you like to book?", "Choose hotel", rows)

    elif step == "DATE":
        if data.get("date_mode") == "type":
            return _sender(phone).send_text(phone, pre + "Type a date, for example tomorrow or 25/12.")
        if data.get("date_mode") != "calendar":
            return _sender(phone).send_buttons(phone, pre + "How would you like to choose your check-in date?",
                                              [("date_mode:type", "Type a date"), ("date_mode:calendar", "Browse calendar")])
        if phone.startswith("waha:") and config.CALENDAR_URL:
            token = secrets.token_urlsafe(32)
            data["calendar_key"] = hashlib.sha256(token.encode()).hexdigest()
            data["calendar_expires"] = int(time.time()) + 1800
            _set(phone, step, data)
            return waha.send_text(phone, pre + "Choose your check-in and checkout dates and times here (valid for 30 minutes):\n"
                                  + config.CALENDAR_URL + "#" + token + "\nOr type a date in this chat.")
        today = config.today()
        last = config.window_end()
        first = max(today, min(last, date.fromisoformat(data.get("calendar", today.isoformat()))))
        days = [first + timedelta(days=i) for i in range(min(7, (last-first).days + 1))]
        rows = [{"id": "date:" + day.isoformat(), "title": fmt_date(day)} for day in days]
        if first > today:
            rows.append({"id": "week:" + max(today, first-timedelta(days=7)).isoformat(), "title": "Previous week"})
        if days[-1] < last:
            rows.append({"id": "week:" + (days[-1]+timedelta(days=1)).isoformat(), "title": "Next week"})
        _sender(phone).send_list(phone, pre + "Choose your check-in date", "Open calendar", rows)

    elif step == "PERIOD":
        d, counts, n, min_h = _context(data)
        starts = booking.valid_starts(counts, n, min_h)
        if not starts:
            data.pop("date", None)
            _set(phone, "DATE", data)
            return ask(phone, "DATE", data, pre + f"Sorry, {data['hotel_name']} has no free slots on that date. Please pick another date.")
        rows = []
        for i, (a, b, name) in enumerate(PERIODS):
            free = [h for h in starts if a <= h < b]
            if free:
                rows.append({"id": f"p:{i}", "title": f"{name} {hr(a)}-{hr(b)}"[:24],
                             "description": f"{len(free)} start time(s) available"})
        _sender(phone).send_list(
            phone, pre + f"{data['hotel_name']}, {fmt_date(d)}\nWhen does your booking START?",
            "Choose time of day", rows)

    elif step == "START":
        d, counts, n, min_h = _context(data)
        a, b, _ = PERIODS[data["period"]]
        starts = [h for h in booking.valid_starts(counts, n, min_h) if a <= h < b]
        if not starts:
            _set(phone, "PERIOD", data)
            return ask(phone, "PERIOD", data, pre + "No free start times in that block.")
        rows = [{"id": f"s:{h}", "title": hr(h)} for h in starts]
        _sender(phone).send_list(phone, pre + "Pick your START time (check-in):", "Choose start", rows)

    elif step == "END":
        d, counts, n, min_h = _context(data)
        ends = booking.valid_ends(counts, n, data["start"])
        if not ends:
            _set(phone, "START", data)
            return ask(phone, "START", data, pre + "That start time just filled up.")
        rows = [{"id": f"e:{e}", "title": hr(e),
                 "description": f"{e - data['start']} hour(s) total"} for e in ends]
        _sender(phone).send_list(
            phone, pre + f"Starting {hr(data['start'])}. Pick your END time (check-out):",
            "Choose end", rows)

    elif step == "NAME":
        _sender(phone).send_text(phone, pre + NAME_PROMPT)

    elif step == "CONFIRM":
        d = date.fromisoformat(data["date"])
        s, e = data["start"], data["end"]
        _sender(phone).send_buttons(
            phone,
            pre + "Please confirm your booking:\n\n"
                  f"Hotel: {data['hotel_name']}\n"
                  f"Date: {fmt_date(d)}\n"
                  f"Time: {hr(s)} to {hr(e)} ({e - s} hour{'s' if e - s != 1 else ''})\n"
                  f"Name: {data['name']}",
            [("ok", "Yes, confirm"), ("menu", "No, cancel")],
        )


def show_menu(phone):
    _sender(phone).send_buttons(
        phone, "Hello! 👋 How can I help you today?",
        [("book", "Book a slot"), ("mine", "My bookings")],
    )


def start_booking(phone):
    _set(phone, "HOTEL", {})
    ask(phone, "HOTEL", {})


# ---------- cancellation ----------
def show_mine(phone):
    with db.tx() as c:
        rows = booking.upcoming_for(c, phone, config.today())
    if not rows:
        _sender(phone).send_buttons(phone, "You have no upcoming bookings.", [("book", "Book a slot")])
        return
    items = []
    for b in rows:
        d = date.fromisoformat(b["date"])
        items.append({
            "id": f"cx:{b['id']}",
            "title": f"{d.strftime('%d %b')} {hr(b['start_hour'])}-{hr(b['end_hour'])}",
            "description": b["hotel_name"],
        })
    _sender(phone).send_list(phone, "Your upcoming bookings. Tap one to cancel it:", "My bookings", items)


def confirm_cancel(phone, booking_id):
    with db.tx() as c:
        b = c.execute(
            "SELECT b.*, h.name AS hotel_name FROM bookings b JOIN hotels h ON h.id=b.hotel_id "
            "WHERE b.id=? AND b.phone=? AND b.status='confirmed'", (booking_id, phone),
        ).fetchone()
    if not b:
        return _sender(phone).send_text(phone, "I couldn't find that booking (maybe it's already cancelled).")
    d = date.fromisoformat(b["date"])
    _sender(phone).send_buttons(
        phone,
        f"Cancel this booking?\n\n{b['hotel_name']}\n{fmt_date(d)}, {hr(b['start_hour'])} to {hr(b['end_hour'])}",
        [(f"cxyes:{booking_id}", "Yes, cancel"), ("menu", "Keep it")],
    )


def do_cancel(phone, booking_id):
    b = booking.cancel_booking(booking_id, phone)
    if not b:
        return _sender(phone).send_text(phone, "I couldn't find that booking (maybe it's already cancelled).")
    d = date.fromisoformat(b["date"])
    _sender(phone).send_text(phone, f"Your booking on {fmt_date(d)} ({hr(b['start_hour'])} to {hr(b['end_hour'])}) is cancelled.")
    _alert_owner(phone,
        f"Booking CANCELLED #{b['id']}\n{b['hotel_name']}, Room {b['room_number']}\n"
        f"{fmt_date(d)}, {hr(b['start_hour'])} to {hr(b['end_hour'])}\n{b['guest_name']} ({b['phone']})")
    sheets.sync_async(b["hotel_id"], booking.occupied_dates(d, b["end_hour"]))


def _alert_owner(phone, text):
    if phone.startswith('tg:'):
        if config.TELEGRAM_OWNER_CHAT_ID:
            telegram.send_text('tg:' + config.TELEGRAM_OWNER_CHAT_ID, text)
    elif phone.startswith('waha:'):
        if config.OWNER_PHONE:
            waha.queue_text(config.OWNER_PHONE + '@c.us', text)
    elif config.OWNER_PHONE:
        whatsapp.send_text(config.OWNER_PHONE, text)


# ---------- finishing a booking ----------
def finalize(phone, data):
    d = date.fromisoformat(data["date"])
    s, e = data["start"], data["end"]
    res = booking.create_booking(data["hotel_id"], d, s, e, data["name"], phone)
    if res is None:
        data.pop("date", None)
        _set(phone, "DATE", data)
        return ask(phone, "DATE", data, "Sorry, that slot was just taken by someone else. Please choose another date.")

    _clear(phone)
    _sender(phone).send_text(
        phone,
        f"✅ Booked! Booking #{res['id']}\n\n{data['hotel_name']}\n{fmt_date(d)}\n"
        f"{hr(s)} to {hr(e)}\nName: {data['name']}\n\n"
        "To cancel, send *cancel* any time.",
    )
    msg = (f"New booking #{res['id']}\n{data['hotel_name']}, Room {res['room_number']}\n"
           f"{fmt_date(d)}, {hr(s)} to {hr(e)}\n{data['name']} ({phone})")
    for m in res["moved"]:
        msg += (f"\n\nNote: booking #{m['id']} ({m['guest']}, {m['phone']}) was moved from "
                f"room {m['from_room']} to room {m['to_room']} to fit this booking.")
    _alert_owner(phone, msg)
    sheets.sync_async(data["hotel_id"], res["dates"])


# ---------- main entry ----------
def handle(phone: str, kind: str, value: str):
    """kind: 'text' for typed messages, 'reply' for list/button taps (value = the id)."""
    v = (value or "").strip()
    low = v.lower()
    step, data = _get(phone)

    try:
        if kind == "reply":
            if v == "menu":
                _clear(phone)
                return show_menu(phone)
            if v == "book":
                return start_booking(phone)
            if v == "mine":
                _clear(phone)
                return show_mine(phone)
            if v.startswith("cxyes:"):
                return do_cancel(phone, int(v[6:]))
            if v.startswith("cx:"):
                return confirm_cancel(phone, int(v[3:]))
        else:
            if low in GREETINGS:
                _clear(phone)
                return show_menu(phone)
            if low in ("cancel", "stop", "exit", "abort"):
                if step:
                    _clear(phone)
                    _sender(phone).send_text(phone, "No problem, I've stopped that booking.")
                    return show_menu(phone)
                return show_mine(phone)
            if low in ("my bookings", "bookings", "mine"):
                _clear(phone)
                return show_mine(phone)
            if low == "book":
                return start_booking(phone)
    except ValueError:
        return show_menu(phone)

    if not step:
        return show_menu(phone)

    if step == "HOTEL" and kind == "reply" and v.startswith("h:"):
        with db.tx() as c:
            h = booking.get_hotel(c, int(v[2:]))
        if h:
            data.update(hotel_id=h["id"], hotel_name=h["name"])
            _set(phone, "DATE", data)
            return ask(phone, "DATE", data)

    elif step == "DATE":
        if kind == "reply" and v in ("date_mode:type", "date_mode:calendar"):
            data["date_mode"] = v.split(":")[1]
            _set(phone, step, data)
            return ask(phone, step, data)
        if kind == "reply" and v.startswith("week:"):
            data["date_mode"] = "calendar"
            try:
                page = date.fromisoformat(v[5:])
            except ValueError:
                return ask(phone, step, data)
            data["calendar"] = page.isoformat()
            _set(phone, step, data)
            return ask(phone, step, data)
        if kind == "reply" and v.startswith("date:"):
            try:
                d = date.fromisoformat(v[5:])
            except ValueError:
                d = None
        else:
            d = parse_date(v, config.today())
        if d is None:
            return ask(phone, "DATE", data, "Sorry, I couldn't read that date.")
        if d < config.today():
            return ask(phone, "DATE", data, "That date has already passed.")
        if d > config.window_end():
            return ask(phone, "DATE", data, "That date is too far ahead.")
        data["date"] = d.isoformat()
        _set(phone, "PERIOD", data)
        return ask(phone, "PERIOD", data)

    elif step == "PERIOD" and kind == "reply" and v.startswith("p:"):
        data["period"] = int(v[2:])
        _set(phone, "START", data)
        return ask(phone, "START", data)

    elif step == "START" and kind == "reply" and v.startswith("s:"):
        h = int(v[2:])
        d, counts, n, min_h = _context(data)
        if h in booking.valid_starts(counts, n, min_h):
            data["start"] = h
            _set(phone, "END", data)
            return ask(phone, "END", data)
        return ask(phone, "START", data, "That time is no longer available.")

    elif step == "END" and kind == "reply" and v.startswith("e:"):
        e = int(v[2:])
        d, counts, n, min_h = _context(data)
        if e in booking.valid_ends(counts, n, data["start"]):
            data["end"] = e
            _set(phone, "NAME", data)
            return ask(phone, "NAME", data)
        return ask(phone, "END", data, "That end time is no longer available.")

    elif step == "NAME" and kind == "text":
        if len(v) < 2:
            return ask(phone, "NAME", data, "Please type your name.")
        data["name"] = v[:60]
        _set(phone, "CONFIRM", data)
        return ask(phone, "CONFIRM", data)

    elif step == "CONFIRM" and kind == "reply" and v == "ok":
        return finalize(phone, data)

    return ask(phone, step, data, "Sorry, I didn't get that. Please use the options below.")
