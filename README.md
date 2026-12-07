# SkyBot Desk — Philippine Domestic Flight Booking Chatbot

A full-stack Conversational AI Airline Reservations Agent for Philippine domestic routes built with **FastAPI (async)**, **Google Gemini tool calling**, **SQLite + SQLAlchemy 2.0 (async)**, and a Swiss Flat Design **Vanilla JS Chat UI**.

---

## Architecture: LLM Tool-Calling (Function Calling)

Instead of a static intent list and manual state machine, the LLM acts as the dialogue manager:

```text
user message → LLM (with SYSTEM_PROMPT + 8 tool definitions) → LLM decides which tool(s) to call → execute tool in tools.py → LLM formats natural language response + structured UI cards
```

### File Structure

```text
flight-booking-chatbot/
├── main.py            # FastAPI endpoints (/api/chat, /api/health, /)
├── nlu.py             # LLM tool-calling engine + SYSTEM_PROMPT + TOOLS schema + extract_cards()
├── tools.py           # 8 tool functions that call transactions.py
├── transactions.py    # Async SQLAlchemy ACID database queries & transactions
├── models.py          # Flight, Seat, Booking ORM models
├── seed_data.py       # 312 Philippine domestic fare rows + 28,080 seats (1A–15F)
├── config.py          # Settings & environment variables
└── static/
    └── index.html     # Swiss Flat Design single-page chat UI
```

### The 8 Tools (`tools.py`)

1. `search_flights(departure, destination, date, passengers=1, fare_type="saver")` — Searches available Philippine domestic flights (`MNL`, `CEB`, `DAV`, `CAG`, `RTC`).
2. `get_seat_map(flight_id)` — Returns the flight's actual seat inventory. Seeded flights have 90 seats across rows 1–15, with columns A–F.
3. `book_flight(flight_id, seat, fare_type, payment_method, passengers=1, user_name="Guest")` — Atomically locks one seat, processes simulated payment (`GCash`, `Maya`, `Visa`, `Mastercard`, `Over-the-counter`), and creates the booking. Multi-passenger booking is intentionally rejected until the UI supports selecting multiple seats.
4. `cancel_booking(booking_ref)` — Cancels a booking inside an ACID transaction, releases the seat, and calculates the cancellation fee and refund based on fare tier and hours before departure.
5. `change_booking(booking_ref, new_date)` — Verifies eligibility (blocks Saver fares; allows Flex/Business) and returns alternative flights on the same route (or executes an atomic reschedule when `new_flight_id` and `new_seat` are selected).
6. `get_booking(booking_ref)` — Looks up a booking by its 6-character reference code.
7. `get_booking_history(user_name)` — Lists all bookings for a user.
8. `get_flight_status(flight_number, date=None)` — Checks whether a flight (`5J 561`, `PR 1845`, `Z2 711`, etc.) is `on_time`, `delayed` (with delay minutes), or `cancelled`.

---

## Features & Realism

1. **SkyBot Airline Agent Persona & Session Context**
   - Concise, professional, slightly warm tone — like a real Philippine airline chat agent.
   - Asks for the passenger's name on first interaction and uses it in confirmations (`"Your booking, Juan, is confirmed."`).
   - Uses a `0.8s` simulated thinking delay (`await asyncio.sleep(0.8)`), 24-hour time formatting (`14:30`), Philippine Peso formatting (`₱1,299`), and never uses exclamation marks.

2. **Fare Tiers (`Saver`, `Flex`, `Business`)**
   - **Saver**: Base price (e.g. `₱1,299`) · Non-changeable · 50% cancellation fee (`>=24h` before departure) / non-refundable (`<24h`) · `20kg checked + 7kg carry-on`
   - **Flex**: `+₱600` · Free rebooking · 25% cancellation fee · `20kg checked + 7kg carry-on`
   - **Business**: `+₱1,800` · Free rebooking · 10% cancellation fee · `30kg checked + 7kg carry-on`

3. **Interactive 15×6 Seat Selection**
   - 90 seats per flight (`Rows 1–15`, `Seats A–F`) with date-dependent pre-booking.
   - Tapping an open seat selects it. The booking transaction reserves it and records the simulated payment together.

4. **Simulated PH Payment Gateway (`transactions.py`)**
   - Supported methods: **GCash**, **Maya**, **Visa**, **Mastercard**, and **Over-the-counter** (`7-Eleven`, `Cebuana`).
   - Checkout approves valid sample payment details when the seat is available. A declined demo payment rolls back the reservation.
   - On success, renders a flat **PAYMENT RECEIPT** card alongside the **Booking Confirmed** itinerary card.

---

## Running the Application

```bash
cd flight-booking-chatbot
pip install -r requirements.txt
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Open **[http://127.0.0.1:8000](http://127.0.0.1:8000)** in your browser.

On this Windows workstation, you can also start the web app from the project folder with `.\.venv-desk\Scripts\python.exe -m uvicorn main:app`. When the saved timetable has expired, starting either app adds a fresh 14-day demo schedule and keeps earlier flights and reservations.

### Tests

Run the focused regression suite with:

```bash
python -m unittest discover -s tests -v
```

### Environment and administration

Set `GEMINI_API_KEY` in the project's private `.env` file and restart the server. Get a key from [Google AI Studio](https://aistudio.google.com/apikey). Free-form chat connects directly to Google. The default model is `gemini-3.1-flash-lite`, configurable with `GEMINI_MODEL`. Route buttons, seat selection and demo checkout also work without a key.

The seed-reset endpoint is disabled unless `ADMIN_RESET_TOKEN` is configured, then call it with `X-Admin-Token`. CORS defaults to the local development origins and can be changed with `CORS_ORIGINS`.

### Flight schedule CRUD API

When `ADMIN_RESET_TOKEN` is configured, schedule administrators can use the same `X-Admin-Token` header with:

- `GET /api/admin/flights` and `GET /api/admin/flights/{id}` to list or retrieve flights.
- `POST /api/admin/flights` to create a flight and its seats.
- `PATCH /api/admin/flights/{id}` to update schedule, fare, status, or aircraft fields.
- `DELETE /api/admin/flights/{id}` to remove a flight that has no bookings.

The create and update endpoints validate positive prices, valid statuses, and chronological departure/arrival times. Deleting a flight with bookings returns `409 Conflict` so reservation history is preserved.

### Authentication

The chat API requires a bearer token. Register and log in through `/api/auth/register` and `/api/auth/login`, or use the login controls in the web interface. Passwords are stored as salted `scrypt` hashes and tokens expire after 12 hours.

## PyQt flight operations desk

On Windows, double-click **Start Flight Desk.cmd**. It uses the project's native `.venv-desk` Python environment when present, with the configured Ubuntu/WSLg environment as a fallback. The desk shares the chatbot's SQLite database and works without a Gemini key or a running FastAPI server.

To install on another Python desktop environment, run `python -m pip install -r requirements-desktop.txt` and then `python desktop.py`. For the Windows launcher, its Ubuntu environment is at `~/.local/share/skybot-desk/venv`. Inside Ubuntu, create that environment with `python3 -m venv ~/.local/share/skybot-desk/venv`, then install `requirements-desktop.txt` using its Python.

Search by airline, flight number, city or airport code, and narrow the schedule by status. Select a fare row to see its seats, record a delay, or delete it after confirmation. Entries with reservation history are protected. **Add flight** creates a Saver schedule entry and its seat inventory in one transaction.

Run `python tests/verify_desktop.py` in the desktop environment for an isolated GUI check. Use `--evidence <directory>` to save the six window captures. The check seeds a temporary SQLite database.
