# Booking logic map

A guest reserves a room for whole hours on one calendar date. The hotel offers a pool of interchangeable rooms. Guests choose a hotel and a time interval. The allocator chooses the room at confirmation.

## From first message to reservation

```mermaid
flowchart TD
    G[Guest starts a private chat] --> M[Booking menu]
    M -->|Book a slot| H[Choose hotel]
    H --> D[Type date]
    D --> P[Choose time of day]
    P --> S[Choose start hour]
    S --> E[Choose end hour]
    E --> N[Type guest name]
    N --> C[Review hotel, date, time and name]
    C -->|Confirm| A{Capacity still available?}
    A -->|Yes| B[Commit room assignment and booking in SQLite]
    A -->|No| D
    B --> R[Guest confirmation and optional owner alert]
    B --> V[Schedule optional Sheets update]
    M -->|My bookings| L[List upcoming reservations for this chat]
    L --> X[Select reservation and confirm cancellation]
    X --> Y[Mark cancelled and release capacity]
    C -->|Cancel draft| M
```

**Start a showcase.** A guest on another WhatsApp account sends `hotel demo` to the linked hotel's number. The WAHA adapter checks this phrase before the shared flow sees the message. A first `hi` is ignored. After activation, the guest replies with the number printed beside an option. A menu last updated more than a day ago requires a new `hotel demo`. Telegram guests can send `/start`. On the Meta channel a greeting such as `hi` opens the menu.

| Stored step | Guest input | Decision |
|---|---|---|
| HOTEL | Hotel choice | Load the hotel by ID and save its ID and display name. |
| DATE | For example, `tomorrow` or `25 Dec` | Reject invalid or past dates and dates after the last day of the current month plus 11 more months. |
| PERIOD | Night, morning, afternoon or evening | Show six-hour blocks that contain an available start. For today, begin with the next whole hour. |
| START | Check-in hour | Recheck availability. If a block has filled, offer another block. |
| END | Check-out hour | Offer consecutive available hours up to midnight and the configured duration limit, eight hours by default. |
| NAME | Guest name | Require at least two characters and store up to 60. |
| CONFIRM | Confirm or cancel | Recheck hourly capacity inside the write transaction. A draft holds no inventory. |

## How a room is chosen

For a 09:00–12:00 booking, count the occupied rooms at 09:00, 10:00 and 11:00. A second booking can begin at 12:00. If any requested hour is full, the request fails. Otherwise, use the free room with the smallest total surrounding gap, breaking ties by room number.

Suppose room 101 is occupied from 10:00–13:00 and room 102 from 13:00–16:00. A new guest requests 12:00–14:00. Each hour has spare capacity, yet neither room individually covers both hours. The allocator can move the 13:00 guest into room 101 after the 10:00 guest leaves and give room 102 to the new guest. The database commits the moves with the new reservation. The owner alert includes the changed room assignments.

**Cancellation.** Typing `cancel` during a draft abandons it. Outside a draft it lists the guest's confirmed bookings dated today or later. Selecting one opens a second confirmation. Cancellation preserves the booking record and removes it from future occupancy counts.

[Function map](02-function-map.md) · [Implementation](../flow.py)
