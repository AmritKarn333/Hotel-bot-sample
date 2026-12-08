# Detailed function map

This reference covers the runtime modules and test helpers at commit `f5f28c9`. Follow a function name to its definition. The archived entry point is covered in the [project walkthrough](05-project-walkthrough.md).

## main.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`_daily_jobs()`](../main.py#L26) | Extend spreadsheet date rows, logging failures. Prune seen-message IDs older than three days and conversation sessions older than one day. |
| [`lifespan(app: FastAPI)`](../main.py#L37) | Initialize SQLite, attempt Telegram webhook registration and schedule the daily job at 03:00 in the configured timezone. Shut down the scheduler on exit. |
| [`health()`](../main.py#L50) | Return the JSON object `{"ok":true}`. This endpoint performs no downstream checks. |
| [`verify(mode: str=Query('', alias='hub.mode'), token: str=Query('', alias='hub.verify_token'), challenge: str=Query('', alias='hub.challenge'))`](../main.py#L55) | Return the challenge as plain text when subscribe mode and the verify token match. Otherwise raise HTTP 403. |
| [`_signature_ok(raw: bytes, header: str \| None)`](../main.py#L66) | Compare the Meta signature with an HMAC-SHA256 of the raw bytes. An empty APP_SECRET disables this check in the current code. |
| [`_process(payload: dict)`](../main.py#L75) | Traverse Meta entries, changes and messages. Catch and log errors per message so processing can continue. |
| [`_handle_message(msg: dict)`](../main.py#L85) | Require a message ID and digit-only sender, insert the ID once and dispatch text or interactive choices. Other types trigger a help message. |
| [`incoming(request: Request, background: BackgroundTasks)`](../main.py#L106) | Read raw bytes, verify signature and parse JSON. Queue processing in FastAPI BackgroundTasks and acknowledge immediately. |
| [`telegram_incoming(update: dict, request: Request)`](../main.py#L119) | Require a configured bot and webhook secret, check the header, accept private chats and claim the update ID. Dispatch text or acknowledge and dispatch a callback. |
| [`waha_incoming(request: Request)`](../main.py#L152) | Verify the WAHA signature before decoding JSON. Require an object, then run receive in a worker thread and acknowledge after it returns. |

## flow.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`_sender(phone)`](../flow.py#L21) | Select the sender by guest ID prefix. WAHA and Telegram have explicit prefixes. Other identities use Meta. |
| [`hr(h: int)`](../flow.py#L35) | Render a whole hour in 12-hour format. Hour 24 is labelled midnight. |
| [`fmt_date(d: date)`](../flow.py#L41) | Render a date with weekday, day, abbreviated month and year. |
| [`parse_date(text: str, today: date)`](../flow.py#L45) | Parse relative days, day/month forms and English month names. An omitted year rolls into the next year if needed. Return None for unrecognized or impossible dates. |
| [`_get(phone)`](../flow.py#L77) | Fetch the step and decode its JSON draft by guest identity. An unknown guest gets an empty draft and no step. |
| [`_set(phone, step, data)`](../flow.py#L83) | Upsert the step, serialized draft and update timestamp in sessions. |
| [`_clear(phone)`](../flow.py#L93) | Delete this guest's draft row. |
| [`_context(data)`](../flow.py#L99) | Read date, occupancy and room count for a draft. For today compute the next possible whole hour. |
| [`ask(phone, step, data, note='')`](../flow.py#L108) | Render the current step through the selected sender. Filter hotels or times as appropriate and move back a step when availability disappears. |
| [`show_menu(phone)`](../flow.py#L180) | Send Book a slot and My bookings choices. |
| [`start_booking(phone)`](../flow.py#L187) | Create an empty HOTEL draft and issue its first prompt. |
| [`show_mine(phone)`](../flow.py#L193) | Read up to ten upcoming confirmed bookings for this guest and offer cancellation choices. Offer booking when none exist. |
| [`confirm_cancel(phone, booking_id)`](../flow.py#L210) | Look up a confirmed booking for this guest and render the cancellation confirmation or a missing-booking message. |
| [`do_cancel(phone, booking_id)`](../flow.py#L226) | Cancel through the allocator, acknowledge to the guest, notify the configured owner and schedule a Sheets refresh. |
| [`_alert_owner(phone, text)`](../flow.py#L238) | Send an optional alert using the channel associated with the guest. WAHA queues the owner text under the same inbound message ID. |
| [`finalize(phone, data)`](../flow.py#L250) | Attempt allocation and return to DATE on conflict. On success clear the draft, send the booking ID, alert the owner about room assignments and request a Sheets sync. |
| [`handle(phone: str, kind: str, value: str)`](../flow.py#L276) | Route global commands and reply IDs, read the saved step, validate the next input and persist the transition. Unrecognized step input prompts again. |

## booking.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`get_hotels(c)`](../booking.py#L24) | Read all hotels in ID order using the supplied connection. |
| [`get_hotel(c, hotel_id)`](../booking.py#L28) | Read one hotel by primary key. A missing ID yields no row. |
| [`rooms_of(c, hotel_id)`](../booking.py#L32) | Return the hotel's room IDs and display numbers ordered by room number. |
| [`bookings_on(c, hotel_id, d: date)`](../booking.py#L38) | Read confirmed reservations for one hotel and ISO date. |
| [`counts_from(bks)`](../booking.py#L45) | Expand the reservation intervals into 24 hourly counts. Each checkout hour is excluded. |
| [`occupancy(c, hotel_id, d: date)`](../booking.py#L53) | Return the hourly counts and the number of room rows for this hotel. |
| [`valid_starts(counts, n, min_hour=0)`](../booking.py#L59) | Return start hours at or after the lower bound for which the count is below capacity. |
| [`valid_ends(counts, n, start, max_hours=None)`](../booking.py#L63) | Walk forward from check-in until a full hour, midnight or the duration limit. Return the available exclusive checkout hours. |
| [`_overlaps(b, s, e)`](../booking.py#L75) | Test two half-open intervals for an overlap. Touching endpoints may share a room. |
| [`best_fit_room(rooms, bks, s, e)`](../booking.py#L79) | Find a room free across the full request and minimize the combined gaps to its neighbors. Break ties by room number. Return None when fragmented. |
| [`_repack(rooms, bks, s, e)`](../booking.py#L94) | Sort existing intervals plus the request by start and end. Assign each to the first room available at its start and return the assignment map, or None on failure. |
| [`create_booking(hotel_id, d: date, s, e, guest_name, phone)`](../booking.py#L114) | Validate hours and duration, recheck capacity inside a transaction, try best fit, optionally repack, then insert. Return booking ID, room number and moves, or None. |
| [`cancel_booking(booking_id, phone)`](../booking.py#L150) | Check ID, owner and confirmed status together. Mark the row cancelled and return the pre-update joined booking details, or None. |
| [`upcoming_for(c, phone, today: date, limit=10)`](../booking.py#L165) | Return confirmed bookings for one guest dated today or later in date/start order, up to the requested limit. |

## db.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`_connect()`](../db.py#L66) | Open the configured SQLite file with explicit transaction control, a 30-second timeout and named row access. |
| [`init_db()`](../db.py#L72) | Enable write-ahead logging and create missing tables and indexes under the process lock. |
| [`tx()`](../db.py#L83) | Acquire the lock, begin an immediate transaction, yield the connection and commit. Roll back on exceptions and always close. |
| [`get_meta(c, key, default=None)`](../db.py#L104) | Read a metadata value or return the caller's default. |
| [`set_meta(c, key, value)`](../db.py#L109) | Insert or update a metadata key using the caller's connection. |

## waha.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`valid_signature(raw, signature)`](../waha.py#L17) | Require WAHA_WEBHOOK_SECRET and compare the raw-body HMAC-SHA512 hex digest with the supplied header. |
| [`_post(chat, body)`](../waha.py#L25) | POST a text message for the default session to WAHA, using the gateway key and a 15-second timeout. HTTP failures propagate. |
| [`queue_text(chat, body)`](../waha.py#L35) | Insert an outbound message into SQLite using the current thread's inbound message ID. |
| [`_flush(message_id)`](../waha.py#L41) | Send queued rows for this inbound ID in insertion order. Delete each row after its HTTP send succeeds. |
| [`_send(chat, body, choices)`](../waha.py#L51) | Replace the stored choices for the chat and queue the prompt text. |
| [`send_text(chat, body)`](../waha.py#L58) | Store an empty choice list and queue a free-text prompt. |
| [`send_list(chat, body, button_label, rows)`](../waha.py#L62) | Format rows as numbered choices with optional descriptions. Save their IDs in display order. |
| [`send_buttons(chat, body, buttons)`](../waha.py#L72) | Convert button IDs and titles into rows for the numbered menu. |
| [`receive(event, handle)`](../waha.py#L76) | Filter default-session inbound direct messages, require opt-in or a recent menu, and deduplicate by message ID. Translate valid numbers to reply IDs, invoke the shared handler and flush queued messages. |

## whatsapp.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`_post(payload: dict)`](../whatsapp.py#L11) | Post to the versioned Graph messages endpoint with a bearer token. Missing sender credentials enable log-only dry run. HTTP and transport errors are logged. |
| [`_base(to: str)`](../whatsapp.py#L27) | Build the common WhatsApp product, individual recipient type and destination fields. |
| [`send_text(to: str, body: str)`](../whatsapp.py#L31) | Send a text payload truncated to 4,096 characters. |
| [`send_buttons(to: str, body: str, buttons: list[tuple[str, str]])`](../whatsapp.py#L35) | Build an interactive reply-button payload with up to three buttons and truncated labels. |
| [`send_list(to: str, body: str, button_label: str, rows: list[dict], section: str='Options')`](../whatsapp.py#L49) | Build an interactive single-section list, limit it to ten rows and truncate titles and descriptions to the adapter limits. |

## telegram.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`_post(method, payload)`](../telegram.py#L10) | POST JSON to a Telegram bot method and decode its JSON response. Log a sanitized error on HTTP, transport or timeout failure. |
| [`send_text(to, body)`](../telegram.py#L22) | Remove the Telegram guest prefix and send text of up to 4,096 characters. |
| [`send_buttons(to, body, buttons)`](../telegram.py#L26) | Send an inline keyboard with one button per row and the internal reply ID as callback data. |
| [`send_list(to, body, button_label, rows)`](../telegram.py#L32) | Combine each row's title and description, then reuse the inline-keyboard sender. |
| [`answer_callback(callback_id)`](../telegram.py#L36) | Acknowledge a tapped button with answerCallbackQuery using its callback ID. |
| [`register_webhook()`](../telegram.py#L40) | If token, secret and URL exist, register message and callback updates with one webhook connection. Log the registration result. |

## sheets.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`enabled()`](../sheets.py#L24) | Return whether a sheet ID and either source of service-account credentials are configured. |
| [`_workbook()`](../sheets.py#L28) | Open the spreadsheet by key and cache it. Prefer inline JSON credentials over a file when both exist. |
| [`_ws(title: str, create=False, rows=400, cols=26)`](../sheets.py#L40) | Return a cached or looked-up worksheet. Optionally create a missing tab with the requested dimensions. |
| [`_occ_title(hotel_name: str)`](../sheets.py#L55) | Build the hotel's occupancy tab title and limit it to 100 characters. |
| [`_date_label(d: date)`](../sheets.py#L59) | Format a date label for the spreadsheet's first column. |
| [`_row_index(window_start: date, d: date)`](../sheets.py#L63) | Map a date offset to a sheet row, reserving row 1 for the header. |
| [`setup()`](../sheets.py#L68) | Initialize the window metadata if needed, create occupancy headers and the Bookings tab, then populate dates and refresh the booking list. |
| [`ensure_rows()`](../sheets.py#L88) | Extend date labels from the last recorded date to the bookable horizon, growing tabs and updating rows_until after the writes. |
| [`_cell(booked: int, total: int)`](../sheets.py#L114) | Format an occupancy count as empty, occupied/total or FULL. |
| [`sync_day(hotel_id: int, d: date)`](../sheets.py#L120) | Read one hotel's hourly occupancy and write 24 cells in columns B through Y for the chosen date. |
| [`sync_bookings()`](../sheets.py#L132) | Join bookings, hotels and rooms, clear the Bookings tab and rewrite the header and all booking rows including cancellations. |
| [`_safe_sync(hotel_id: int, dates: list[date])`](../sheets.py#L151) | Serialize sheet updates, refresh each affected date and the booking list, and log exceptions. |
| [`sync_async(hotel_id: int, dates: list[date])`](../sheets.py#L161) | When enabled, launch a daemon thread to perform the sync outside the guest's request. |

## config.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`now()`](../config.py#L34) | Return the current timezone-aware datetime in TIMEZONE. |
| [`today()`](../config.py#L38) | Return the current local date used by booking rules. |
| [`window_end(t: date \| None=None)`](../config.py#L42) | Return the day before the first day of the same month next year, relative to the supplied date or today. |

## seed.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`main()`](../seed.py#L19) | Create the schema, insert missing hotels and rooms, and initialize the window start. If Sheets is enabled, run its setup before returning. |

## test_flow.py

| Function and inputs | Behavior, output and side effects |
|---|---|
| [`room_of(bid)`](../test_flow.py#L30) | Look up the assigned room number for a test booking to assert placement. |
| [`grab(i)`](../test_flow.py#L68) | Attempt a competing one-hour booking and append the outcome for the concurrency assertion. |
