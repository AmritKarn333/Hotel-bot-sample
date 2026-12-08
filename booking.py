"""Availability + room allocation.

Availability is a COUNT check: a request for hours [s, e) is possible iff, for every
hour in it, fewer bookings than rooms overlap that hour. For identical rooms this never
falsely rejects a request.

The actual room is chosen by BEST-FIT: among rooms free for the whole interval, pick the
one where the leftover free gaps before/after the booking are smallest. This packs bookings
tightly and keeps whole rooms free for long stays.

If counts say "yes" but no single room is free for the whole interval (fragmentation),
we repack that day's bookings (interval-graph colouring, which is always feasible when the
count check passes) and report any guests whose room number changed.
"""
from datetime import date, timedelta

import config
import db

OPEN, CLOSE = 0, 24


# ---------- reads ----------
def get_hotels(c):
    return c.execute("SELECT * FROM hotels ORDER BY id").fetchall()


def get_hotel(c, hotel_id):
    return c.execute("SELECT * FROM hotels WHERE id=?", (hotel_id,)).fetchone()


def rooms_of(c, hotel_id):
    return c.execute(
        "SELECT id, number FROM rooms WHERE hotel_id=? ORDER BY number", (hotel_id,)
    ).fetchall()


def bookings_on(c, hotel_id, d: date):
    rows = c.execute(
        """SELECT b.*, r.number AS room_number FROM bookings b JOIN rooms r ON r.id=b.room_id
           WHERE b.hotel_id=? AND b.status='confirmed' AND b.date<=?
           AND date(b.date, '+' || ((b.end_hour-1)/24) || ' days')>=?
           ORDER BY r.number, b.start_hour""", (hotel_id, d.isoformat(), d.isoformat())
    )
    result = []
    for row in rows:
        offset = (date.fromisoformat(row["date"]) - d).days * 24
        result.append(dict(row, start_hour=max(0, offset + row["start_hour"]),
                           end_hour=min(24, offset + row["end_hour"])))
    return result


def occupied_dates(d, end):
    return [d + timedelta(days=i) for i in range((end - 1) // 24 + 1)]


def counts_from(bks):
    counts = [0] * 24
    for b in bks:
        for h in range(b["start_hour"], b["end_hour"]):
            counts[h] += 1
    return counts


def occupancy(c, hotel_id, d: date):
    """Returns (booked_count_per_hour[24], room_count)."""
    n = len(rooms_of(c, hotel_id))
    return counts_from(bookings_on(c, hotel_id, d)), n


def valid_starts(counts, n, min_hour=0):
    return [h for h in range(min_hour, 24) if counts[h] < n]


def valid_ends(counts, n, start, max_hours=None):
    """Possible (exclusive) end hours for a booking starting at `start`."""
    max_hours = max_hours or config.MAX_HOURS
    ends = []
    for h in range(start, min(start + max_hours, len(counts))):
        if counts[h] >= n:
            break
        ends.append(h + 1)
    return ends


# ---------- allocation ----------
def _overlaps(b, s, e):
    return b["start_hour"] < e and s < b["end_hour"]


def best_fit_room(rooms, bks, s, e):
    """Room (row) free for all of [s, e) with the tightest surrounding gaps, or None."""
    best, best_key = None, None
    for r in rooms:
        mine = [b for b in bks if b["room_id"] == r["id"]]
        if any(_overlaps(b, s, e) for b in mine):
            continue
        prev_end = max([b["end_hour"] for b in mine if b["end_hour"] <= s], default=OPEN)
        next_start = min([b["start_hour"] for b in mine if b["start_hour"] >= e], default=max(CLOSE, e))
        key = ((s - prev_end) + (next_start - e), r["number"])
        if best_key is None or key < best_key:
            best, best_key = r, key
    return best


def _repack(rooms, bks, s, e):
    """Re-assign all bookings of the day (plus the new one) to rooms.
    Returns {booking_id_or_'new': room_row}. Feasible whenever the count check passes."""
    items = [{"key": b["id"], "s": b["start_hour"], "e": b["end_hour"]} for b in bks]
    items.append({"key": "new", "s": s, "e": e})
    items.sort(key=lambda x: (x["s"], x["e"]))
    free_at = {r["id"]: min(OPEN, items[0]["s"]) for r in rooms}
    assign = {}
    for it in items:
        for r in rooms:  # rooms already ordered by number
            if free_at[r["id"]] <= it["s"]:
                assign[it["key"]] = r
                free_at[r["id"]] = it["e"]
                break
        else:
            return None
    return assign


# ---------- writes ----------
def create_booking(hotel_id, d: date, s, e, guest_name, phone, hourly_rate=None):
    """Returns {"id", "room_number", "moved": [...]} or None if the slot is not available."""
    if not (0 <= s < 24 and s < e) or e - s > config.MAX_HOURS:
        return None
    with db.tx() as c:
        rooms = rooms_of(c, hotel_id)
        dates = occupied_dates(d, e)
        if dates[-1] > config.window_end():
            return None
        counts = [count for day in dates for count in counts_from(bookings_on(c, hotel_id, day))]
        if not rooms or any(counts[h] >= len(rooms) for h in range(s, e)):
            return None

        # Expand the repack window to include whole reservations crossing either boundary.
        first, last = d, dates[-1]
        while True:
            rows = c.execute(
                """SELECT * FROM bookings WHERE hotel_id=? AND status='confirmed' AND date<=?
                   AND date(date, '+' || ((end_hour-1)/24) || ' days')>=?""",
                (hotel_id, last.isoformat(), first.isoformat())).fetchall()
            bks = []
            bounds = [first, last]
            for row in rows:
                day = date.fromisoformat(row["date"])
                offset = (day - d).days * 24
                bounds.extend([day, day + timedelta(days=(row["end_hour"] - 1) // 24)])
                bks.append(dict(row, start_hour=offset + row["start_hour"], end_hour=offset + row["end_hour"]))
            if first == min(bounds) and last == max(bounds):
                break
            first, last = min(bounds), max(bounds)
        dirty_dates = set(dates)
        moved = []
        room = best_fit_room(rooms, bks, s, e)
        if room is None:
            assign = _repack(rooms, bks, s, e)
            if assign is None:  # should be impossible, but never double-book
                return None
            numbers = {r["id"]: r["number"] for r in rooms}
            for b in bks:
                new_room = assign[b["id"]]
                if new_room["id"] != b["room_id"]:
                    c.execute("UPDATE bookings SET room_id=? WHERE id=?", (new_room["id"], b["id"]))
                    dirty_dates.update(d + timedelta(days=i) for i in range(b["start_hour"] // 24, (b["end_hour"] - 1) // 24 + 1))
                    moved.append({
                        "id": b["id"], "guest": b["guest_name"], "phone": b["phone"],
                        "from_room": numbers[b["room_id"]], "to_room": new_room["number"],
                    })
            room = assign["new"]

        cur = c.execute(
            "INSERT INTO bookings(hotel_id, room_id, date, start_hour, end_hour, guest_name, phone, hourly_rate) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (hotel_id, room["id"], d.isoformat(), s, e, guest_name, phone, hourly_rate),
        )
        return {"id": cur.lastrowid, "room_number": room["number"], "moved": moved, "dates": sorted(dirty_dates)}


def cancel_booking(booking_id, phone):
    """Cancels a confirmed booking owned by `phone`. Returns the booking dict or None."""
    with db.tx() as c:
        row = c.execute(
            "SELECT b.*, h.name AS hotel_name, r.number AS room_number FROM bookings b "
            "JOIN hotels h ON h.id=b.hotel_id JOIN rooms r ON r.id=b.room_id "
            "WHERE b.id=? AND b.phone=? AND b.status='confirmed'",
            (booking_id, phone),
        ).fetchone()
        if not row:
            return None
        c.execute("UPDATE bookings SET status='cancelled' WHERE id=?", (booking_id,))
        return dict(row)


def upcoming_for(c, phone, today: date, limit=10):
    return c.execute(
        "SELECT b.*, h.name AS hotel_name FROM bookings b JOIN hotels h ON h.id=b.hotel_id "
        "WHERE b.phone=? AND b.status='confirmed' AND date(b.date, '+' || ((b.end_hour-1)/24) || ' days')>=? "
        "ORDER BY b.date, b.start_hour LIMIT ?",
        (phone, today.isoformat(), limit),
    ).fetchall()
