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


def calendar_slots(c, day):
    if not config.today() <= day <= config.window_end():
        return {}
    longest = {}
    for hotel in booking.get_hotels(c):
        if hotel["name"] not in config.HOURLY_RATES:
            continue
        counts, rooms, earliest = _hour_counts(c, hotel["id"], day)
        for start in booking.valid_starts(counts, rooms, earliest):
            ends = booking.valid_ends(counts, rooms, start)
            if len(ends) > len(longest.get(start, [])):
                longest[start] = ends
    return longest


def hotel_options(c, day, start, end):
    if not config.today() <= day <= config.window_end() or not 0 <= start < 24 or not 0 < end-start <= config.MAX_HOURS:
        return []
    rows = []
    for hotel in booking.get_hotels(c):
        rate = config.HOURLY_RATES.get(hotel["name"])
        if rate is None:
            continue
        counts, rooms, earliest = _hour_counts(c, hotel["id"], day)
        if start >= earliest and end in booking.valid_ends(counts, rooms, start):
            rows.append({"id": f"h:{hotel['id']}", "title": hotel["name"],
                         "description": f"₹{rate}/hour · ₹{rate * (end-start):,} total"})
    return rows


def draft_slots(data):
    with db.tx() as c:
        return calendar_slots(c, date.fromisoformat(data["date"]))


def stay_summary(data):
    day = date.fromisoformat(data["date"])
    start, end = data["start"], data["end"]
    checkout = day + timedelta(days=end // 24)
    return (f"Check-in: {fmt_date(day)}, {hr(start)}\n"
            f"Checkout: {fmt_date(checkout)}, {hr(end % 24)}")


def bill(data):
    rate = data.get("hourly_rate", config.HOURLY_RATES.get(data["hotel_name"]))
    hours = data["end"] - data["start"]
    return f"Bill: {hours} hours × ₹{rate}/hour = ₹{hours * rate:,}"


HOTEL_PROMPT = "Which available hotel would you like?"
NAME_PROMPT = "Almost done! What name should the booking be under?"


# ---------- prompts ----------
def ask(phone, step, data, note=""):
    pre = f"{note}\n\n" if note else ""

    if step == "HOTEL":
        if not all(key in data for key in ("date", "start", "end")):
            return start_booking(phone)
        with db.tx() as c:
            rows = hotel_options(c, date.fromisoformat(data["date"]), data["start"], data["end"])
        if not rows:
            _set(phone, "DATE", {})
            return ask(phone, "DATE", {}, "No hotel is available for that entire stay. Choose another date.")
        _sender(phone).send_list(phone, pre + HOTEL_PROMPT, "Choose hotel", rows)

    elif step == "DATE":
        if data.get("date_mode") == "type":
            return _sender(phone).send_text(phone, pre + "Type a date, for example tomorrow or 25/12.")
        if phone.startswith("waha:") and config.CALENDAR_URL:
            data["date_mode"] = "calendar"
        if data.get("date_mode") != "calendar":
            return _sender(phone).send_buttons(phone, pre + "How would you like to choose your check-in date?",
                                              [("date_mode:type", "Type a date"), ("date_mode:calendar", "Browse calendar")])
        if phone.startswith("waha:") and config.CALENDAR_URL:
            token = secrets.token_urlsafe(32)
            data["calendar_key"] = hashlib.sha256(token.encode()).hexdigest()
            data["calendar_expires"] = int(time.time()) + 1800
            _set(phone, step, data)
            return waha.send_text(phone, pre + "📅 Please click on this link to enter your date and time.\n"
                                  + config.CALENDAR_URL + "#" + token + "\nThe link expires in 30 minutes. You can also type a date here.")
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
        starts = list(draft_slots(data))
        if not starts:
            data.pop("date", None)
            _set(phone, "DATE", data)
            return ask(phone, "DATE", data, pre + "No hotels have free slots on that date. Please pick another date.")
        rows = []
        for i, (a, b, name) in enumerate(PERIODS):
            free = [h for h in starts if a <= h < b]
            if free:
                rows.append({"id": f"p:{i}", "title": f"{name} {hr(a)}-{hr(b)}"[:24],
                             "description": f"{len(free)} start time(s) available"})
        _sender(phone).send_list(
            phone, pre + f"{fmt_date(date.fromisoformat(data['date']))}\nWhen does your booking START?",
            "Choose time of day", rows)

    elif step == "START":
        a, b, _ = PERIODS[data["period"]]
        starts = [h for h in draft_slots(data) if a <= h < b]
        if not starts:
            _set(phone, "PERIOD", data)
            return ask(phone, "PERIOD", data, pre + "No free start times in that block.")
        rows = [{"id": f"s:{h}", "title": hr(h)} for h in starts]
        _sender(phone).send_list(phone, pre + "Pick your START time (check-in):", "Choose start", rows)

    elif step == "END":
        ends = draft_slots(data).get(data["start"], [])
        if not ends:
            _set(phone, "START", data)
            return ask(phone, "START", data, pre + "That start time just filled up.")
        rows = [{"id": f"e:{e}", "title": hr(e),
                 "description": f"{e - data['start']} hour(s) total"} for e in ends]
        offset = max(0, min(data.get("end_page", 0), (len(rows)-1)//8)) * 8
        page = rows[offset:offset+8]
        if offset:
            page.append({"id": f"page:{offset//8-1}", "title": "Earlier times"})
        if offset+8 < len(rows):
            page.append({"id": f"page:{offset//8+1}", "title": "Later times"})
        _sender(phone).send_list(
            phone, pre + f"Starting {hr(data['start'])}. Pick your END time (check-out):",
            "Choose end", page)

    elif step == "NAME":
        _sender(phone).send_text(phone, pre + NAME_PROMPT)

    elif step == "CONFIRM":
        _sender(phone).send_buttons(
            phone,
            pre + "Please confirm your booking:\n\n"
                  f"Hotel: {data['hotel_name']}\n"
                  f"{stay_summary(data)}\n"
                  f"Name: {data['name']}\n{bill(data)}",
            [("ok", "Yes, confirm"), ("menu", "No, cancel")],
        )


def show_menu(phone):
    _sender(phone).send_buttons(
        phone, "Hello! 👋 How can I help you today?",
        [("book", "Book a slot"), ("mine", "My bookings")],
    )


def start_booking(phone):
    _set(phone, "DATE", {})
    ask(phone, "DATE", {})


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
    res = booking.create_booking(data["hotel_id"], d, s, e, data["name"], phone, data.get("hourly_rate", config.HOURLY_RATES[data["hotel_name"]]))
    if res is None:
        _set(phone, "HOTEL", data)
        return ask(phone, "HOTEL", data, "That hotel just filled up.")

    _clear(phone)
    _sender(phone).send_text(
        phone,
        f"✅ Booked! Booking #{res['id']}\n\n{data['hotel_name']}\n{stay_summary(data)}\n"
        f"Name: {data['name']}\n{bill(data)}\n\n"
        "To cancel, send *cancel* any time.",
    )
    msg = (f"New booking #{res['id']}\n{data['hotel_name']}, Room {res['room_number']}\n"
           f"{fmt_date(d)}, {hr(s)} to {hr(e)}\n{data['name']} ({phone})")
    for m in res["moved"]:
        msg += (f"\n\nNote: booking #{m['id']} ({m['guest']}, {m['phone']}) was moved from "
                f"room {m['from_room']} to room {m['to_room']} to fit this booking.")
    _alert_owner(phone, msg)
    sheets.sync_async(data["hotel_id"], res["dates"])


WRONG_REPLY = "Wrong reply. Please adhere to official options."


def invalid_reply(phone, step, data):
    if phone.startswith("waha:"):
        waha.queue_text(phone, WRONG_REPLY)
        # Recheck inventory and refresh expired calendar links before resending.
        if step == "HOTEL" or (step == "DATE" and data.get("calendar_expires", 0) <= time.time()):
            return ask(phone, step, data)
        if waha.repeat_prompt(phone):
            return
    else:
        _sender(phone).send_text(phone, WRONG_REPLY)
    if step:
        return ask(phone, step, data)
    return show_menu(phone)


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
        return invalid_reply(phone, step, data)

    if not step:
        return invalid_reply(phone, step, data)

    if step == "HOTEL" and kind == "reply" and v.startswith("h:"):
        if not all(key in data for key in ("date", "start", "end")):
            return start_booking(phone)
        with db.tx() as c:
            rows = hotel_options(c, date.fromisoformat(data["date"]), data["start"], data["end"])
        hotel = next((row for row in rows if row["id"] == v), None)
        if hotel:
            data.update(hotel_id=int(v[2:]), hotel_name=hotel["title"], hourly_rate=config.HOURLY_RATES[hotel["title"]])
            _set(phone, "NAME", data)
            return ask(phone, "NAME", data)
        return ask(phone, "HOTEL", data, "That hotel is no longer available.")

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
        if d is None or not config.today() <= d <= config.window_end():
            return invalid_reply(phone, step, data)
        data["date"] = d.isoformat()
        _set(phone, "PERIOD", data)
        return ask(phone, "PERIOD", data)

    elif step == "PERIOD" and kind == "reply" and v.startswith("p:"):
        data["period"] = int(v[2:])
        _set(phone, "START", data)
        return ask(phone, "START", data)

    elif step == "START" and kind == "reply" and v.startswith("s:"):
        h = int(v[2:])
        if h in draft_slots(data):
            data["start"] = h
            _set(phone, "END", data)
            return ask(phone, "END", data)
        return ask(phone, "START", data, "That time is no longer available.")

    elif step == "END" and kind == "reply" and v.startswith("page:") and v[5:].isdigit():
        data["end_page"] = int(v[5:])
        _set(phone, step, data)
        return ask(phone, step, data)

    elif step == "END" and kind == "reply" and v.startswith("e:"):
        e = int(v[2:])
        if e in draft_slots(data).get(data["start"], []):
            data["end"] = e
            _set(phone, "HOTEL", data)
            return ask(phone, "HOTEL", data)
        return ask(phone, "END", data, "That end time is no longer available.")

    elif step == "NAME" and kind == "text":
        if not 2 <= len(v) <= 60 or not any(char.isalpha() for char in v):
            return invalid_reply(phone, step, data)
        data["name"] = v[:60]
        _set(phone, "CONFIRM", data)
        return ask(phone, "CONFIRM", data)

    elif step == "CONFIRM" and kind == "reply" and v == "ok":
        return finalize(phone, data)

    return invalid_reply(phone, step, data)
