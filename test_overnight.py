"""Exercise numbered menu navigation and an overnight reservation with a temporary SQLite DB."""
import os
import tempfile
import re
from datetime import timedelta
from pathlib import Path

os.environ.update(DB_PATH=str(Path(tempfile.mkdtemp()) / "demo.db"), SHEET_ID="", OWNER_PHONE="")

from fastapi.testclient import TestClient
from main import app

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


def capture(chat, body):
    sent.append(body)


images = []


def capture_image(chat, caption, filename):
    assert (Path(__file__).parent / "images" / filename).read_bytes().startswith(bytes.fromhex("ffd8"))
    images.append(filename)
    capture(chat, caption)


waha._post_image = capture_image
waha._post = capture


def message(body):
    waha.receive({"session": "default", "event": "message", "me": {"id": "15555550123@c.us"}, "payload": {
        "from": peer, "fromMe": False, "body": body, "id": f"msg-{len(sent)}"}}, flow.handle)


def check_repeat(body, count=1):
    previous = sent[-count:]
    before = len(sent)
    message(body)
    assert sent[before:] == [flow.WRONG_REPLY, *previous], sent[before:]


def choose(prefix):
    for number, label in re.findall(r"^(\d+)\. (.+)$", sent[-1], re.MULTILINE):
        if label.startswith(prefix):
            message(number)
            return
    raise AssertionError(f"Choice missing: {prefix}")


day = config.today() + timedelta(days=8)
tomorrow = day + timedelta(days=1)
config.CALENDAR_URL = "https://booking.example/calendar"
message("Hi")
assert images == ["logo.jpg"]
check_repeat("99")
choose("Book a slot")
assert "📅 Please click" in sent[-1]
check_repeat("31/02")
token = re.search(r"/calendar#([A-Za-z0-9_-]+)", sent[-1])[1]
client = TestClient(app)
assert client.get("/calendar").status_code == 200
assert client.post("/calendar/select", json={"day": "2000-01-01", "token": token}).status_code == 422
query = {"day": day.isoformat(), "token": token}
options = client.post("/calendar/options", json=query).json()
assert {"day": tomorrow.isoformat(), "hour": 2} in options["23"]
assert {"day": day.isoformat(), "hour": 11} in options["9"]
selection = dict(query, start=23, checkout=tomorrow.isoformat(), end=2)
assert client.post("/calendar/select", json=dict(selection, checkout=day.isoformat())).status_code == 409
assert client.post("/calendar/select", json=dict(selection, checkout=(day+timedelta(days=7)).isoformat(), end=23, start=22)).status_code == 409
assert client.post("/calendar/select", json=selection).json() == {"ok": True, "chat_url": "https://wa.me/15555550123"}
assert client.post("/calendar/select", json=selection).status_code == 410
assert images[-3:] == ["hotel-one.jpg", "hotel-two.jpg", "hotel-three.jpg"]
assert "Hotel Two" in sent[-1] and "₹250/hour" in sent[-1]
check_repeat("wrong", 4)
choose("Hotel One")
assert "What name" in sent[-1]
check_repeat("123")
message("Ada")
assert "3 hours × ₹200/hour = ₹600" in sent[-1]
n = len(sent)
waha.receive({"event": "poll.vote.failed", "session": "default"}, flow.handle)
assert len(sent) == n
check_repeat("9")
choose("Yes")
assert "Booked!" in sent[-1] and "₹600" in sent[-1]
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
message("hotel demo")
choose("Book a slot")
message("tomorrow")
assert "Morning" in sent[-1]
print("Numbered calendar, overnight allocation, full-room conflict, cancellation and Sheet cells passed.")

week = day + timedelta(days=12)
for i in range(4):
    assert booking.create_booking(1, week + timedelta(days=3), 12, 13, "Busy", str(i))
with db.tx() as c:
    rows = flow.hotel_options(c, week, 9, 177)
    assert [r["title"] for r in rows] == ["Hotel Two", "Hotel Three"]
    assert "₹42,000" in rows[0]["description"] and "₹25,200" in rows[1]["description"]
    assert flow.hotel_options(c, week, 9, 178) == []
    assert c.execute("SELECT hourly_rate FROM bookings WHERE id=?", (row["id"],)).fetchone()[0] == 200
assert booking.create_booking(2, week, 9, 177, "Week guest", "demo", 250)
assert booking.create_booking(2, week, 9, 178, "Too long", "demo") is None
print("168-hour stays, per-hotel filtering and billing passed.")
