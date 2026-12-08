# Function map

Use this page to find the first function to inspect for a behavior. The [detailed function map](03-detailed-function-map.md) gives the individual contracts.

```mermaid
flowchart LR
    WA[waha_incoming] --> WR[waha.receive]
    TG[telegram_incoming] --> FH[flow.handle]
    ME[incoming] --> MP[_process and _handle_message]
    WR --> FH
    MP --> FH
    FH --> ASK[ask and show_menu]
    FH --> FIN[finalize]
    FH --> CX[confirm_cancel and do_cancel]
    ASK --> AV[occupancy and valid_starts / valid_ends]
    FIN --> CB[create_booking]
    CB --> FIT[best_fit_room]
    FIT -. fragmented day .-> REP[_repack]
    CX --> CAN[cancel_booking]
    ASK --> OUT[_sender selects channel]
    FIN --> OUT
    FIN --> SY[sheets.sync_async]
    CX --> SY
```

| If you want to understand… | Follow this call path |
|---|---|
| How a cold start prepares the app | `seed.main → db.init_db → optional sheets.setup`, then `main.lifespan → db.init_db / telegram.register_webhook / scheduler.start`. |
| Why the first WAHA message needs a phrase | `main.waha_incoming → waha.valid_signature → waha.receive`. The last function filters the chat, checks activation and uses the saved menu to translate a number. |
| Where the next question comes from | `flow.handle → _get → _set → ask → _sender`. The step and draft data persist across HTTP requests. |
| Which hours a guest sees | `flow.ask → _context → booking.occupancy → valid_starts / valid_ends`. Availability is checked again when the guest chooses. |
| When a reservation becomes real | `flow.finalize → booking.create_booking → db.tx`. Capacity, any room moves, and the new reservation share the transaction. |
| How WAHA delivers a prompt | `send_list / send_buttons / send_text → _send → queue_text`; after handling the input, `receive → _flush → _post`. |
| Who can cancel a reservation | `flow.show_mine → booking.upcoming_for`, then `flow.confirm_cancel → flow.do_cancel → booking.cancel_booking`. The stored guest identity scopes lookup and update. |
| How an owner learns about a change | `flow.finalize / do_cancel → _alert_owner`. The channel and configured owner destination determine delivery. |
| How the spreadsheet changes | `sheets.sync_async → _safe_sync → sync_day + sync_bookings`. A daily job separately calls `ensure_rows` to extend dates. |

[Logic map](01-logic-map.md) · [API interactions](04-api-interaction-map.md)
