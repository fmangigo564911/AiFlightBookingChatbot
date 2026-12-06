from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
import random
import re
import secrets
import string
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from config import CITY_IATA_CODES, FARE_RULES, format_php, logger, normalize_city
from models import AsyncSessionLocal, Booking, Flight, Seat, TransactionLog, utc_now


class TransactionError(Exception):
    """Base exception for booking transaction failures."""


class SeatUnavailableError(TransactionError):
    """Raised when the requested seat is already booked or does not exist."""


class PaymentFailedError(TransactionError):
    """Raised when payment processing fails."""


class BookingNotFoundError(TransactionError):
    """Raised when a booking reference cannot be found."""


def _validate_demo_payment(payment_method: str, payment_details: str | None) -> dict[str, str]:
    """Validate sandbox payment details and return safe, masked receipt values."""
    details = (payment_details or "").strip()
    method = payment_method.lower()
    if not details:
        raise PaymentFailedError(
            "Demo payment details are required. Use the example shown for your selected payment method."
        )

    if method in {"gcash", "maya"}:
        numbers = re.findall(r"\d+", details)
        mobile = next((value for value in numbers if len(value) in (10, 11)), None)
        otp = next((value for value in numbers if len(value) == 6), None)
        if mobile is None or otp != "123456":
            raise PaymentFailedError(
                f"Use a demo {payment_method} number and OTP 123456, for example: 09171234567 / 123456."
            )
        return {"account": f"•••• {mobile[-4:]}", "verification": "OTP verified"}

    if method in {"visa", "mastercard"}:
        compact_details = details.replace(" ", "")
        card_match = re.search(r"(?<!\d)(\d{13,19})(?!\d)", compact_details)
        expiry_match = re.search(r"\b(0[1-9]|1[0-2])\/(\d{2}|\d{4})\b", details)
        cvv_match = re.search(r"\b\d{3,4}\b", details)
        if not card_match or not expiry_match or not cvv_match:
            raise PaymentFailedError(
                f"Use demo {payment_method} details in this format: 4111111111111111 / 12/30 / 123."
            )
        card_number = card_match.group(1)
        checksum = 0
        parity = len(card_number) % 2
        for index, digit in enumerate(map(int, card_number)):
            value = digit * 2 if index % 2 == parity else digit
            checksum += value - 9 if value > 9 else value
        if checksum % 10 != 0:
            raise PaymentFailedError("That demo card number is not valid. Try 4111111111111111.")
        return {"account": f"•••• {card_number[-4:]}", "verification": "3-D Secure approved"}

    if "over-the-counter" in method:
        if len(details) < 2:
            raise PaymentFailedError("Enter the payer name for the over-the-counter demo payment.")
        return {"account": "OTC payment slip", "verification": "Payment instructions issued"}

    raise PaymentFailedError("Unsupported demo payment method.")


def generate_booking_ref(length: int = 6) -> str:
    """Generate a 6-character uppercase alphanumeric booking reference."""
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


async def generate_unique_booking_ref(session: AsyncSession, length: int = 6) -> str:
    """Generate a 6-character uppercase alphanumeric booking reference guaranteed unique in `bookings`."""
    for _ in range(25):
        candidate = generate_booking_ref(length)
        res = await session.execute(select(Booking.id).where(Booking.booking_ref == candidate))
        if res.scalar_one_or_none() is None:
            return candidate
    raise TransactionError("Could not generate a unique booking reference.")


@asynccontextmanager
async def _transaction_scope(session: AsyncSession | None = None, *, reserve_write: bool = False):
    """
    Provide an ACID transaction scope using `async with session.begin():`.
    If an active session already in a transaction is supplied, participates in that transaction
    so any exception rolls back the entire enclosing transaction.
    """
    if session is not None:
        if session.in_transaction():
            yield session
        else:
            async with session.begin():
                if reserve_write:
                    await session.execute(text("BEGIN IMMEDIATE"))
                yield session
    else:
        async with AsyncSessionLocal() as own_session:
            async with own_session.begin():
                if reserve_write:
                    await own_session.execute(text("BEGIN IMMEDIATE"))
                yield own_session


async def log_transaction(
    action: str,
    status: str,
    user_id: str | None = None,
    booking_ref: str | None = None,
    details: str | None = None,
    session: AsyncSession | None = None,
) -> TransactionLog:
    """Record an entry in the `transaction_log` table."""
    async with _transaction_scope(session) as tx_session:
        entry = TransactionLog(
            action=action,
            user_id=user_id,
            booking_ref=booking_ref,
            status=status,
            details=details,
        )
        tx_session.add(entry)
        await tx_session.flush()
        logger.info(
            "TransactionLog | action=%s status=%s user=%s ref=%s details=%s",
            action,
            status,
            user_id,
            booking_ref,
            details,
        )
        return entry


def _parse_date_arg(date_val: str | date | datetime | None) -> date | None:
    if date_val is None:
        return None
    if isinstance(date_val, datetime):
        return date_val.date()
    if isinstance(date_val, date):
        return date_val
    if isinstance(date_val, str):
        cleaned = date_val.strip()
        if not cleaned:
            return None
        return datetime.strptime(cleaned[:10], "%Y-%m-%d").date()
    return None


def _seat_sort_key(seat_number: str) -> tuple[int, str]:
    match = re.match(r"^(\d+)([A-Za-z]+)$", seat_number.strip())
    if match:
        return int(match.group(1)), match.group(2).upper()
    return (999, seat_number)


async def get_flight_seats(
    flight_id: int,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """
    Query all seats for a flight and return them sorted in a 15x6 grid order (1A, 1B, 1C .. 15D, 15E, 15F).
    """
    async with _transaction_scope(session) as tx_session:
        stmt = select(Seat).where(Seat.flight_id == flight_id)
        res = await tx_session.execute(stmt)
        seats = list(res.scalars().all())
        seats.sort(key=lambda s: _seat_sort_key(s.seat_number))
        return [
            {
                "id": s.id,
                "flight_id": s.flight_id,
                "seat_number": s.seat_number,
                "is_booked": bool(s.is_booked),
            }
            for s in seats
        ]


async def get_flight_by_id(
    flight_id: int,
    session: AsyncSession | None = None,
) -> dict[str, Any] | None:
    """Return a flight dictionary enriched with available_seats for a given flight_id."""
    async with _transaction_scope(session) as tx_session:
        res = await tx_session.execute(select(Flight).where(Flight.id == flight_id))
        flight = res.scalar_one_or_none()
        if flight is None:
            return None
        free_res = await tx_session.execute(
            select(Seat).where(Seat.flight_id == flight.id, Seat.is_booked.is_(False))
        )
        free_seats = list(free_res.scalars().all())
        free_seats.sort(key=lambda s: _seat_sort_key(s.seat_number))
        flight_dict = flight.to_dict(available_seats=len(free_seats))
        if free_seats:
            flight_dict["next_seat_id"] = free_seats[0].id
            flight_dict["next_seat_number"] = free_seats[0].seat_number
        return flight_dict


async def search_flights(
    departure: str | None = None,
    destination: str | None = None,
    date: str | date | datetime | None = None,
    passengers: int = 1,
    include_sold_out: bool = False,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """
    Search flights matching departure city, destination city, and date.
    Returns flight dictionaries enriched with available_seats, status, and fare tier prices.
    """
    passengers = max(1, int(passengers or 1))
    dep_norm = normalize_city(departure) or (departure.strip() if departure else None)
    dest_norm = normalize_city(destination) or (destination.strip() if destination else None)
    target_date = _parse_date_arg(date)

    async with _transaction_scope(session) as tx_session:
        stmt = select(Flight).where(Flight.departure_time > datetime.now()).order_by(Flight.departure_time.asc())
        if dep_norm:
            stmt = stmt.where(func.lower(Flight.departure_city) == dep_norm.lower())
        if dest_norm:
            stmt = stmt.where(func.lower(Flight.destination_city) == dest_norm.lower())
        if target_date:
            stmt = stmt.where(func.date(Flight.departure_time) == target_date.isoformat())

        result = await tx_session.execute(stmt)
        flights = list(result.scalars().all())
        if not flights:
            await log_transaction(
                action="SEARCH_FLIGHTS",
                status="SUCCESS",
                details=f"dep={dep_norm}, dest={dest_norm}, date={target_date}, passengers={passengers}, results=0",
                session=tx_session,
            )
            return []

        # Bulk count open seats per flight_id in a single SQL query (instead of N+1 queries)
        flight_ids = [f.id for f in flights]
        cnt_stmt = (
            select(Seat.flight_id, func.count(Seat.id))
            .where(Seat.flight_id.in_(flight_ids), Seat.is_booked.is_(False))
            .group_by(Seat.flight_id)
        )
        cnt_res = await tx_session.execute(cnt_stmt)
        open_counts = {row[0]: int(row[1]) for row in cnt_res.fetchall()}

        # Group sibling fare-tier rows by (flight_number, departure_time) so each physical flight appears once
        grouped: dict[tuple[str, str], dict[str, Flight]] = {}
        for f in flights:
            key = (f.flight_number, str(f.departure_time))
            grouped.setdefault(key, {})[(f.fare_type or "saver").lower()] = f

        matching_flights: list[dict[str, Any]] = []
        for (_fnum, _dt), tier_map in grouped.items():
            primary = tier_map.get("saver") or tier_map.get("flex") or next(iter(tier_map.values()))
            free_cnt = open_counts.get(primary.id, 0)
            if free_cnt >= passengers or include_sold_out:
                flight_dict = primary.to_dict(available_seats=free_cnt)
                if "saver" in tier_map:
                    flight_dict["saver_price"] = round(float(tier_map["saver"].price))
                    flight_dict["price"] = float(flight_dict["saver_price"])
                if "flex" in tier_map:
                    flight_dict["flex_price"] = round(float(tier_map["flex"].price))
                if "business" in tier_map:
                    flight_dict["business_price"] = round(float(tier_map["business"].price))
                flight_dict["tier_flight_ids"] = {k: v.id for k, v in tier_map.items()}
                matching_flights.append(flight_dict)

        await log_transaction(
            action="SEARCH_FLIGHTS",
            status="SUCCESS",
            details=(
                f"dep={dep_norm}, dest={dest_norm}, date={target_date}, "
                f"passengers={passengers}, results={len(matching_flights)}"
            ),
            session=tx_session,
        )
        return matching_flights


async def lock_seat_by_number(
    flight_id: int,
    seat_number: str,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """
    Lock a specific seat by seat_number inside an ACID transaction:
    `SELECT * FROM seats WHERE flight_id = ? AND seat_number = ? AND is_booked = 0` (FOR UPDATE)
    """
    clean_seat = (seat_number or "").strip().upper()
    if not clean_seat:
        raise SeatUnavailableError("Seat number is required.")

    async with _transaction_scope(session) as tx_session:
        stmt = (
            select(Seat)
            .where(
                Seat.flight_id == flight_id,
                func.upper(Seat.seat_number) == clean_seat,
                Seat.is_booked.is_(False),
            )
            .with_for_update()
        )
        res = await tx_session.execute(stmt)
        seat = res.scalar_one_or_none()
        if seat is None:
            raise SeatUnavailableError(
                f"Seat {clean_seat} on flight {flight_id} is unavailable or already booked."
            )

        seat.is_booked = True
        await tx_session.flush()

        await log_transaction(
            action="LOCK_SEAT",
            status="SUCCESS",
            details=f"flight_id={flight_id}, seat_id={seat.id}, seat_number={seat.seat_number}",
            session=tx_session,
        )
        return {
            "id": seat.id,
            "flight_id": seat.flight_id,
            "seat_number": seat.seat_number,
            "is_booked": True,
        }


async def unlock_seat_if_unconfirmed(
    flight_id: int,
    seat_number: str | None = None,
    seat_id: int | None = None,
    session: AsyncSession | None = None,
) -> None:
    """
    Release a temporarily locked seat if the user backs out before confirming payment
    (only if no confirmed booking is attached to that seat).
    """
    if not seat_number and seat_id is None:
        return

    async with _transaction_scope(session) as tx_session:
        if seat_id is not None:
            stmt = select(Seat).where(Seat.id == seat_id, Seat.flight_id == flight_id).with_for_update()
        else:
            stmt = (
                select(Seat)
                .where(
                    Seat.flight_id == flight_id,
                    func.upper(Seat.seat_number) == str(seat_number).strip().upper(),
                )
                .with_for_update()
            )
        res = await tx_session.execute(stmt)
        seat = res.scalar_one_or_none()
        if seat is None or not seat.is_booked:
            return

        active_res = await tx_session.execute(
            select(Booking).where(Booking.seat_id == seat.id, Booking.status == "confirmed")
        )
        if active_res.scalar_one_or_none() is None:
            seat.is_booked = False
            await tx_session.flush()
            await log_transaction(
                action="UNLOCK_SEAT",
                status="SUCCESS",
                details=f"flight_id={flight_id}, seat_number={seat.seat_number}",
                session=tx_session,
            )


async def lock_seat(
    flight_id: int,
    seat_id: int | None = None,
    session: AsyncSession | None = None,
) -> Seat:
    """
    Acquire a pessimistic lock (`SELECT ... FOR UPDATE`) on a seat for the given flight
    and mark it as booked. Raises SeatUnavailableError if the seat is already booked or missing.
    """
    async with _transaction_scope(session) as tx_session:
        if seat_id is not None:
            stmt = (
                select(Seat)
                .where(Seat.id == seat_id, Seat.flight_id == flight_id)
                .with_for_update()
            )
        else:
            stmt = (
                select(Seat)
                .where(Seat.flight_id == flight_id, Seat.is_booked.is_(False))
                .order_by(Seat.id.asc())
                .limit(1)
                .with_for_update()
            )

        result = await tx_session.execute(stmt)
        seat = result.scalar_one_or_none()

        if seat is None:
            raise SeatUnavailableError(
                f"No matching seat found for flight_id={flight_id}, seat_id={seat_id}."
            )
        if seat.is_booked:
            raise SeatUnavailableError(
                f"Seat {seat.seat_number} (id={seat.id}) on flight {flight_id} is already booked."
            )

        seat.is_booked = True
        await tx_session.flush()

        await log_transaction(
            action="LOCK_SEAT",
            status="SUCCESS",
            details=f"flight_id={flight_id}, seat_id={seat.id}, seat_number={seat.seat_number}",
            session=tx_session,
        )
        return seat


async def process_payment(
    amount: float,
    user_id: str,
    payment_method: str = "GCash",
    payment_details: str | None = None,
    booking_ref: str | None = None,
    simulate_random_failure: bool = True,
    validate_demo_details: bool = True,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """
    Simulated PH payment flow supporting GCash, Maya, Visa, Mastercard, and Over-the-counter.
    - 85% random success rate when `simulate_random_failure=True`
    - On failure: raises PaymentFailedError("Payment failed. No charge was made. Try another method?")
    - On success: returns a payment receipt dictionary.
    """
    async with _transaction_scope(session) as tx_session:
        if amount is None or float(amount) <= 0:
            raise PaymentFailedError(f"Invalid payment amount: {amount}")
        if str(user_id).strip().lower() == "decline_card":
            raise PaymentFailedError("Payment failed. No charge was made. Try another method?")
        payment_verification = (
            _validate_demo_payment(payment_method, payment_details)
            if validate_demo_details
            else {"account": "•••• DEMO", "verification": "Sandbox payment approved"}
        )
        if simulate_random_failure and random.random() > 0.85:
            raise PaymentFailedError("Payment failed. No charge was made. Try another method?")

        tx_id = f"PAY-{secrets.token_hex(4).upper()}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        is_otc = "over-the-counter" in payment_method.lower()

        await log_transaction(
            action="PROCESS_PAYMENT",
            status="SUCCESS",
            user_id=user_id,
            booking_ref=booking_ref,
            details=(
                f"method={payment_method}, amount=₱{float(amount):,.2f}, "
                f"account={payment_verification['account']}, gateway_tx={tx_id}"
            ),
            session=tx_session,
        )
        return {
            "status": "SUCCESS",
            "transaction_id": tx_id,
            "booking_ref": booking_ref,
            "method": payment_method,
            "amount": round(float(amount), 2),
            "amount_formatted": f"₱{float(amount):,.2f}",
            "date": now_str,
            "user_id": user_id,
            "otc_note": "Allow up to 24h for over-the-counter payment posting." if is_otc else None,
            "account": payment_verification["account"],
            "verification": payment_verification["verification"],
            "demo_mode": True,
        }


async def create_booking(
    user_id: str,
    flight_id: int,
    seat_id: int | None,
    amount: float,
    booking_ref: str | None = None,
    passenger_name: str | None = None,
    fare_type: str = "Saver",
    payment_method: str = "GCash",
    payment_details: str | None = None,
    prelocked_by_session: bool = False,
    simulate_random_failure: bool = True,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """
    ACID booking creation with unique 6-char `booking_ref` and idempotency.
    All steps run inside `async with session.begin():`.
    If payment fails, the booking transaction rolls back (keeping the user's prelocked seat if they want to try another payment method).
    """
    try:
        async with _transaction_scope(session, reserve_write=True) as tx_session:
            if booking_ref:
                ref = booking_ref.strip().upper()
                existing_stmt = select(Booking).where(Booking.booking_ref == ref)
                existing_res = await tx_session.execute(existing_stmt)
                existing_booking = existing_res.scalar_one_or_none()
                if existing_booking is not None:
                    flight_res = await tx_session.execute(
                        select(Flight).where(Flight.id == existing_booking.flight_id)
                    )
                    flight_obj = flight_res.scalar_one()
                    seat_res = await tx_session.execute(
                        select(Seat).where(Seat.id == existing_booking.seat_id)
                    )
                    seat_obj = seat_res.scalar_one()
                    await log_transaction(
                        action="CREATE_BOOKING_IDEMPOTENT",
                        status="SUCCESS",
                        user_id=user_id,
                        booking_ref=ref,
                        details=f"Returned existing booking for ref={ref}",
                        session=tx_session,
                    )
                    return _format_booking_dict(existing_booking, flight_obj, seat_obj)
            else:
                ref = await generate_unique_booking_ref(tx_session)

            # Verify flight exists
            flight_stmt = select(Flight).where(Flight.id == flight_id)
            flight_res = await tx_session.execute(flight_stmt)
            flight_obj = flight_res.scalar_one_or_none()
            if flight_obj is None:
                raise TransactionError(f"Flight {flight_id} does not exist.")
            if flight_obj.status == "cancelled":
                raise TransactionError(f"Flight {flight_obj.flight_number} is cancelled.")
            if flight_obj.departure_time <= datetime.now():
                raise TransactionError("This flight has already departed.")

            # Lock seat (SELECT ... FOR UPDATE)
            seat_obj: Seat | None = None
            if seat_id is not None:
                seat_check = await tx_session.execute(
                    select(Seat)
                    .where(Seat.id == seat_id, Seat.flight_id == flight_id)
                    .with_for_update()
                )
                candidate = seat_check.scalar_one_or_none()
                if candidate is None:
                    raise SeatUnavailableError(
                        f"Seat {seat_id} does not exist on flight {flight_id}."
                    )
                if not candidate.is_booked:
                    seat_obj = await lock_seat(flight_id, seat_id, session=tx_session)
                else:
                    active_b_res = await tx_session.execute(
                        select(Booking).where(
                            Booking.seat_id == seat_id,
                            Booking.status == "confirmed",
                        )
                    )
                    if active_b_res.scalar_one_or_none() is not None:
                        raise SeatUnavailableError(
                            f"Seat {candidate.seat_number} is already booked."
                        )
                    if not prelocked_by_session and candidate not in tx_session.dirty:
                        raise SeatUnavailableError(
                            f"Seat {candidate.seat_number} on flight {flight_obj.flight_number} is already booked."
                        )
                    seat_obj = candidate
            else:
                seat_obj = await lock_seat(flight_id, None, session=tx_session)

            # Process payment inside the same transaction
            receipt = await process_payment(
                amount=amount,
                user_id=user_id,
                payment_method=payment_method,
                payment_details=payment_details,
                booking_ref=ref,
                simulate_random_failure=simulate_random_failure,
                session=tx_session,
            )

            # Create Booking record
            booking = Booking(
                booking_ref=ref,
                user_id=user_id,
                passenger_name=passenger_name,
                flight_id=flight_obj.id,
                seat_id=seat_obj.id,
                fare_type=fare_type or "Saver",
                payment_method=payment_method or "GCash",
                amount=round(float(amount), 2),
                status="confirmed",
            )
            tx_session.add(booking)
            await tx_session.flush()

            await log_transaction(
                action="CREATE_BOOKING",
                status="SUCCESS",
                user_id=user_id,
                booking_ref=ref,
                details=(
                    f"flight={flight_obj.flight_number}, seat={seat_obj.seat_number}, "
                    f"fare={fare_type}, method={payment_method}, amount=₱{booking.amount:,.2f}"
                ),
                session=tx_session,
            )

            out = _format_booking_dict(booking, flight_obj, seat_obj, receipt["transaction_id"])
            out["payment_receipt"] = receipt
            return out

    except Exception as exc:
        logger.error("Booking transaction rolled back for user=%s: %s", user_id, exc)
        if session is None:
            try:
                await log_transaction(
                    action="CREATE_BOOKING",
                    status="ROLLED_BACK",
                    user_id=user_id,
                    booking_ref=booking_ref,
                    details=f"Transaction failed and rolled back: {exc}",
                )
            except Exception:
                pass
        raise


async def reschedule_booking(
    booking_ref: str,
    new_flight_id: int,
    new_seat_number: str,
    new_amount: float | None = None,
    payment_method: str | None = None,
    user_id: str | None = None,
    prelocked_new_seat: bool = False,
    simulate_random_failure: bool = False,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """
    Execute an ATOMIC reschedule transaction inside `async with session.begin():`:
    1. Release old seat (`old_seat.is_booked = False`)
    2. Lock new seat (`new_seat.is_booked = True`)
    3. Update booking record (`flight_id`, `seat_id`, `amount`, `status = "confirmed"`)
    4. Log `action="reschedule"`
    On failure: full rollback, old seat remains locked, old booking unchanged.
    """
    clean_ref = (booking_ref or "").strip().upper()
    clean_seat = (new_seat_number or "").strip().upper()
    if not clean_ref or not clean_seat:
        raise TransactionError("Both booking_ref and new_seat_number are required to reschedule.")

    try:
        async with _transaction_scope(session, reserve_write=True) as tx_session:
            b_stmt = (
                select(Booking)
                .where(func.upper(Booking.booking_ref) == clean_ref)
                .with_for_update()
            )
            b_res = await tx_session.execute(b_stmt)
            booking = b_res.scalar_one_or_none()
            if booking is None:
                raise BookingNotFoundError(f"Booking '{clean_ref}' not found.")

            old_flight_res = await tx_session.execute(
                select(Flight).where(Flight.id == booking.flight_id)
            )
            old_flight = old_flight_res.scalar_one()

            old_seat_res = await tx_session.execute(
                select(Seat).where(Seat.id == booking.seat_id).with_for_update()
            )
            old_seat = old_seat_res.scalar_one()

            new_flight_res = await tx_session.execute(
                select(Flight).where(Flight.id == new_flight_id)
            )
            new_flight = new_flight_res.scalar_one_or_none()
            if new_flight is None:
                raise TransactionError(f"Target flight {new_flight_id} does not exist.")
            if booking.status != "confirmed" or new_flight.status == "cancelled":
                raise TransactionError("A cancelled booking or flight cannot be rescheduled.")
            if new_flight.departure_time <= datetime.now() or old_flight.departure_time <= datetime.now():
                raise TransactionError("A departed flight cannot be rescheduled.")
            if (old_flight.departure_city, old_flight.destination_city) != (new_flight.departure_city, new_flight.destination_city):
                raise TransactionError("Choose a flight on the original route.")

            old_snapshot = {
                "flight_id": old_flight.id,
                "airline": old_flight.airline,
                "flight_number": old_flight.flight_number,
                "departure_city": old_flight.departure_city,
                "destination_city": old_flight.destination_city,
                "departure_time": old_flight.departure_time.strftime("%Y-%m-%d %H:%M"),
                "seat_number": old_seat.seat_number,
                "amount": round(float(booking.amount), 2),
            }

            # 1. Release old seat
            old_seat.is_booked = False

            # 2. Lock new seat
            new_seat_stmt = (
                select(Seat)
                .where(
                    Seat.flight_id == new_flight.id,
                    func.upper(Seat.seat_number) == clean_seat,
                )
                .with_for_update()
            )
            new_seat_res = await tx_session.execute(new_seat_stmt)
            new_seat = new_seat_res.scalar_one_or_none()
            if new_seat is None:
                raise SeatUnavailableError(
                    f"Seat {clean_seat} does not exist on flight {new_flight.flight_number}."
                )

            if new_seat.is_booked and new_seat.id != old_seat.id:
                other_b = await tx_session.execute(
                    select(Booking).where(
                        Booking.seat_id == new_seat.id,
                        Booking.status == "confirmed",
                        Booking.id != booking.id,
                    )
                )
                if other_b.scalar_one_or_none() is not None or not prelocked_new_seat:
                    raise SeatUnavailableError(
                        f"Seat {clean_seat} on {new_flight.flight_number} is already booked."
                    )

            new_seat.is_booked = True

            target_price = round(float(new_amount if new_amount is not None else new_flight.price), 2)
            price_diff = round(target_price - old_snapshot["amount"], 2)
            receipt = None
            if price_diff > 0:
                receipt = await process_payment(
                    amount=price_diff,
                    user_id=user_id or booking.user_id,
                    payment_method=payment_method or booking.payment_method or "GCash",
                    booking_ref=booking.booking_ref,
                    simulate_random_failure=simulate_random_failure,
                    validate_demo_details=False,
                    session=tx_session,
                )

            # 3. Update booking record
            booking.flight_id = new_flight.id
            booking.seat_id = new_seat.id
            booking.amount = target_price
            booking.status = "confirmed"
            await tx_session.flush()

            # 4. Log reschedule
            await log_transaction(
                action="reschedule",
                status="SUCCESS",
                user_id=user_id or booking.user_id,
                booking_ref=booking.booking_ref,
                details=(
                    f"old_ref={booking.booking_ref}, new_ref={booking.booking_ref}, "
                    f"old={old_snapshot['flight_number']}({old_snapshot['seat_number']}) -> "
                    f"new={new_flight.flight_number}({new_seat.seat_number}), diff=₱{price_diff:+,.2f}"
                ),
                session=tx_session,
            )

            updated_dict = _format_booking_dict(booking, new_flight, new_seat)
            diff_card = {
                "booking_ref": booking.booking_ref,
                "route": f"{CITY_IATA_CODES.get(new_flight.departure_city, new_flight.departure_city)} → {CITY_IATA_CODES.get(new_flight.destination_city, new_flight.destination_city)}",
                "old_airline": old_snapshot["airline"],
                "old_flight_number": old_snapshot["flight_number"],
                "old_departure_time": old_snapshot["departure_time"],
                "old_seat_number": old_snapshot["seat_number"],
                "old_amount": old_snapshot["amount"],
                "new_airline": new_flight.airline,
                "new_flight_number": new_flight.flight_number,
                "new_departure_time": new_flight.departure_time.strftime("%Y-%m-%d %H:%M"),
                "new_seat_number": new_seat.seat_number,
                "new_amount": target_price,
                "price_diff": price_diff,
                "status": "CONFIRMED",
            }
            return {
                "booking": updated_dict,
                "reschedule_confirmation": diff_card,
                "payment_receipt": receipt,
            }

    except Exception as exc:
        logger.error("Reschedule transaction rolled back for ref=%s: %s", clean_ref, exc)
        if session is None:
            try:
                await log_transaction(
                    action="reschedule",
                    status="ROLLED_BACK",
                    user_id=user_id,
                    booking_ref=clean_ref,
                    details=f"Reschedule rolled back: {exc}",
                )
            except Exception:
                pass
        raise


def calculate_cancellation_quote(booking_dict: dict[str, Any]) -> dict[str, Any]:
    """
    Calculate cancellation fee and refund based on `fare_type` and hours until departure:
    - Saver < 24h before departure: 100% fee (non-refundable)
    - Saver >= 24h before departure: 50% fee
    - Flex: 25% fee
    - Business: 10% fee
    """
    fare_type = str(booking_dict.get("fare_type") or "Saver").capitalize()
    amount = float(booking_dict.get("amount") or 0.0)
    dep_str = str(booking_dict.get("departure_time") or "")
    try:
        dep_dt = datetime.strptime(dep_str[:16], "%Y-%m-%d %H:%M")
        hours_until = (dep_dt - datetime.now()).total_seconds() / 3600.0
    except Exception:
        hours_until = 48.0

    if fare_type == "Saver" and hours_until < 24.0:
        return {
            "fare_type": fare_type,
            "hours_until_departure": round(hours_until, 1),
            "non_refundable_24h": True,
            "fee_rate": 1.0,
            "fee_percent": 100,
            "fee": round(amount),
            "refund": 0,
            "payment_method": booking_dict.get("payment_method") or "GCash",
        }

    rate = 0.50 if fare_type == "Saver" else (0.10 if fare_type == "Business" else 0.25)
    fee = round(amount * rate)
    refund = max(0, round(amount - fee))
    return {
        "fare_type": fare_type,
        "hours_until_departure": round(hours_until, 1),
        "non_refundable_24h": False,
        "fee_rate": rate,
        "fee_percent": int(round(rate * 100)),
        "fee": fee,
        "refund": refund,
        "payment_method": booking_dict.get("payment_method") or "GCash",
    }


async def cancel_booking(
    booking_ref: str,
    user_id: str | None = None,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """
    Cancel a confirmed booking inside an ACID transaction (`async with session.begin():`):
        seat.is_booked = False
        booking.status = "cancelled"
        booking.cancellation_fee = fee
        booking.refund_amount = amount - fee
    """
    clean_ref = (booking_ref or "").strip().upper()
    if not clean_ref:
        raise BookingNotFoundError("Booking reference is required.")

    try:
        async with _transaction_scope(session, reserve_write=True) as tx_session:
            stmt = (
                select(Booking)
                .where(func.upper(Booking.booking_ref) == clean_ref)
                .with_for_update()
            )
            res = await tx_session.execute(stmt)
            booking = res.scalar_one_or_none()
            if booking is None:
                raise BookingNotFoundError(f"No booking found with reference '{clean_ref}'.")

            flight_res = await tx_session.execute(
                select(Flight).where(Flight.id == booking.flight_id)
            )
            flight_obj = flight_res.scalar_one()

            seat_res = await tx_session.execute(
                select(Seat).where(Seat.id == booking.seat_id).with_for_update()
            )
            seat_obj = seat_res.scalar_one()

            if booking.status == "cancelled":
                out = _format_booking_dict(booking, flight_obj, seat_obj)
                out["already_cancelled"] = True
                return out

            temp_dict = _format_booking_dict(booking, flight_obj, seat_obj)
            quote = calculate_cancellation_quote(temp_dict)
            fee = float(quote["fee"])
            refund = float(quote["refund"])

            # Atomic update
            seat_obj.is_booked = False
            booking.status = "cancelled"
            booking.cancellation_fee = fee
            booking.refund_amount = refund
            booking.cancelled_at = utc_now()
            await tx_session.flush()

            await log_transaction(
                action="CANCEL_BOOKING",
                status="SUCCESS",
                user_id=user_id or booking.user_id,
                booking_ref=booking.booking_ref,
                details=(
                    f"Released seat {seat_obj.seat_number} on {flight_obj.flight_number}; "
                    f"fee={format_php(fee)} ({quote['fee_percent']}%), refunded={format_php(refund)}"
                ),
                session=tx_session,
            )

            out = _format_booking_dict(booking, flight_obj, seat_obj)
            out["already_cancelled"] = False
            out["cancellation_quote"] = quote
            return out

    except Exception as exc:
        logger.error("Cancel booking failed for ref=%s: %s", clean_ref, exc)
        if session is None:
            try:
                await log_transaction(
                    action="CANCEL_BOOKING",
                    status="FAILED",
                    user_id=user_id,
                    booking_ref=clean_ref,
                    details=str(exc),
                )
            except Exception:
                pass
        raise


async def get_booking_by_ref(
    booking_ref: str,
    session: AsyncSession | None = None,
) -> dict[str, Any] | None:
    """Look up a booking by its 6-character booking reference."""
    clean_ref = (booking_ref or "").strip().upper()
    if not clean_ref:
        return None

    async with _transaction_scope(session) as tx_session:
        stmt = select(Booking).where(func.upper(Booking.booking_ref) == clean_ref)
        res = await tx_session.execute(stmt)
        booking = res.scalar_one_or_none()
        if booking is None:
            return None

        flight_res = await tx_session.execute(select(Flight).where(Flight.id == booking.flight_id))
        flight_obj = flight_res.scalar_one()
        seat_res = await tx_session.execute(select(Seat).where(Seat.id == booking.seat_id))
        seat_obj = seat_res.scalar_one()

        await log_transaction(
            action="CHECK_BOOKING",
            status="SUCCESS",
            user_id=booking.user_id,
            booking_ref=booking.booking_ref,
            details=f"Status={booking.status}",
            session=tx_session,
        )
        return _format_booking_dict(booking, flight_obj, seat_obj)


async def get_user_bookings(
    user_id: str,
    limit: int = 5,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """
    Query up to `limit` most recent bookings for a user:
    `SELECT * FROM bookings WHERE user_id = ? ORDER BY created_at DESC LIMIT 5`
    """
    async with _transaction_scope(session) as tx_session:
        stmt = (
            select(Booking)
            .where(Booking.user_id == user_id)
            .order_by(Booking.created_at.desc(), Booking.id.desc())
            .limit(limit)
        )
        res = await tx_session.execute(stmt)
        bookings = res.scalars().all()

        history: list[dict[str, Any]] = []
        for b in bookings:
            f_res = await tx_session.execute(select(Flight).where(Flight.id == b.flight_id))
            flight_obj = f_res.scalar_one()
            s_res = await tx_session.execute(select(Seat).where(Seat.id == b.seat_id))
            seat_obj = s_res.scalar_one()
            history.append(_format_booking_dict(b, flight_obj, seat_obj))

        await log_transaction(
            action="MY_BOOKINGS",
            status="SUCCESS",
            user_id=user_id,
            details=f"returned={len(history)}",
            session=tx_session,
        )
        return history


async def get_latest_user_booking(
    user_id: str,
    only_confirmed: bool = False,
    session: AsyncSession | None = None,
) -> dict[str, Any] | None:
    """Return the most recent booking for a given session/user_id."""
    async with _transaction_scope(session) as tx_session:
        stmt = select(Booking).where(Booking.user_id == user_id)
        if only_confirmed:
            stmt = stmt.where(Booking.status == "confirmed")
        stmt = stmt.order_by(Booking.created_at.desc(), Booking.id.desc()).limit(1)
        res = await tx_session.execute(stmt)
        booking = res.scalar_one_or_none()
        if booking is None:
            return None

        flight_res = await tx_session.execute(select(Flight).where(Flight.id == booking.flight_id))
        flight_obj = flight_res.scalar_one()
        seat_res = await tx_session.execute(select(Seat).where(Seat.id == booking.seat_id))
        seat_obj = seat_res.scalar_one()
        return _format_booking_dict(booking, flight_obj, seat_obj)


def _format_booking_dict(
    booking: Booking,
    flight: Flight,
    seat: Seat,
    payment_tx_id: str | None = None,
) -> dict[str, Any]:
    dep_dt = (
        flight.departure_time
        if isinstance(flight.departure_time, datetime)
        else datetime.fromisoformat(str(flight.departure_time))
    )
    arr_dt = (
        flight.arrival_time
        if isinstance(flight.arrival_time, datetime)
        else datetime.fromisoformat(str(flight.arrival_time))
    )
    checkin_dt = dep_dt - timedelta(hours=2)

    dep_str = dep_dt.strftime("%Y-%m-%d %H:%M")
    arr_str = arr_dt.strftime("%Y-%m-%d %H:%M")
    date_str = dep_dt.strftime("%Y-%m-%d")
    dep_24h = dep_dt.strftime("%H:%M")
    arr_24h = arr_dt.strftime("%H:%M")
    checkin_24h = checkin_dt.strftime("%H:%M")

    created_str = (
        booking.created_at.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(booking.created_at, datetime)
        else str(booking.created_at)
    )
    cancelled_date_str = None
    if booking.cancelled_at:
        cancelled_date_str = (
            booking.cancelled_at.strftime("%Y-%m-%d")
            if isinstance(booking.cancelled_at, datetime)
            else str(booking.cancelled_at)[:10]
        )
    elif booking.status == "cancelled":
        cancelled_date_str = created_str[:10]

    fare_type = str(booking.fare_type or "Saver").capitalize()
    fare_rule = FARE_RULES.get(fare_type, FARE_RULES["Saver"])
    dep_code = CITY_IATA_CODES.get(flight.departure_city, flight.departure_city[:3].upper())
    dest_code = CITY_IATA_CODES.get(flight.destination_city, flight.destination_city[:3].upper())

    data = {
        "id": booking.id,
        "booking_ref": booking.booking_ref,
        "user_id": booking.user_id,
        "passenger_name": booking.passenger_name,
        "flight_id": flight.id,
        "airline": flight.airline,
        "flight_number": flight.flight_number,
        "departure_city": flight.departure_city,
        "destination_city": flight.destination_city,
        "departure_code": dep_code,
        "destination_code": dest_code,
        "departure_time": dep_str,
        "arrival_time": arr_str,
        "date": date_str,
        "dep_time_24h": dep_24h,
        "arr_time_24h": arr_24h,
        "checkin_time_24h": checkin_24h,
        "seat_id": seat.id,
        "seat_number": seat.seat_number,
        "fare_type": fare_type,
        "payment_method": booking.payment_method or "GCash",
        "baggage": fare_rule["baggage"],
        "cancel_policy": fare_rule["cancel_label"],
        "amount": round(float(booking.amount), 2),
        "amount_formatted": format_php(booking.amount),
        "cancellation_fee": round(float(booking.cancellation_fee or 0.0), 2),
        "refund_amount": round(float(booking.refund_amount or 0.0), 2),
        "status": booking.status,
        "created_at": created_str,
        "cancelled_date": cancelled_date_str,
    }
    if payment_tx_id:
        data["payment_transaction_id"] = payment_tx_id
    return data
