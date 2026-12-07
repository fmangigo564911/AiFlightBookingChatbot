# CS 26 Exam 2 – SkyBot Flight Booking Chatbot Technical Documentation

## A. Program Title and Overview

**SkyBot Desk** is a Philippine domestic flight-booking chatbot for passengers who want to search flights, select seats, make a simulated payment, and manage bookings through a web chat interface. The intended users are travelers and reservation staff using a local or deployed web application.

The program is a FastAPI application. A user sends a chat message, the language-model component selects an appropriate reservation tool, and the tool reads or changes data in an SQLite database. The application returns both a natural-language reply and structured data for the web interface, such as flight cards, a seat map, a payment receipt, or a booking confirmation.

## B. Problem Description

Searching schedules and managing reservations manually can require repeated lookups of routes, dates, seat availability, fares, and booking references. SkyBot provides one conversational entry point for these operations and keeps flight, seat, booking, transaction-log, and account data in a persistent database.

### Inputs

- A username and password for registration or login.
- A chat message, such as a request to search for a flight or cancel a booking.
- Tool parameters such as departure city, destination, date, passenger count, seat, fare type, and payment method.
- An optional bearer token for protected chat requests.

### Processing

1. FastAPI validates the HTTP request.
2. Authentication checks the bearer token for `/api/chat`.
3. `nlu.py` sends the conversation and tool definitions to the configured OpenRouter model.
4. `tools.py` validates tool arguments and calls database operations in `transactions.py`.
5. SQLAlchemy runs reads and writes against SQLite. Booking operations use transaction scopes so a failed payment can roll back.

### Outputs

- HTTP status codes and JSON responses.
- Natural-language chatbot replies.
- Flight search results, seat maps, booking details, cancellation quotes, and payment receipts.
- Logs in the application logger and the `transaction_log` database table.

## C. Program Objectives

The program has these specific objectives:

1. Search available Philippine domestic flights by route and exact travel date.
2. Display a 15-row by 6-column seat map and identify available seats.
3. Create one-passenger bookings after validating the seat, fare, and payment method.
4. Keep booking, seat, and transaction records persistent between application runs.
5. Protect chat access with registered accounts, salted password hashes, and expiring bearer tokens.

## D. Program Requirements and Features

### Implemented features

- FastAPI endpoints for the web page, health check, registration, login, chat, and protected seed reset.
- Flight search for supported Philippine domestic routes.
- Saver, Flex, and Business fare calculations.
- Seat lookup and seat availability display.
- One-passenger booking with GCash, Maya, Visa, Mastercard, or over-the-counter payment labels.
- Simulated payment approval or failure. A failed payment returns an error and does not keep the seat booked.
- Booking lookup, booking history, cancellation, and eligible rescheduling tools.
- Flight status values such as `on_time`, `delayed`, and `cancelled`.
- SQLite persistence through asynchronous SQLAlchemy.
- Startup seeding of 312 flights when the database has no flights.

### Assumptions and limitations

- The current seat selector supports one passenger per booking. The program intentionally rejects `passengers != 1` during booking.
- Payment is simulated; no real charge is made.
- The chatbot depends on the configured OpenRouter service for normal natural-language tool selection.
- The seeded data represents a development dataset, not a live airline schedule.
- The reset endpoint is unavailable unless `ADMIN_RESET_TOKEN` is configured.

### Planned enhancements

Multi-seat booking could be added by extending the UI and transaction function to select and lock several seats atomically. A production version would also replace the simulated payment and seeded schedules with real airline and payment-provider integrations.

## E. Program Structure and Modules

```text
flight-booking-chatbot/
├── main.py
├── nlu.py
├── tools.py
├── transactions.py
├── models.py
├── auth.py
├── config.py
├── seed_data.py
├── static/
│   └── index.html
├── tests/
│   └── test_app.py
├── flights.db
└── requirements.txt
```

| File or module | Purpose |
|---|---|
| `main.py` | Creates the FastAPI app, defines HTTP endpoints, validates request models, and serves the frontend. |
| `nlu.py` | Stores session messages, defines the system prompt and tool schemas, calls the language model, and extracts structured cards. |
| `tools.py` | Provides user-facing domain tools such as `search_flights()` and `book_flight()`. It performs input validation before database work. |
| `transactions.py` | Performs asynchronous SQLAlchemy queries and ACID booking, cancellation, seat, payment, and logging transactions. |
| `models.py` | Defines the SQLAlchemy models `Flight`, `Seat`, `Booking`, `TransactionLog`, `User`, and `AuthToken`. |
| `auth.py` | Registers users, hashes passwords with `scrypt`, issues tokens, and authenticates tokens. |
| `config.py` | Loads `.env` settings, database configuration, city aliases, fare rules, and payment aliases. |
| `seed_data.py` | Creates the development schedule and pre-booked seat data. |
| `static/index.html` | Provides the browser chat interface and displays structured response cards. |
| `tests/test_app.py` | Contains the five automated regression tests run for this report. |
| `flights.db` | SQLite database file containing persistent application records. |

For example, `main.py` imports `process_message` from `nlu.py`. `nlu.py` imports `execute_tool` from `tools.py`, while `tools.py` imports transaction helpers such as `tx_create_booking` and `lock_seat_by_number` from `transactions.py`. The lower-level transaction module uses the ORM classes from `models.py`.

## F. Data Structures

### List

The seat map is returned as a list of dictionaries:

```python
seats = await get_flight_seats(int(flight_id))
open_seats = [seat for seat in seats if not seat["is_booked"]]
```

A list fits because seats are an ordered collection that can be sorted and iterated over to build the visual grid. Filtering it produces the currently open seats.

### Tuple

The flight search groups fare rows by a physical flight using a tuple key:

```python
key = (f.flight_number, str(f.departure_time))
grouped.setdefault(key, {})[f.fare_type.lower()] = f
```

A tuple is appropriate because the flight number and departure time together identify a group, and the pair should remain a fixed, hashable key in a dictionary.

### Dictionary

A flight is converted into a dictionary for JSON output:

```python
flight_dict = flight.to_dict(available_seats=free_cnt)
flight_dict["tier_flight_ids"] = {
    fare_type: flight.id for fare_type, flight in tier_map.items()
}
```

A dictionary fits API data because named fields such as `flight_number`, `price`, and `available_seats` must be serialized as JSON key-value pairs. Dictionaries are also used for city aliases, fare rules, and tool arguments.

## G. Functions

| Function | Parameters | Return value | Purpose |
|---|---|---|---|
| `serve_index()` | None | HTML response | Serves `static/index.html`. |
| `health_check()` | None | Dictionary | Returns the service health status. |
| `register_user()` | `username`, `password` | `User` | Validates and stores a new account. |
| `issue_token()` | `username`, `password` | `(User, str)` | Verifies credentials and creates a 12-hour token. |
| `process_message()` | `session_id`, `user_message` | Dictionary | Runs the LLM/tool conversation and returns reply data. |
| `search_flights()` | `departure`, `destination`, `date`, `passengers=1`, `fare_type="saver"` | Dictionary | Validates a request and returns matching flights and fare data. |
| `get_seat_map()` | `flight_id` | Dictionary | Returns seat states and availability counts. |
| `book_flight()` | `flight_id`, `seat`, `fare_type`, `payment_method`, `passengers=1`, `user_name`, `session_id` | Dictionary | Validates inputs and creates an atomic booking. |
| `cancel_booking()` | `booking_ref`, `session_id` | Dictionary | Cancels an authorized booking and returns fee/refund data. |
| `get_booking()` | `booking_ref`, `session_id` | Dictionary | Looks up a booking reference. |
| `get_booking_history()` | `user_name` or session information | Dictionary | Lists a user's bookings. |
| `get_flight_status()` | `flight_number`, optional `date` | Dictionary | Returns status and available-seat information. |

The booking function validates the seat format before changing the database:

```python
if not re.match(r"^(?:1[0-5]|[1-9])[A-F]$", clean_seat):
    return {
        "status": "error",
        "error": "Choose a seat from rows 1–15 and columns A–F.",
    }
```

This prevents values outside the supported 15-by-6 seat layout from reaching the transaction layer. The payment failure path also has a specific result:

```python
except PaymentFailedError:
    return {
        "status": "payment_failed",
        "error": "Payment failed. No charge was made. Try another method?",
    }
```

The exception is converted into a user-readable response, while the transaction scope rolls back the seat and booking changes.

## H. File Handling

The main persistent data file is `flights.db`, an SQLite database. It stores tables for flights, seats, bookings, transaction logs, users, and authentication tokens. SQLAlchemy opens connections for database reads and writes; the program does not use direct text-file modes such as `r`, `w`, or `a`, and it does not use `with open(...)` for application records. The equivalent resource-safety pattern is `async with AsyncSessionLocal() as session` and `async with session.begin()`, which closes the session and commits or rolls back the transaction.

The `.env` file is loaded by `python-dotenv` at startup for configuration such as `OPENROUTER_API_KEY`, `DATABASE_URL`, and `ADMIN_RESET_TOKEN`. If a setting is absent, `config.py` supplies a development default. The program does not silently repair malformed SQLite contents: database or schema errors are handled by the database layer and logged. Malformed JSON tool arguments from the language model are caught with `json.JSONDecodeError` and replaced with empty arguments so normal tool validation can report an input error.

Records persist between runs because they are written to `flights.db`. On startup, `seed_database()` checks whether flights already exist; the test run logged that the database contained 312 flights and skipped reseeding. A configured administrator can explicitly use the reset endpoint to delete and recreate seeded flight data.

## I. Error Handling

Expected input and transaction errors are handled explicitly:

- Invalid usernames or short passwords produce HTTP 400 responses during registration.
- Invalid credentials produce HTTP 401 during login.
- Missing or invalid bearer tokens produce HTTP 401 for chat.
- Unknown cities, same-origin and destination, past dates, and malformed dates return tool-level error dictionaries.
- Invalid seat numbers, missing flight IDs, booked seats, unsupported payment methods, and multi-passenger bookings return clear error messages.
- A missing booking reference is handled by `BookingNotFoundError` or an error result.
- `PaymentFailedError`, `SeatUnavailableError`, and `TransactionError` are caught separately in `book_flight()`.

These are input-validation or expected business failures. Unexpected exceptions are not treated as successful operations: `main.py` logs the exception and returns a generic error response, while `nlu.py` logs failures when the OpenRouter tool-calling process cannot complete. Error details are kept out of the public response when they could expose internal implementation information.

## J. Testing, Debugging, and Results

The command used was:

```text
python -m unittest discover -s tests -v
```

The actual result was **5 tests passed in 0.494 seconds (`OK`)**. The following table records the observed cases from `tests/test_app.py`.

| Test ID | Scenario | Input | Expected result | Actual result | Status |
|---|---|---|---|---|---|
| T1 | Normal health request | `GET /api/health` | HTTP 200 and service status `ok` | HTTP 200; test passed | Pass |
| T2 | Protected endpoint without authentication | `POST /api/chat` with `{"message": "hello"}` and no token | HTTP 401 | HTTP 401 Unauthorized | Pass |
| T3 | Normal registration and login | Unique test username and password `test-password-123` | Registration and login succeed; wrong password is rejected | Registration HTTP 200, login HTTP 200 with token, wrong password HTTP 401 | Pass |
| T4 | Boundary input for unsupported multi-passenger booking | Existing flight, seat `1A`, `passengers=2` | Return an error explaining that multi-passenger booking is unavailable | Returned `status="error"` and a message containing “Multi-passenger” | Pass |
| T5 | Invalid booking reference | `get_booking("ABC123")` | Return an error status rather than inventing a booking | Returned `status="error"` | Pass |
| T6 | Failure and rollback | Payment simulation session `decline_card` using an available seat | Payment failure; seat must remain unbooked | Returned `status="payment_failed"` and the refreshed seat had `is_booked=False` | Pass |

The assignment requires at least five cases; six are included to show both endpoint validation and database behavior.

### Debugging observation

The payment-failure test verifies an important transaction behavior rather than only checking the error message. The application log showed `Booking transaction rolled back` after payment failed. The test then queried the same seat in a new database session and confirmed that it remained unbooked. This verification checks the correction at the database state level: a failed payment does not leave a locked seat or partial booking behind.

## K. Conclusion

SkyBot achieves its main purpose of providing a conversational interface for Philippine domestic flight search and reservation management. Its modular design separates HTTP handling, language-model orchestration, business tools, database transactions, ORM models, authentication, and frontend display. SQLite persistence, input validation, and rollback behavior make the development application consistent across runs.

The main limitations are the simulated payment system, the seeded rather than live schedule, dependence on the external OpenRouter model for normal chat, and one-passenger booking. Future improvements could add multi-seat bookings with a redesigned seat-selection flow and connect the application to live flight and payment services.

## L. References

- Project source files: `main.py`, `nlu.py`, `tools.py`, `transactions.py`, `models.py`, `auth.py`, `config.py`, `seed_data.py`, and `tests/test_app.py`.
- FastAPI documentation: <https://fastapi.tiangolo.com/>
- SQLAlchemy asyncio documentation: <https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html>
- Python `unittest` documentation: <https://docs.python.org/3/library/unittest.html>

This report describes the implementation and test run in this project. Any external assistance or examples should be acknowledged according to the institution's academic-integrity policy.
