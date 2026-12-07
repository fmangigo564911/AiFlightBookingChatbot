# SkyBot flight booking and schedule management

**CS 26 – Software Development Fundamentals · Section 3573 · Third Written Exam**  
**Group:** Matthew Alain Buenviaje and French Clarence Mangigo  
**Prepared:** December 1, 2026  
**Desktop test environment:** Python 3.12.15, PyQt 6.12.1 and Ubuntu on Windows (WSLg).  
**Evidence:** Figures 1–6 are in the companion [screenshot PDF](CS26_Exam3_Buenviaje_Mangigo.pdf).  
**Preparation note:** Codex assisted with implementing the desktop features, running the verification checks and drafting the technical explanations for group review.

## 1. Problem, users and objectives

A passenger might ask whether a flight is delayed while schedule staff are changing its status. If the two interfaces keep separate copies of the schedule, the passenger can receive stale information. SkyBot stores the timetable, seat inventory and reservations in SQLite. The passenger uses the existing web chatbot. Staff use a local PyQt window to maintain individual fare entries in the same database. A flight number can appear more than once on a day because the prototype stores different fares as separate records. Each operation therefore uses the selected record’s database ID.

The desktop work has three objectives: let staff find the correct fare entry, keep the entry and its seats consistent through changes, and show the result of an operation before staff move on to the next one.

| Implemented requirement | Input | Processing | Output |
|---|---|---|---|
| Find a schedule entry | Flight number, airline, city or airport code and optional status | Match text without case sensitivity, then apply the selected status | Matching rows with departure time and fare tier |
| Add a flight | Airline, flight number, route, local times, fare and capacity | Validate the form and insert the flight and seats in one transaction | A new Saver row and one seat record per place |
| Inspect capacity | Selected fare entry | Read and sort its seat records by row number and letter | Read-only seat map with available and booked counts |
| Record a disruption | Selected entry, new status and delay | Update the existing row by ID, then reload the schedule | Status and delay appear in the table |
| Remove an unused entry | Selected entry and confirmation | Check booking history, then delete its seats and the flight together | Refreshed results or an explanation of the refusal |

## 2. Object-oriented design

```text
QMainWindow → FlightDesk             QObject → DatabaseWorker
QDialog → FlightForm, StatusForm, SeatMap
FlightDesk owns the dialogs and sends work to DatabaseWorker.
DatabaseWorker runs schedule and seat functions that use SQLAlchemy models.
Base (DeclarativeBase) → Flight, Seat, Booking, User, AuthToken, TransactionLog
```

| Class | State and methods | Why it exists |
|---|---|---|
| `FlightDesk` | `_flights`, `_visible`, `filter_rows()`, `edit_status()` | Keeps the displayed row tied to its record when the operator filters the schedule. |
| `FlightForm(QDialog)` | City selectors, dates, fare and capacity controls, `accept()` | Collects all the information for a new schedule entry and gives immediate feedback on invalid values. |
| `StatusForm(QDialog)` | Status selector, delay control, `update_values()` | Limits an operational update to the two fields staff intend to change. |
| `SeatMap(QDialog)` | Flight details and a six-column table built in `__init__()` | Renders the actual seat records so a partially filled final row has the right shape. |
| `DatabaseWorker(QObject)` | `_runner`, `execute()`, `finished`, `stop()` | Owns the async event loop on a worker thread and sends results back to the GUI thread. |
| `Flight`, `Seat`, `Booking` | Keys, mapped columns and relationships; `Flight.to_dict()` | Store timetable details, occupancy and reservation history with independent record identities. |

**Objects and constructors.** When Add flight is clicked, `dialog = FlightForm(self)` constructs a fresh form. Its constructor calls `super().__init__(parent)`, assigns controls to that instance and connects their signals. When a valid form is accepted, `FlightCreate` carries the validated input. Later, `Flight(**payload.model_dump())` creates the mapped object that will become a database row.

**Encapsulation.** The window submits a callable through `FlightDesk.run()`. Only the worker manages `_runner` and its shutdown. The leading underscore is a Python convention for internal state. The interface can change how work is scheduled without changing form validation or the SQL queries.

**Inheritance and polymorphism.** Each dialog inherits Qt’s modal behavior. A save action on a status form can use the standard dialog acceptance behavior. In the flight form the same action invokes the overridden `accept()`. The override keeps the form open when the route is invalid, and delegates to the inherited method after building a valid payload. The following lines are from `FlightForm.accept()`:

```python
if self.origin.currentText() == self.destination.currentText():
    self.error.setText("Choose two different cities.")
    return
```

## 3. SQLite schema and persistence

The default database is `flights.db` beside the Python sources. The SQLAlchemy async engine uses the configured `DATABASE_URL`, allowing the verification suite to point the same application at a temporary database. The engine enables SQLite foreign-key enforcement for each connection.

| Table | Keys and representative columns | Role or constraint |
|---|---|---|
| `flights` | `id INTEGER` primary key, `flight_number VARCHAR(32)`, origin and destination strings, departure and arrival datetimes, `price NUMERIC(12,2)`, seat count, fare, status and delay | Parent row for one scheduled fare. A route/departure index supports timetable queries. |
| `seats` | `id INTEGER` primary key, `flight_id INTEGER` foreign key, `seat_number VARCHAR(16)`, `is_booked BOOLEAN` | Many seats belong to one flight. The current model also restricts repeats of a seat number within a flight. |
| `bookings` | `id INTEGER` primary key, unique booking reference, flight and seat foreign keys, user identifier, passenger name, amount, status, creation/cancellation times | Links a reservation to its flight and seat. Current model allows confirmed or cancelled status. |
| `users` | `id VARCHAR(36)` primary key, unique username, password hash, creation time | Stores the chatbot account. |
| `auth_tokens` | Token hash primary key, user foreign key, expiry time | A user can have multiple expiring login sessions. |
| `transaction_log` | Integer primary key, timestamp, action, status, optional user, booking reference and text details | Records booking activity and errors. The user and reference fields here are descriptive values. |

Schema excerpt from the existing project database:

```sql
CREATE TABLE seats (
    id INTEGER NOT NULL,
    flight_id INTEGER NOT NULL,
    seat_number VARCHAR(16) NOT NULL,
    is_booked BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(flight_id) REFERENCES flights (id) ON DELETE CASCADE
)
```

The existing project file predates the model’s unique constraint on `(flight_id, seat_number)`. Fresh databases created from the model have that additional constraint. Adding the constraint to an earlier database would require a migration and a check for duplicate seats.

| Operation | Implemented function | Database behavior |
|---|---|---|
| Create | `schedule_service.create_flight(payload)` | Insert the flight, flush to obtain its ID, insert numbered seats, then commit on successful exit. |
| Read | `list_flights()`, `get_flight(flight_id)`, `transactions.get_flight_seats(flight_id)` | Read timetable rows in departure order, retrieve a single primary key or select the seats with a matching flight ID. |
| Update | `update_flight(flight_id, payload)` | Load by primary key, assign only the supplied fields, validate the resulting route and times, and flush the update. |
| Delete | `delete_flight(flight_id)` | Look up booking history, delete the associated seats and remove the unused flight in one transaction. A booking on that fare row prevents removal. |

The ORM binds the selected flight ID in the seat query. The GUI supplies an ID from the selected row. It never constructs SQL from search-box text.

```python
stmt = select(Seat).where(Seat.flight_id == flight_id)
res = await tx_session.execute(stmt)
```

An `AsyncSessionLocal()` context gives each operation a session. Inside `async with session.begin()`, normal exit commits the transaction and an exception triggers rollback. A flush obtains or checks database values while the surrounding transaction is still open. A missing flight or protected deletion raises `ScheduleError`. The desktop displays the explanation, while the HTTP interface maps the same error to a response status.

## 4. PyQt screens and a complete transaction

The main window puts a search field and status selector above a read-only `QTableWidget`. A result count and action buttons sit below it. Search text changes call `filter_rows()` and selection changes enable the actions for the selected record. Status changes are made in a separate dialog so picking a table row cannot change the schedule. The seat map has its own window with text labels for both occupancy states.

**Creating and verifying a seven-seat flight**

1. Staff click **Add flight**. A `QFormLayout` presents airline and flight number fields, two city selectors, two date/time controls, a fare control and a capacity control.
2. Staff enter SB 703, Manila to Cebu, with seven seats. Save calls `FlightForm.accept()`. Identical cities keep the form open. Arrival must be at least one minute and at most 24 hours after departure.
3. The window emits `requested`. A `DatabaseWorker` on a separate thread calls `create_flight()`. The transaction assigns the flight ID and creates seats 1A–1F and 2A.
4. The worker emits `finished`. The window reloads the committed schedule and displays the added flight number. Searching for `sb 703` finds the entry.
5. Selecting the row and clicking **Seat map** calls `get_flight_seats()`. Row 2 shows only 2A. The PDF records the invalid form, saved entry and resulting map in Figures 2–4.

**Updating and deleting.** Update status enables the minutes field for a delayed flight. Choosing another status stores zero delay minutes. Delete requests confirmation with the selected flight, fare and departure. A refusal leaves the entry available. A confirmed successful removal refreshes the table. Figures 5 and 6 show the same filtered flight before and after removal.

## 5. Test results and debugging

The desktop checks exercised real Qt widgets against a fresh SQLite database on December 1. Direct SQL reads independently verified the stored delay and the absence of the deleted records. A separate eight-test backend run covered the protected API, flight CRUD, login, booking validation and payment rollback.

| ID | Feature and input | Expected result | Observed result | Status and evidence |
|---|---|---|---|---|
| D1 | Start with an empty test database | Seed data and show a usable timetable | 312 fare rows loaded; 28,080 seats seeded | Pass · Fig. 1 |
| D2 | Save Manila → Manila | Display a validation error and keep the form open | The form displayed “Choose two different cities.” | Pass · Fig. 2 |
| D3 | Save SB 703, Manila → Cebu; search for lowercase `sb 703` | Add one row and find it regardless of case | 313 rows in total; search returned exactly one | Pass · Fig. 3 |
| D4 | Open the seat map for capacity 7 | Seven open seats, including 2A | 1A–1F and 2A appeared; the second row had no 2B | Pass · Fig. 4 |
| D5 | Change SB 703 to Delayed, 25 minutes | Persist the delay and move the entry between status filters | SQLite returned `('delayed', 25)`; On time had zero matches and Delayed had one | Pass · Fig. 5 |
| D6 | Choose No in the deletion prompt | Preserve the entry | The selected flight still appeared | Pass · `tests/verify_desktop.py` |
| D7 | Confirm deletion of the same unbooked flight | Remove the flight and its seats | The search returned zero rows; SQLite counts for that flight ID were zero in both tables | Pass · Fig. 6 |
| B1 | Submit a simulated payment configured to fail | Roll back the booking and leave the seat open | The booking call returned `payment_failed`; a fresh seat query returned false for `is_booked` | Pass · `test_payment_failure_rolls_back_seat` |

**Debugging the partial row.** The previous seat generator counted complete rows using integer division by six. With seven requested seats, that calculation produced one full row and skipped 2A. The corrected generator visits each seat index exactly once:

```python
for index in range(payload.total_seats):
    row, column = divmod(index, 6)
    seat_number = f"{row + 1}{'ABCDEF'[column]}"
    session.add(Seat(flight_id=flight.id, seat_number=seat_number))
```

At index 6, `divmod(6, 6)` gives row index 1 and column 0, which produce the label 2A. The backend regression assertion checked the ordered seven labels, and the desktop check verified that the second row had only one occupied cell in the table layout. All seven represented seats were available.

**Reproduction.** In the installed desktop environment, run `python tests/verify_desktop.py --evidence screenshots` to repeat the GUI scenario. It creates its own temporary database. For the backend suite, point `DATABASE_URL` at a separate test SQLite file before running `python -m unittest discover -s tests -v`.

## 6. Conclusion and limitations

Staff can now locate a fare row, change its operating status and verify exactly how many seats a new entry contains. Using the same scheduling functions in the desktop and web API keeps seat creation and deletion rules consistent. The seven-seat case exposed a defect that testing only full rows would have missed.

The project uses simulated flights and payments. Each seeded fare tier has its own inventory, so changing one fare row does not synchronize every fare on the same physical departure. The local desk assumes a trusted workstation with access to the database file. The desk refreshes on demand and after its own writes. The passenger interface remains the web chatbot. A shared physical-flight inventory across fare tiers and automatic refresh across workstations are possible future improvements.

## References

- CS 26, *Exam 3 Student Instructions* and *Sample Technical Documentation*, course materials on Blackboard.
- Project implementation and verification: `desktop.py`, `schedule_service.py`, `models.py`, `transactions.py`, `main.py`, `tests/test_app.py` and `tests/verify_desktop.py`.
- Qt Project. [Signals and Slots](https://doc.qt.io/qt-6/signalsandslots.html).
- SQLAlchemy. [Transactions and Connection Management](https://docs.sqlalchemy.org/en/20/orm/session_transaction.html).
- SQLite. [Foreign Key Support](https://www.sqlite.org/foreignkeys.html).
