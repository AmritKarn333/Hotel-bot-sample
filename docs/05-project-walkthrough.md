# Project walkthrough

The repository contains one Python booking application. WAHA is a separate Railway service running a gateway image. This walkthrough follows the files in the order they participate in a guest booking.

## 1. Start the application

[requirements.txt](../requirements.txt) lists the web server, HTTP and Sheets clients, scheduler, environment loader and timezone data. FastAPI is pinned to the release used by this app. [config.py](../config.py) loads environment variables and defines the local clock, booking horizon and duration. Defaults include Asia/Kolkata and an eight-hour maximum. WAHA reads its transport settings directly from the environment in its own module.

The Railway app starts with `python seed.py && uvicorn main:app --host 0.0.0.0 --port $PORT`. [seed.py](../seed.py) initializes the database and seeds Hotel One, Hotel Two and Hotel Three with four, seven and nine rooms. Numbering starts at 101 within each hotel. Inserts skip existing unique records. Editing the seed list does not remove old rooms. Optional Sheets setup runs at the end. Only after the seed command succeeds does Uvicorn import the FastAPI app.

[main.py](../main.py) owns the web routes and application lifecycle. Startup initializes the schema again, registers Telegram when configured and starts daily housekeeping. Railway runs the booking app with one replica and a persistent database at `/data/hotel.db`.

## 2. Turn a message into a booking decision

[waha.py](../waha.py) handles the showcase channel. Consider a new guest who sends `hotel demo`, then `1`. The first message opens the menu and persists its ordered IDs, initially `book` and `mine`. The second selects the first saved ID and becomes `flow.handle(guest, "reply", "book")`. A later `1` on the hotel screen selects the first displayed hotel instead. This is why the adapter saves the choices as well as the message text.

[telegram.py](../telegram.py) puts these same option IDs in inline keyboard callback data. [whatsapp.py](../whatsapp.py) sends them in Meta interactive buttons and lists. Their incoming webhook parsing lives in main.py. Identities are channel-specific. The same person booking on Telegram and WhatsApp has separate drafts and booking histories.

[flow.py](../flow.py) owns the conversation vocabulary and prompts. It saves progress after a valid input so the next request can resume. A date such as `tomorrow` becomes an ISO date in the draft. The chosen period narrows the list of start times. The final review shows the guest the hotel, date, hours and name. Confirming calls the allocator.

## 3. Commit inventory and preserve history

For the table relationships, transaction boundaries and a query for the 2 PM room chart, see the [database logic guide](06-database-logic.md).

[booking.py](../booking.py) owns capacity, room placement and cancellation. It treats rooms within a hotel as interchangeable. The guest's 09:00–12:00 selection becomes integer start and end hours 9 and 12. The write transaction checks those hours again before reserving a room. A repack may change another booking's room while preserving its hotel, date and hours. The guest gets a booking reference and the configured owner gets the room details.

[db.py](../db.py) defines the schema and transaction helper. The process lock serializes local transactions. SQLite's immediate transaction protects each capacity check and write as one operation.

| Tables | What a maintainer can find there |
|---|---|
| hotels, rooms | Hotel identity and physical room inventory. Allocation counts the actual room rows. |
| bookings | Guest identity and name, hotel, assigned room, date, interval and status. Cancelled rows remain available for reporting. |
| sessions | Current booking step and JSON draft for each guest. |
| seen_messages | Previously claimed provider message/update IDs for duplicate suppression. |
| waha_menus | Ordered choices and last update per WAHA chat. Used for activation and numbered replies. |
| waha_outbox | Replies waiting for WAHA delivery, associated with the inbound message ID. |
| meta | Spreadsheet window start and last populated date. |

## 4. Show the booking to the owner

[sheets.py](../sheets.py) builds one occupancy tab per hotel and a shared Bookings tab. For each affected date it writes the 24 hourly counts. A blank cell means zero occupied rooms, a fraction shows partial occupancy and FULL means every room is occupied. The booking list is refreshed from SQLite, including cancellations. Manual sheet edits do not update reservations. After initial setup, synchronization happens in a background thread and the spreadsheet can lag behind a confirmation.

## 5. Read the tests and historical files

[test_flow.py](../test_flow.py) is an executable assertion script. It uses a temporary database and captures outgoing Meta payloads. It exercises date parsing, best-fit allocation, a repack, eight concurrent requests for two rooms, ownership checks, cancellation and a conversation through confirmation. These checks cover the shared booking engine. They do not pair a WAHA device or deliver a message over a live network.

[README.md](../README.md) contains the earlier Meta-oriented setup and Sheets overview. Its greeting example applies to the Meta path. For a fresh WAHA guest conversation use `hotel demo`. [obselete/main.py](../obselete/main.py) is the archived entry point kept under the repository's original folder spelling. Uvicorn imports the root main.py. [.gitignore](../.gitignore) excludes local credentials, SQLite files and Python bytecode.

## Run a business showcase

1. Use a linked demo number for the hotel. Have the visitor message it from a second WhatsApp account.
2. Send `hotel demo`, select **Book a slot**, choose a hotel, type `tomorrow`, then select the displayed start and end options.
3. Enter a sample guest name and confirm. Use the booking number in the guest reply to identify the corresponding entry in the Bookings tab when Sheets is configured.
4. Open **My bookings**, select the reservation and confirm cancellation. The row remains in the history with cancelled status and its hours become available again.

[Logic map](01-logic-map.md) · [Function map](02-function-map.md) · [Detailed function map](03-detailed-function-map.md) · [API interaction map](04-api-interaction-map.md)
