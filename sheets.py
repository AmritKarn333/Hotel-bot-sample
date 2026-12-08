"""Google Sheets mirror for the owner. SQLite is the source of truth; this just displays it.

Per hotel: an "<Hotel> - Occupancy" tab (rows = dates, columns = hours, cells = "3/7" or FULL)
Plus one "Bookings" tab listing every booking. Everything is a no-op if Sheets isn't configured.
"""
import json
import logging
import threading
from datetime import date, timedelta

import config
import db
import booking

log = logging.getLogger("sheets")
_SHEETS_LOCK = threading.Lock()
_wb = None
_ws_cache: dict[str, object] = {}

BOOKINGS_TAB = "Bookings"
HOUR_HEADERS = [f"{h:02d}:00" for h in range(24)]


def enabled() -> bool:
    return bool(config.SHEET_ID and (config.GOOGLE_CREDS_FILE or config.GOOGLE_CREDS_JSON))


def _workbook():
    global _wb
    if _wb is None:
        import gspread
        if config.GOOGLE_CREDS_JSON:
            gc = gspread.service_account_from_dict(json.loads(config.GOOGLE_CREDS_JSON))
        else:
            gc = gspread.service_account(filename=config.GOOGLE_CREDS_FILE)
        _wb = gc.open_by_key(config.SHEET_ID)
    return _wb


def _ws(title: str, create=False, rows=400, cols=26):
    if title in _ws_cache:
        return _ws_cache[title]
    import gspread
    wb = _workbook()
    try:
        ws = wb.worksheet(title)
    except gspread.WorksheetNotFound:
        if not create:
            raise
        ws = wb.add_worksheet(title=title, rows=rows, cols=cols)
    _ws_cache[title] = ws
    return ws


def _occ_title(hotel_name: str) -> str:
    return f"{hotel_name} - Occupancy"[:100]


def _date_label(d: date) -> str:
    return d.strftime("%d-%b-%Y %a")


def _row_index(window_start: date, d: date) -> int:
    return (d - window_start).days + 2  # row 1 is the header


# ---------- setup / rolling window ----------
def setup() -> None:
    """Create tabs, headers and 12 months of date rows. Safe to run repeatedly."""
    if not enabled():
        return
    with db.tx() as c:
        hotels = booking.get_hotels(c)
        ws0 = db.get_meta(c, "window_start")
        if ws0 is None:
            ws0 = date(config.today().year, config.today().month, 1).isoformat()
            db.set_meta(c, "window_start", ws0)
    with _SHEETS_LOCK:
        for h in hotels:
            ws = _ws(_occ_title(h["name"]), create=True)
            ws.update(values=[["Date"] + HOUR_HEADERS], range_name="A1")
            ws.freeze(rows=1, cols=1)
        _ws(BOOKINGS_TAB, create=True)
    ensure_rows()
    with db.tx() as c:
        stays = c.execute("SELECT DISTINCT hotel_id,date,end_hour FROM bookings WHERE status='confirmed'").fetchall()
    occupied = {(stay["hotel_id"], day) for stay in stays
                for day in booking.occupied_dates(date.fromisoformat(stay["date"]), stay["end_hour"])}
    for hotel in hotels:
        dates = sorted(day for hotel_id, day in occupied if hotel_id == hotel["id"])
        updates = [update for day in dates if (update := _day_update(hotel["id"], day))]
        if updates:
            ws = _ws(_occ_title(hotel["name"]))
            for start in range(0, len(updates), 100):
                ws.batch_update(updates[start:start + 100], value_input_option="RAW")
    sync_bookings()


def ensure_rows() -> None:
    """Make sure date rows exist up to the end of the bookable window (run daily)."""
    if not enabled():
        return
    with db.tx() as c:
        hotels = booking.get_hotels(c)
        window_start = date.fromisoformat(db.get_meta(c, "window_start"))
        until = db.get_meta(c, "rows_until")
    until_d = date.fromisoformat(until) if until else window_start - timedelta(days=1)
    end = config.window_end()
    if until_d >= end:
        return
    new_dates = [until_d + timedelta(days=i) for i in range(1, (end - until_d).days + 1)]
    first_row = _row_index(window_start, new_dates[0])
    last_row = _row_index(window_start, new_dates[-1])
    with _SHEETS_LOCK:
        for h in hotels:
            ws = _ws(_occ_title(h["name"]), create=True)
            if ws.row_count < last_row:
                ws.add_rows(last_row - ws.row_count)
            ws.update(values=[[_date_label(d)] for d in new_dates], range_name=f"A{first_row}")
    with db.tx() as c:
        db.set_meta(c, "rows_until", end.isoformat())


# ---------- syncing ----------
def _cell(guests, total):
    if not guests:
        return ""
    return "\n".join([f"{len(guests)}/{total}", *guests])


def _day_update(hotel_id: int, d: date):
    with db.tx() as c:
        n = len(booking.rooms_of(c, hotel_id))
        hours = [[] for _ in range(24)]
        for stay in booking.bookings_on(c, hotel_id, d):
            for hour in range(stay["start_hour"], stay["end_hour"]):
                hours[hour].append(f"Room {stay['room_number']} — {stay['guest_name']}")
        window_start = date.fromisoformat(db.get_meta(c, "window_start"))
    row = _row_index(window_start, d)
    if row < 2:
        return
    return {"values": [[_cell(x, n) for x in hours]], "range": f"B{row}:Y{row}"}


def sync_day(hotel_id: int, d: date) -> None:
    update = _day_update(hotel_id, d)
    if update:
        with db.tx() as c:
            hotel = booking.get_hotel(c, hotel_id)
        _ws(_occ_title(hotel["name"])).update(values=update["values"], range_name=update["range"])


def sync_bookings() -> None:
    with db.tx() as c:
        rows = c.execute(
            "SELECT b.*, h.name AS hotel_name, r.number AS room_number FROM bookings b "
            "JOIN hotels h ON h.id=b.hotel_id JOIN rooms r ON r.id=b.room_id "
            "ORDER BY b.date, b.start_hour, b.id"
        ).fetchall()
    data = [["ID", "Hotel", "Room", "Date", "From", "To", "Hours", "Guest", "Phone", "Status", "Checkout date"]]
    for b in rows:
        data.append([
            b["id"], b["hotel_name"], b["room_number"], b["date"],
            f"{b['start_hour']:02d}:00", f"{b['end_hour'] % 24:02d}:00",
            b["end_hour"] - b["start_hour"], b["guest_name"], b["phone"], b["status"],
            (date.fromisoformat(b["date"]) + timedelta(days=b["end_hour"] // 24)).isoformat(),
        ])
    ws = _ws(BOOKINGS_TAB, create=True)
    ws.clear()
    ws.update(values=data, range_name="A1")


def _safe_sync(hotel_id: int, dates: list[date]) -> None:
    try:
        with _SHEETS_LOCK:
            for d in dates:
                sync_day(hotel_id, d)
            sync_bookings()
    except Exception:
        log.exception("Sheets sync failed (bookings are safe in the database)")


def sync_async(hotel_id: int, dates: list[date]) -> None:
    """Fire-and-forget so WhatsApp replies are never slowed down by Google."""
    if enabled():
        threading.Thread(target=_safe_sync, args=(hotel_id, dates), daemon=True).start()
