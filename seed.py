"""One-time setup: creates hotels + rooms, then (if configured) the Google Sheet tabs.

Edit HOTELS below, then run:  python seed.py
Safe to re-run: existing hotels are left alone.
"""
from datetime import date

import config
import db
import sheets

HOTELS = [
    ("Hotel One", 4),
    ("Hotel Two", 7),
    ("Hotel Three", 9),
]


def main():
    db.init_db()
    with db.tx() as c:
        for name, count in HOTELS:
            c.execute("INSERT OR IGNORE INTO hotels(name, room_count) VALUES(?, ?)", (name, count))
            hid = c.execute("SELECT id FROM hotels WHERE name=?", (name,)).fetchone()["id"]
            for i in range(1, count + 1):
                c.execute("INSERT OR IGNORE INTO rooms(hotel_id, number) VALUES(?, ?)", (hid, 100 + i))
        t = config.today()
        if db.get_meta(c, "window_start") is None:
            db.set_meta(c, "window_start", date(t.year, t.month, 1).isoformat())
    print("Hotels and rooms ready.")

    if sheets.enabled():
        sheets.setup()
        print("Google Sheet tabs created and date rows filled (12 months).")
    else:
        print("Google Sheets not configured (set SHEET_ID and GOOGLE_CREDS_FILE) - skipped.")


if __name__ == "__main__":
    main()
