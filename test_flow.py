"""Run with:  python test_flow.py
Uses a throwaway database and captures outgoing WhatsApp messages (no network)."""
import os
import tempfile
import threading
from datetime import date, timedelta

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["WA_TOKEN"] = ""
os.environ["OWNER_PHONE"] = "919000000000"

import booking  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
import flow  # noqa: E402
import whatsapp  # noqa: E402

SENT = []
whatsapp._post = lambda payload: SENT.append(payload)

db.init_db()
with db.tx() as c:
    c.execute("INSERT INTO hotels(name, room_count) VALUES('Test Hotel', 2)")
    for n in (101, 102):
        c.execute("INSERT INTO rooms(hotel_id, number) VALUES(1, ?)", (n,))

D = config.today() + timedelta(days=5)


def room_of(bid):
    with db.tx() as c:
        return c.execute("SELECT r.number FROM bookings b JOIN rooms r ON r.id=b.room_id WHERE b.id=?", (bid,)).fetchone()[0]


# 1. date parsing
t = date(2026, 12, 3)
assert flow.parse_date("25 Dec", t) == date(2026, 12, 25)
assert flow.parse_date("25/12", t) == date(2026, 12, 25)
assert flow.parse_date("dec 25", t) == date(2026, 12, 25)
assert flow.parse_date("1 jan", t) == date(2027, 1, 1)
assert flow.parse_date("tomorrow", t) == date(2026, 12, 4)
assert flow.parse_date("32/13", t) is None and flow.parse_date("blah", t) is None
assert config.window_end(t) == date(2027, 11, 30)
print("date parsing ok")

# 2. best-fit keeps bookings packed
a = booking.create_booking(1, D, 10, 12, "A", "91001")
b = booking.create_booking(1, D, 12, 14, "B", "91002")   # adjacent -> same room as A
assert room_of(a["id"]) == room_of(b["id"]) == 101
c_ = booking.create_booking(1, D, 11, 13, "C", "91003")  # overlaps -> other room
assert room_of(c_["id"]) == 102
assert booking.create_booking(1, D, 11, 12, "X", "91004") is None   # both rooms busy at 11
assert booking.create_booking(1, D, 14, 16, "E", "91005") is not None
print("best-fit + availability ok")

# 3. repack when counts allow it but no single room is free
D2 = D + timedelta(days=1)
with db.tx() as c:
    c.execute("INSERT INTO bookings(hotel_id,room_id,date,start_hour,end_hour,guest_name,phone) VALUES(1,1,?,10,13,'P','91010')", (D2.isoformat(),))
    c.execute("INSERT INTO bookings(hotel_id,room_id,date,start_hour,end_hour,guest_name,phone) VALUES(1,2,?,13,16,'Q','91011')", (D2.isoformat(),))
r = booking.create_booking(1, D2, 12, 14, "R", "91012")
assert r is not None and len(r["moved"]) == 1, r
print("repack ok:", r["moved"])

# 4. no double-booking under concurrency (2 rooms, 8 people want the same hour)
D3 = D + timedelta(days=2)
results = []
def grab(i):
    results.append(booking.create_booking(1, D3, 9, 10, f"G{i}", f"9200{i}"))
threads = [threading.Thread(target=grab, args=(i,)) for i in range(8)]
[t_.start() for t_ in threads]; [t_.join() for t_ in threads]
assert sum(1 for x in results if x) == 2, results
print("concurrency ok")

# 5. cancel frees the slot
res = booking.cancel_booking(a["id"], "91001")
assert res and booking.cancel_booking(a["id"], "91001") is None
assert booking.cancel_booking(b["id"], "wrong-phone") is None
print("cancel ok")

# 6. full conversation
SENT.clear()
P = "919111111111"
D4 = config.today() + timedelta(days=9)
flow.handle(P, "text", "hi")
flow.handle(P, "reply", "book")
flow.handle(P, "reply", "h:1")
flow.handle(P, "text", D4.strftime("%d/%m"))
flow.handle(P, "reply", "p:1")        # morning
flow.handle(P, "reply", "s:9")
flow.handle(P, "reply", "e:12")
flow.handle(P, "text", "Rahul")
flow.handle(P, "reply", "ok")
with db.tx() as c:
    row = c.execute("SELECT * FROM bookings WHERE phone=?", (P,)).fetchone()
assert row and (row["start_hour"], row["end_hour"], row["guest_name"]) == (9, 12, "Rahul")
texts = [m["text"]["body"] for m in SENT if m["type"] == "text"]
assert any("Booked" in t_ for t_ in texts), texts
assert any(m["to"] == "919000000000" for m in SENT), "owner alert missing"

# my bookings -> cancel
flow.handle(P, "text", "cancel")
flow.handle(P, "reply", f"cx:{row['id']}")
flow.handle(P, "reply", f"cxyes:{row['id']}")
with db.tx() as c:
    assert c.execute("SELECT status FROM bookings WHERE id=?", (row["id"],)).fetchone()[0] == "cancelled"

# bad input does not crash
flow.handle(P, "text", "book")
flow.handle(P, "text", "asdf")
flow.handle(P, "reply", "h:1")
flow.handle(P, "text", "31/02")
flow.handle(P, "text", "01/01/2020")
print("conversation ok")
print("ALL OK")
