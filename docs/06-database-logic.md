# Database logic

SQLite holds the hotel inventory, reservations and conversation state. Google Sheets displays a copy for the owner. To answer “which rooms are booked at 2 PM?”, start with the hotel's room rows and find its confirmed bookings whose intervals include hour 14.

## Inventory and reservations

```mermaid
erDiagram
    hotels ||--o{ rooms : contains
    hotels ||--o{ bookings : receives
    rooms ||--o{ bookings : accommodates
```

Each booking references one hotel and one room for its entire interval. The hotel ID and displayed room number together are unique. Hotel One and Hotel Two can each have a room 101 with different database IDs. Guest identity is stored directly on the booking. Its `phone` field holds a Meta phone number, a `tg:` chat identifier or a `waha:` chat identifier. The same guest using two channels has two booking histories.

| Table | Key and stored data | What changes it |
|---|---|---|
| `hotels` | Integer ID, unique name, declared room count | Seeding inserts missing hotels. |
| `rooms` | Integer ID, hotel ID, room number. Unique pair of hotel ID and number. | Seeding inserts missing rooms, starting at 101 in each hotel. Allocation counts these rows to determine capacity. |
| `bookings` | Autoincrement ID, hotel ID, room ID, ISO date, start and end hours, guest name, guest identity, status and creation time | Confirmation inserts a row. Repacking can update the room ID. Cancellation changes the status. |
| `sessions` | Guest identity as primary key, conversation step, JSON draft and update time | The conversation updates the draft as the guest answers. Clearing a draft deletes its row. |
| `seen_messages` | Unique inbound ID and timestamp | Each channel claims the ID before handling an event. Telegram and WAHA prefix their IDs. |
| `waha_menus` | Chat as primary key, ordered JSON choice IDs and update time | A prompt replaces the chat's choices. A free-text prompt stores an empty list. |
| `waha_outbox` | Row ID, inbound message ID, destination chat and reply body | WAHA queues outgoing replies and deletes each row after its send succeeds. |
| `meta` | String key and value | Seeding or Sheets setup records `window_start`. Sheets records `rows_until` after extending its date rows. |

The seed defines four rooms for Hotel One, seven for Hotel Two and nine for Hotel Three. It uses `INSERT OR IGNORE`. Increasing a seed count can add room rows while leaving the original `hotels.room_count` value in place. Decreasing it leaves existing rooms in inventory. For actual capacity, use `COUNT(*)` on the hotel's rooms. [Schema](../db.py) · [Seed data](../seed.py)

## What happens when a guest confirms

1. **Read the draft.** The selected hotel, date, hours and guest name live in `sessions.data`. Choosing an available time creates no hold on a room.
2. **Take the write lock and recheck capacity.** `booking.create_booking` validates the interval, then reads the hotel's rooms and its confirmed bookings for that date inside one transaction. It counts bookings for every hour from check-in up to, but excluding, checkout.
3. **Assign one room.** Among rooms free for the entire interval, choose the one with the smallest total gap before and after the requested stay. The lower room number breaks a tie.
4. **Handle fragmented availability.** If every requested hour has spare capacity but no single room spans them all, the allocator tries to repack that hotel's confirmed bookings for the day. It updates the affected room IDs and inserts the new booking in the same transaction. If an hour is full, the guest is asked to choose another date.
5. **Commit before notifying.** After successful allocation, the flow clears the draft, issues the guest confirmation, alerts the configured owner and requests a Sheets refresh. Messaging and Sheets updates run outside the inventory transaction.

**Room coherence.** A 14:00–16:00 reservation uses one room for both hours. Another guest can take that room starting at 16:00. Repacking may later change the assigned room for the whole reservation. The schema has no check-in flag, locked-room field or room-move history table. The allocator reports moves to the caller for the owner alert. Staff cannot infer actual physical occupancy from this data alone. [Allocator](../booking.py) · [Confirmation flow](../flow.py)

## Read the 2 PM room chart

This read-only query returns one row for each room, including the empty rooms. Bind `:hotel_id` to the chosen hotel ID, `:day` to an ISO date such as `2026-12-15`, and `:hour` to `14`. Count rows with a booking ID to get the booked-room count for that hour under the allocator's one-booking-per-room rule.

```sql
SELECT r.number AS room_number, b.id AS booking_id
FROM rooms AS r
LEFT JOIN bookings AS b
  ON b.room_id = r.id
 AND b.hotel_id = r.hotel_id
 AND b.date = :day
 AND b.status = 'confirmed'
 AND b.start_hour <= :hour
 AND :hour < b.end_hour
WHERE r.hotel_id = :hotel_id
ORDER BY r.number;
```

For example, if room 101 is booked 13:00–15:00 and room 102 is booked 14:00–16:00, Hotel One has **2 of 4 rooms booked at 14:00**. At 15:00 only room 102 still counts. Cancelling its booking changes its status to `cancelled`, preserving the record while immediately releasing those hours. Cancellation requires both a matching guest identity and a confirmed booking ID. Sheets derives its hourly cells from the same interval rule. [Occupancy and cancellation](../booking.py) · [Sheets mirror](../sheets.py)

## Transactions, indexes and enforcement

The Railway deployment uses one booking-app replica with `DB_PATH=/data/hotel.db` on a persistent volume. Schema initialization enables SQLite write-ahead logging. For each `db.tx()`, the app takes a process-wide lock, opens a connection and executes `BEGIN IMMEDIATE`. Normal exit commits. An exception rolls back the transaction, and the connection closes. When two guests try to confirm the last room, the second allocation reads capacity after the first transaction finishes.

Three explicit indexes support the main lookups: `idx_bookings_day` for hotel/date/status, `idx_bookings_phone` for guest/status, and `idx_waha_outbox_message` for replies associated with an inbound event. Primary keys and unique constraints protect identity. The allocator enforces interval validity, room membership and overlap rules in application code. The connection setup does not explicitly enable SQLite foreign-key enforcement, and the schema has no exclusion constraint for overlapping intervals. Direct SQL writes can therefore violate assumptions the booking flow relies on. [Transaction helper](../db.py) · [Concurrency test](../test_flow.py)

## Message recovery and retention

Booking confirmation and message delivery have separate failure boundaries. For example, a booking can be committed even if sending its confirmation fails. In the WAHA path, an eligible repeated inbound ID skips the conversation handler and attempts to flush pending replies for that ID. A crash after a send succeeds but before its outbox row is deleted can repeat a reply. A crash after claiming an inbound ID but before queuing the reply can leave no reply to retry. There is no separate background worker draining this queue. [WAHA adapter](../waha.py)

The daily job deletes conversation drafts older than one day and seen-message IDs older than three days. WAHA checks menu recency separately when accepting input. An old menu can remain stored even though the guest must send `hotel demo` to reactivate the chat. The daily cleanup leaves reservation history intact, including cancellations. [Scheduled cleanup](../main.py) · [Project walkthrough](05-project-walkthrough.md)
