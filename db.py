import sqlite3
import threading
from contextlib import contextmanager

import config

# One process-wide lock: every DB transaction runs one at a time.
# For 3 hotels this is plenty fast and makes double-booking impossible.
LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS hotels (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    room_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY,
    hotel_id INTEGER NOT NULL REFERENCES hotels(id),
    number INTEGER NOT NULL,
    UNIQUE(hotel_id, number)
);
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hotel_id INTEGER NOT NULL REFERENCES hotels(id),
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    date TEXT NOT NULL,              -- ISO date
    start_hour INTEGER NOT NULL,     -- inclusive, 0-23
    end_hour INTEGER NOT NULL,       -- exclusive, 1-24
    guest_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'confirmed',   -- confirmed | cancelled
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_bookings_day ON bookings(hotel_id, date, status);
CREATE INDEX IF NOT EXISTS idx_bookings_phone ON bookings(phone, status);
CREATE TABLE IF NOT EXISTS sessions (
    phone TEXT PRIMARY KEY,
    step TEXT,
    data TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS seen_messages (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS waha_outbox (
    id INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL,
    chat TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_waha_outbox_message ON waha_outbox(message_id);
CREATE TABLE IF NOT EXISTS waha_menus (
    chat TEXT PRIMARY KEY,
    choices TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _connect() -> sqlite3.Connection:
    c = sqlite3.connect(config.DB_PATH, isolation_level=None, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init_db() -> None:
    with LOCK:
        c = _connect()
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            if "hourly_rate" not in {row["name"] for row in c.execute("PRAGMA table_info(bookings)")}:
                c.execute("ALTER TABLE bookings ADD COLUMN hourly_rate INTEGER")
            if "prompt" not in {row["name"] for row in c.execute("PRAGMA table_info(waha_menus)")}:
                c.execute("ALTER TABLE waha_menus ADD COLUMN prompt TEXT")
            if "image" not in {row["name"] for row in c.execute("PRAGMA table_info(waha_outbox)")}:
                c.execute("ALTER TABLE waha_outbox ADD COLUMN image TEXT")
            if "poll_choices" not in {row["name"] for row in c.execute("PRAGMA table_info(waha_outbox)")}:
                c.execute("ALTER TABLE waha_outbox ADD COLUMN poll_choices TEXT")
        finally:
            c.close()


@contextmanager
def tx():
    """Serialized transaction. Never nest tx() calls."""
    with LOCK:
        c = _connect()
        started = False
        try:
            c.execute("BEGIN IMMEDIATE")
            started = True
            yield c
            c.execute("COMMIT")
        except BaseException:
            if started:
                try:
                    c.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            c.close()


def get_meta(c, key, default=None):
    r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_meta(c, key, value):
    c.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
