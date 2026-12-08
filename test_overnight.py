"""Exercise poll navigation and an overnight reservation with a temporary SQLite DB."""
import os
import tempfile
from datetime import timedelta
from pathlib import Path

os.environ.update(DB_PATH=str(Path(tempfile.mkdtemp()) / "demo.db"), SHEET_ID="", OWNER_PHONE="")

import booking
import config
import db
import flow
import seed
import sheets
import waha

seed.main()
sent = []
peer = "12345@lid"


def capture(chat, body, options=None):
    sent.append((body, options))
    return f"poll-{len(sent)}"


waha._post = capture


def message(body):
    waha.receive({"session": "default", "event": "message", "payload": {
        "from": peer, "fromMe": False, "body": body, "id": f"msg-{len(sent)}"}}, flow.handle)


def vote(prefix, poll_id=None):
    label = next(label for label in sent[-1][1] if label.startswith(prefix))
    waha.receive({"session": "default", "event": "poll.vote", "payload": {
        "poll": {"fromMe": True, "id": poll_id or f"poll-{len(sent)}"},
        "vote": {"from": peer, "fromMe": False, "selectedOptions": [label],
                 "id": f"vote-{len(sent)}-{poll_id}"}}}, flow.handle)


day = config.today() + timedelta(days=8)
tomorrow = day + timedelta(days=1)
message("hotel demo")
vote("Book a slot")
vote("Hotel One")
vote("Next week")
vote(flow.fmt_date(day))
vote("Evening")
vote("11 PM")
vote("2 AM (+1d)")
message("Ada")
n = len(sent)
vote("Yes", poll_id="stale")
assert len(sent) == n
vote("Yes")
assert "Booked!" in sent[-1][0]
with db.tx() as c:
    row = booking.bookings_on(c, 1, tomorrow)[0]
    assert (row["start_hour"], row["end_hour"]) == (0, 2)
    assert booking.upcoming_for(c, "waha:" + peer, tomorrow)
    number = row["room_number"]
cells = sheets._day_update(1, tomorrow)["values"][0]
assert cells[0] == cells[1] == f"1/4\nRoom {number} — Ada"
assert cells[2] == ""
assert sheets._day_update(1, day)["values"][0][23] == cells[0]
for i in range(3):
    assert booking.create_booking(1, tomorrow, 0, 2, f"Guest {i}", str(i))
assert booking.create_booking(1, day, 23, 25, "Overflow", "x") is None
assert sheets._day_update(1, tomorrow)["values"][0][0].startswith("4/4\n")
assert booking.cancel_booking(row["id"], "waha:" + peer)
assert "Ada" not in sheets._day_update(1, tomorrow)["values"][0][0]
assert sheets._day_update(1, day)["values"][0][23] == ""
print("Poll calendar, overnight allocation, full-room conflict, cancellation and Sheet cells passed.")
