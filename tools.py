from datetime import datetime, timedelta
import re
from typing import Any
from sqlalchemy import func, select

from config import (
    CITY_IATA_CODES,
    format_php,
    logger,
    normalize_cabin,
    normalize_city,
    normalize_payment_method,
)
from models import Booking, Flight, Seat
from transactions import (
    BookingNotFoundError,
    PaymentFailedError,
    SeatUnavailableError,
    TransactionError,
    _format_booking_dict,
    _seat_sort_key,
    _transaction_scope,
    calculate_cancellation_quote,
    cancel_booking as tx_cancel_booking,
    create_booking as tx_create_booking,
    get_booking_by_ref,
    get_flight_by_id,
    get_flight_seats,
    get_user_bookings,
    lock_seat_by_number,
    log_transaction,
    reschedule_booking as tx_reschedule_booking,
    search_flights as tx_search_flights,
)

VALID_12_AIRPORT_CITIES = {
    "Manila",
    "Cebu",
    "Davao",
    "Cagayan de Oro",
    "Zamboanga",
    "Puerto Princesa",
    "Siargao",
    "Bacolod",
    "Tacloban",
    "Iloilo",
    "Legazpi",
    "Tuguegarao",
}

NEAREST_AIRPORT_MAP: dict[str, dict[str, Any]] = {
    "tagaytay": {
        "city": "Tagaytay",
        "has_airport": False,
        "nearest_code": "MNL",
        "nearest_city": "Manila",
        "transfer": "1.5h by car/bus",
        "alternatives": [{"code": "MNL", "city": "Manila", "transfer": "1.5h by car/bus"}],
        "message": "Tagaytay doesn't have an airport. Nearest: Manila (MNL), 1.5h by car/bus.",
    },
    "tag": {
        "city": "Tagaytay",
        "has_airport": False,
        "nearest_code": "MNL",
        "nearest_city": "Manila",
        "transfer": "1.5h by car/bus",
        "alternatives": [{"code": "MNL", "city": "Manila", "transfer": "1.5h by car/bus"}],
        "message": "Tagaytay doesn't have an airport. Nearest: Manila (MNL), 1.5h by car/bus.",
    },
    "boracay": {
        "city": "Boracay",
        "has_airport": False,
        "nearest_code": "CEB",
        "nearest_city": "Cebu",
        "transfer": "1h ferry (or USU Iloilo, 1h flight + ferry)",
        "alternatives": [
            {"code": "CEB", "city": "Cebu", "transfer": "1h ferry"},
            {"code": "USU", "city": "Iloilo", "transfer": "1h flight + ferry"},
        ],
        "message": "Boracay is served via Cebu (CEB, 1h ferry) or Iloilo (USU, 1h flight + ferry).",
    },
    "bohol": {
        "city": "Bohol",
        "has_airport": False,
        "nearest_code": "CEB",
        "nearest_city": "Cebu",
        "transfer": "45min ferry",
        "alternatives": [{"code": "CEB", "city": "Cebu", "transfer": "45min ferry"}],
        "message": "Bohol isn't in our direct airport network. Nearest: Cebu (CEB), 45min ferry.",
    },
    "vigan": {
        "city": "Vigan",
        "has_airport": False,
        "nearest_code": "TUB",
        "nearest_city": "Tuguegarao",
        "transfer": "3h by car",
        "alternatives": [{"code": "TUB", "city": "Tuguegarao", "transfer": "3h by car"}],
        "message": "Vigan doesn't have a commercial airport. Nearest: Tuguegarao (TUB), 3h by car.",
    },
    "baguio": {
        "city": "Baguio",
        "has_airport": False,
        "nearest_code": "TUB",
        "nearest_city": "Tuguegarao",
        "transfer": "2h by car (or MNL Manila, 1.5h by car)",
        "alternatives": [
            {"code": "TUB", "city": "Tuguegarao", "transfer": "2h by car"},
            {"code": "MNL", "city": "Manila", "transfer": "1.5h by car"},
        ],
        "message": "Baguio doesn't have an active commercial airport. Nearest: Tuguegarao (TUB, 2h by car) or Manila (MNL, 1.5h by car).",
    },
    "bag": {
        "city": "Baguio",
        "has_airport": False,
        "nearest_code": "TUB",
        "nearest_city": "Tuguegarao",
        "transfer": "2h by car (or MNL Manila, 1.5h by car)",
        "alternatives": [
            {"code": "TUB", "city": "Tuguegarao", "transfer": "2h by car"},
            {"code": "MNL", "city": "Manila", "transfer": "1.5h by car"},
        ],
        "message": "Baguio doesn't have an active commercial airport. Nearest: Tuguegarao (TUB, 2h by car) or Manila (MNL, 1.5h by car).",
    },
}


async def get_nearest_airport(city: str) -> dict[str, Any]:
    """Tool 10: Return the nearest valid PH domestic airport and ground/ferry transfer for a city without an airport."""
    raw = (city or "").strip()
    key = raw.lower()
    for k, info in NEAREST_AIRPORT_MAP.items():
        if k == key or k in key:
            return {"status": "ok", **info}

    norm = normalize_city(raw)
    if norm and norm in VALID_12_AIRPORT_CITIES:
        code = CITY_IATA_CODES.get(norm, norm[:3].upper())
        return {
            "status": "ok",
            "city": norm,
            "has_airport": True,
            "nearest_code": code,
            "nearest_city": norm,
            "transfer": "Direct airport available",
            "alternatives": [{"code": code, "city": norm, "transfer": "Direct flight"}],
            "message": f"{norm} ({code}) has a direct commercial airport.",
        }

    return {
        "status": "ok",
        "city": raw or "Unknown",
        "has_airport": False,
        "nearest_code": "MNL",
        "nearest_city": "Manila",
        "transfer": "1.5h–3h by car/bus",
        "alternatives": [
            {"code": "MNL", "city": "Manila", "transfer": "Luzon hub"},
            {"code": "CEB", "city": "Cebu", "transfer": "Visayas hub"},
        ],
            "message": f"{raw} doesn't have a direct airport in our network. Nearest major hub: Manila (MNL) or Cebu (CEB).",
        }


WEEKDAY_MAP = {
        "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}


def _resolve_date_str(date_str: str | None) -> str | None:
    """Resolve YYYY-MM-DD or relative date strings ('tomorrow', 'today', 'Saturday') into YYYY-MM-DD."""
    if not date_str:
        return None
    cleaned = str(date_str).strip()
    lower = cleaned.lower()
    today = datetime.now().date()

    if lower == "today":
        return today.isoformat()
    if lower == "tomorrow":
        return (today + timedelta(days=1)).isoformat()
    if lower in ("day after tomorrow", "overmorrow"):
        return (today + timedelta(days=2)).isoformat()

    clean_wd = re.sub(r"^(?:this|next|on)\s+", "", lower).strip()
    if clean_wd in WEEKDAY_MAP:
        target_wd = WEEKDAY_MAP[clean_wd]
        days_ahead = (target_wd - today.weekday()) % 7
        if days_ahead == 0:
            days_ahead = 7
        return (today + timedelta(days=days_ahead)).isoformat()

    iso_m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", cleaned[:10])
    if iso_m:
        y, m, d = map(int, iso_m.groups())
        return datetime(y, m, d).date().isoformat()

    return cleaned[:10]


def _enrich_flights(
    flights: list[dict[str, Any]],
    fare_type: str = "Saver",
    passengers: int = 1,
) -> list[dict[str, Any]]:
    norm_fare = normalize_cabin(fare_type) or "Saver"
    pax = max(1, int(passengers or 1))
    enriched: list[dict[str, Any]] = []
    for idx, f in enumerate(flights, start=1):
        f_copy = dict(f)
        saver_p = round(float(f_copy.get("saver_price") or f_copy["price"]))
        flex_p = round(float(f_copy.get("flex_price") or round((saver_p * 1.35) / 50.0) * 50))
        biz_p = (
            round(float(f_copy["business_price"]))
            if f_copy.get("business_price") is not None
            else round((saver_p * 2.8) / 50.0) * 50
        )

        tier_ids = f_copy.get("tier_flight_ids") or {}
        fares_obj: dict[str, int] = {
            "saver": round(saver_p * pax),
            "flex": round(flex_p * pax),
        }
        if not tier_ids or "business" in tier_ids:
            fares_obj["business"] = round(biz_p * pax)

        if norm_fare == "Flex":
            unit_price = flex_p
        elif norm_fare == "Business" and "business" in fares_obj:
            unit_price = biz_p
        else:
            unit_price = saver_p

        if norm_fare.lower() in tier_ids:
            f_copy["id"] = tier_ids[norm_fare.lower()]

        total_price = round(unit_price * pax)
        dep_code = f_copy.get("departure_code", f_copy.get("departure_city", "")[:3].upper())
        dest_code = f_copy.get("destination_code", f_copy.get("destination_city", "")[:3].upper())
        dur_min = int(f_copy.get("duration_minutes") or 75)
        dur_h, dur_m = divmod(dur_min, 60)
        dur_label = f"{dur_h}h {dur_m:02d}m" if dur_h else f"{dur_m}m"

        f_copy["option_number"] = idx
        f_copy["route"] = f"{dep_code} → {dest_code}"
        f_copy["time"] = f"{f_copy.get('dep_time_24h', '')} → {f_copy.get('arr_time_24h', '')}"
        f_copy["duration"] = dur_label
        f_copy["seats_available"] = int(f_copy.get("available_seats", 0))
        f_copy["fares"] = fares_obj
        f_copy["fare_type"] = norm_fare
        f_copy["cabin_class"] = norm_fare
        f_copy["passengers"] = pax
        f_copy["unit_price"] = unit_price
        f_copy["total_price"] = total_price
        f_copy["price_formatted"] = format_php(total_price)
        f_copy["saver_formatted"] = format_php(fares_obj["saver"])
        f_copy["flex_formatted"] = format_php(fares_obj["flex"])
        f_copy["business_formatted"] = format_php(fares_obj.get("business", round(biz_p * pax)))
        enriched.append(f_copy)
    return enriched


async def search_flights(
    departure: str,
    destination: str,
    date: str | None = None,
    passengers: int = 1,
    fare_type: str = "saver",
) -> dict[str, Any]:
    """Search an exact travel date, or list bookable direct dates when no date was given."""
    raw_destination = (destination or "").strip()
    norm_dep = normalize_city(departure)
    norm_dest = normalize_city(destination)
    if not norm_dest:
        nearest = await get_nearest_airport(raw_destination)
        if nearest.get("has_airport") is False:
            return {
                "status": "airport_required",
                "error": nearest["message"],
                "destination": raw_destination,
                "nearest_airport": {
                    "city": nearest["nearest_city"],
                    "code": nearest["nearest_code"],
                    "transfer": nearest["transfer"],
                },
                "flights": [],
            }
    if not norm_dep or not norm_dest:
        return {
            "status": "error",
            "error": "I only handle Philippine domestic flights. Try MNL, CEB, DAV, CAG, or RTC.",
            "flights": [],
        }
    if norm_dep == norm_dest:
        return {
            "status": "error",
            "error": f"Departure and destination cannot be the same ({norm_dep}).",
            "flights": [],
        }

    try:
        resolved_date = _resolve_date_str(date)
        parsed_dt = datetime.strptime(resolved_date, "%Y-%m-%d").date() if date else None
        if parsed_dt and parsed_dt < datetime.now().date():
            return {
                "status": "error",
                "error": f"Date {resolved_date} is in the past. Choose today or a future date.",
                "flights": [],
            }
    except (ValueError, TypeError):
        return {
            "status": "error",
            "error": f"'{date}' is not a valid calendar date. Use YYYY-MM-DD.",
            "flights": [],
        }

    norm_fare = normalize_cabin(fare_type) or "Saver"
    pax = max(1, int(passengers or 1))

    # Strictly filter WHERE departure_date = :requested_date; return empty list if none on that date
    flights = await tx_search_flights(
        departure=norm_dep,
        destination=norm_dest,
        date=resolved_date,
        passengers=pax,
        include_sold_out=True,
    ) if parsed_dt else []

    if not flights:
        async with _transaction_scope(None) as tx_session:
            window_res = await tx_session.execute(
                select(func.min(Flight.departure_time), func.max(Flight.departure_time))
                .where(Flight.departure_time > datetime.now())
            )
            window_start, window_end = window_res.one()
            flight_day = func.date(Flight.departure_time)
            open_seats = select(func.count(Seat.id)).where(
                Seat.flight_id == Flight.id, Seat.is_booked.is_(False)
            ).scalar_subquery()
            dates = (await tx_session.execute(
                select(Flight.departure_city, flight_day)
                .where(
                    Flight.destination_city == norm_dest, Flight.fare_type == norm_fare.lower(),
                    Flight.status != "cancelled", Flight.departure_time > datetime.now(),
                    open_seats >= pax,
                )
                .distinct()
                .order_by(func.abs(func.julianday(flight_day) - func.julianday(resolved_date or datetime.now().date().isoformat())),
                          flight_day.desc(), Flight.departure_city)
            )).all()

        same_route = [(origin, day) for origin, day in dates if origin == norm_dep]
        if same_route:
            choices = same_route[:3]
            dates_text = ", ".join(day for _, day in choices)
            availability = f"{norm_fare} seats on this route are available on {dates_text}."
        else:
            # Each option starts at a different airport; these are separate direct flights.
            by_origin = {}
            for origin, day in dates:
                by_origin.setdefault(origin, day)
            choices = list(by_origin.items())[:3]
            routes_text = "; ".join(f"from {origin} on {day}" for origin, day in choices)
            availability = f"There are no bookable {norm_fare} seats on this direct route in the published timetable."
            if choices:
                availability += f" Direct flights to {norm_dest} depart {routes_text}."

        message = (f"No {norm_dep} to {norm_dest} flight was found on {resolved_date}." if parsed_dt
                   else f"I checked the timetable from {norm_dep} to {norm_dest}.")
        if parsed_dt and window_end and parsed_dt > window_end.date():
            message += f" The published timetable ends on {window_end.date().isoformat()}."
        return {
            "status": "no_schedule" if parsed_dt else "route_dates",
            ("error" if parsed_dt else "message"): f"{message} {availability}",
            "alternatives": [
                {"departure": origin, "destination": norm_dest, "date": day}
                for origin, day in choices
            ],
            "fare_type": norm_fare,
            "passengers": pax,
            "departure": norm_dep,
            "departure_code": CITY_IATA_CODES.get(norm_dep, norm_dep),
            "destination": norm_dest,
            "destination_code": CITY_IATA_CODES.get(norm_dest, norm_dest),
            "date": resolved_date,
            "schedule_start": window_start.isoformat() if hasattr(window_start, "isoformat") else None,
            "schedule_end": window_end.isoformat() if hasattr(window_end, "isoformat") else None,
            "suggested_date": same_route[0][1] if same_route else None,
            "flights": [],
        }

    enriched = _enrich_flights(flights, fare_type=norm_fare, passengers=pax)
    return {
        "status": "ok",
        "departure": norm_dep,
        "departure_code": CITY_IATA_CODES.get(norm_dep, norm_dep),
        "destination": norm_dest,
        "destination_code": CITY_IATA_CODES.get(norm_dest, norm_dest),
        "date": resolved_date,
        "passengers": pax,
        "fare_type": norm_fare,
        "flights": enriched,
    }


async def get_seat_map(flight_id: int) -> dict[str, Any]:
    """Tool 2: Get 15x6 seat map (rows 1-15, cols A-F = 90 seats) with exact DB availability for a flight."""
    flight = await get_flight_by_id(int(flight_id))
    if not flight:
        return {"status": "error", "error": f"Flight ID {flight_id} not found."}

    if flight.get("status") == "cancelled":
        return {
            "status": "error",
            "error": f"Flight {flight['flight_number']} is cancelled and cannot be selected.",
        }

    seats = await get_flight_seats(int(flight_id))
    open_seats = [s for s in seats if not s["is_booked"]]
    total_seats = len(seats)
    if len(open_seats) == 0:
        alts = await tx_search_flights(
            departure=flight["departure_city"],
            destination=flight["destination_city"],
            date=flight["date"],
            passengers=1,
            include_sold_out=False,
        )
        alt_list = [f for f in alts if f["id"] != flight["id"] and f.get("status") != "cancelled"][:2]
        return {
            "status": "sold_out",
            "error": "That flight is sold out. Here are 2 alternatives:",
            "flights": _enrich_flights(alt_list, fare_type="Saver", passengers=1),
        }

    dep_code = flight.get("departure_code", flight["departure_city"])
    dest_code = flight.get("destination_code", flight["destination_city"])
    seat_map_payload = {
        "flight_id": flight["id"],
        "fare_type": flight["fare_type"],
        "price": flight["price"],
        "flight_number": flight["flight_number"],
        "airline": flight["airline"],
        "route": f"{dep_code} → {dest_code}",
        "departure_time": f"{flight['date']} · {flight['dep_time_24h']}",
        "seats": seats,
        "available_count": len(open_seats),
        "total_seats": total_seats,
        "availability_summary": f"{len(open_seats)} of {total_seats} seats available",
        "selected_seat": None,
    }
    return {
        "status": "ok",
        "seat_map": seat_map_payload,
        "available_count": len(open_seats),
        "total_seats": total_seats,
        "availability_summary": f"{len(open_seats)} of {total_seats} seats available",
    }


async def prepare_checkout(flight_id: int, seat: str, passengers: int = 1, user_name: str | None = None):
    """Verify a seat and return the details needed to show the payment buttons."""
    if passengers != 1:
        return {"status": "error", "error": "Choose one seat and book one passenger at a time."}
    result = await get_seat_map(flight_id)
    seat_map = result.get("seat_map")
    if not seat_map:
        return result
    seat = seat.strip().upper()
    if not any(s["seat_number"] == seat and not s["is_booked"] for s in seat_map["seats"]):
        return {**result, "status": "error", "error": f"Seat {seat} is unavailable. Choose an open seat."}
    checkout = {k: seat_map[k] for k in ("flight_id", "flight_number", "fare_type", "price", "route")}
    checkout.update(seat=seat, user_name=user_name)
    reply = (f"{checkout['flight_number']} · {checkout['route']} · Seat {seat} · "
             f"{checkout['fare_type'].title()} · {format_php(checkout['price'])}. Choose a demo payment method.")
    return {"status": "payment_method_required", "checkout": checkout, "message": reply}


async def book_flight(
    flight_id: int,
    seat: str,
    fare_type: str = "saver",
    payment_method: str = "GCash",
    payment_details: str | None = None,
    passengers: int = 1,
    user_name: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Tool 3: Execute an ACID flight booking transaction (locks seat, processes payment, creates booking)."""
    norm_pm = normalize_payment_method(payment_method)
    if not norm_pm:
        return {
            "status": "error",
            "error": "I accept GCash, Maya, Visa, Mastercard, and over-the-counter. Which would you like?",
        }
    norm_fare = normalize_cabin(fare_type) or "Saver"
    clean_seat = (seat or "").strip().upper()
    if not re.fullmatch(r"[1-9][0-9]*[A-F]", clean_seat):
        return {
            "status": "error",
            "error": f"Seat '{seat}' is invalid. Choose a seat shown on the map, such as 2C.",
        }

    flight = await get_flight_by_id(int(flight_id))
    if not flight:
        return {"status": "error", "error": f"Flight ID {flight_id} not found."}

    if flight.get("status") == "cancelled":
        return {"status": "error", "error": f"Flight {flight['flight_number']} is cancelled."}

    seats = await get_flight_seats(int(flight_id))
    open_seats = [s for s in seats if not s["is_booked"]]
    if len(open_seats) == 0:
        alts = await tx_search_flights(
            departure=flight["departure_city"],
            destination=flight["destination_city"],
            date=flight["date"],
            passengers=1,
            include_sold_out=False,
        )
        alt_list = [f for f in alts if f["id"] != flight["id"] and f.get("status") != "cancelled"][:2]
        return {
            "status": "sold_out",
            "error": "That flight is sold out. Here are 2 alternatives:",
            "flights": _enrich_flights(alt_list, fare_type=norm_fare, passengers=passengers),
        }

    target_seat = next((s for s in seats if s["seat_number"].upper() == clean_seat), None)
    if not target_seat:
        return {"status": "error", "error": f"Seat {clean_seat} does not exist on this flight."}
    if target_seat["is_booked"]:
        return {
            "status": "error",
            "error": f"Seat {clean_seat} is already booked. Please tap an open seat from the seat map.",
            "seat_map": {
                "flight_id": flight["id"],
                "flight_number": flight["flight_number"],
                "airline": flight["airline"],
                "route": f"{flight['departure_code']} → {flight['destination_code']}",
                "departure_time": f"{flight['date']} · {flight['dep_time_24h']}",
                "seats": seats,
                "available_count": len(open_seats),
                "total_seats": len(seats),
                "availability_summary": f"{len(open_seats)} of {len(seats)} seats available",
                "selected_seat": None,
            },
        }

    pax = max(1, int(passengers or 1))
    if pax != 1:
        return {
            "status": "error",
            "error": "Multi-passenger booking is not available in the seat selector yet. Please book one passenger at a time.",
        }
    if not payment_details:
        examples = {
            "GCash": "09171234567 / OTP 123456",
            "Maya": "09171234567 / OTP 123456",
            "Visa": "4111111111111111 / 12/30 / 123",
            "Mastercard": "5555555555554444 / 12/30 / 123",
            "Over-the-counter": "Payer Name",
        }
        return {
            "status": "payment_details_required",
            "error": (
                f"Your seat is ready. For this demo, enter your {norm_pm} details in this format: "
                f"{examples.get(norm_pm, 'demo payment details')}."
            ),
            "payment_method": norm_pm,
            "payment_example": examples.get(norm_pm),
        }
    if flight["fare_type"].lower() != norm_fare.lower():
        return {"status": "error", "error": f"Select the {norm_fare} fare from the flight results first."}
    total_amount = flight["price"]

    try:
        booking = await tx_create_booking(
            user_id=session_id or user_name or "guest",
            flight_id=int(flight_id),
            seat_id=target_seat["id"],
            amount=total_amount,
            passenger_name=user_name,
            fare_type=norm_fare,
            payment_method=norm_pm,
            payment_details=payment_details,
            prelocked_by_session=False,
            simulate_random_failure=False,
        )
        # Bug 4 fix: Do NOT include seat_map in booking confirmation response
        return {
            "status": "ok",
            "booking_confirmation": booking,
            "payment_receipt": booking.get("payment_receipt"),
        }
    except PaymentFailedError:
        return {
            "status": "payment_failed",
            "error": "Payment failed. No charge was made. Try another method?",
        }
    except SeatUnavailableError as exc:
        return {"status": "error", "error": str(exc)}
    except TransactionError as exc:
        return {"status": "error", "error": str(exc)}


async def cancel_booking(
    booking_ref: str,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Tool 4: Cancel a booking by its 6-character reference and return cancellation fee and refund."""
    clean_ref = (booking_ref or "").strip().upper()
    if not clean_ref:
        return {"status": "error", "error": "Booking reference is required."}

    existing = await get_booking_by_ref(clean_ref)
    if not existing:
        return {"status": "error", "error": f"Booking {clean_ref} was not found."}
    if not session_id or existing.get("user_id") != session_id:
        return {"status": "error", "error": f"Booking {clean_ref} was not found."}

    if existing["status"] == "cancelled":
        c_date = existing.get("cancelled_date") or existing["created_at"][:10]
        return {
            "status": "already_cancelled",
            "error": f"{clean_ref} was already cancelled on {c_date}.",
            "booking_detail": existing,
        }

    cancelled = await tx_cancel_booking(clean_ref, user_id=session_id)
    quote = cancelled.get("cancellation_quote") or calculate_cancellation_quote(existing)
    return {
        "status": "ok",
        "booking_ref": clean_ref,
        "cancellation_fee": format_php(cancelled.get("cancellation_fee", quote["fee"])),
        "fee_percent": quote["fee_percent"],
        "refund_amount": format_php(cancelled.get("refund_amount", quote["refund"])),
        "payment_method": cancelled.get("payment_method", "GCash"),
        "non_refundable_24h": quote.get("non_refundable_24h", False),
        "booking_detail": cancelled,
    }


async def change_booking(
    booking_ref: str,
    new_date: str,
    new_flight_id: int | None = None,
    new_seat: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """
    Tool 5: Reschedule / change an existing booking.
    - Rejects Saver fares ("Saver fares can't be changed. You can cancel and rebook (subject to cancellation terms).")
    - If `new_flight_id` and `new_seat` are provided, executes the atomic reschedule transaction.
    - Otherwise searches alternative flights on the SAME route for `new_date`.
    """
    clean_ref = (booking_ref or "").strip().upper()
    booking = await get_booking_by_ref(clean_ref)
    if not booking:
        return {"status": "error", "error": f"Booking {clean_ref} was not found."}
    if not session_id or booking.get("user_id") != session_id:
        return {"status": "error", "error": f"Booking {clean_ref} was not found."}

    if booking["status"] == "cancelled":
        c_date = booking.get("cancelled_date") or booking["created_at"][:10]
        return {
            "status": "error",
            "error": f"{clean_ref} was already cancelled on {c_date}.",
            "booking_detail": booking,
        }

    fare_type = str(booking.get("fare_type") or "Saver").capitalize()
    if fare_type == "Saver":
        return {
            "status": "saver_not_changeable",
            "error": "Saver fares can't be changed. You can cancel and rebook (subject to cancellation terms).",
            "booking_detail": booking,
        }

    # If user already picked the new flight and seat, execute the atomic reschedule
    if new_flight_id is not None and new_seat:
        target_flight = await get_flight_by_id(int(new_flight_id))
        if not target_flight:
            return {"status": "error", "error": f"Flight ID {new_flight_id} not found."}
        if target_flight["fare_type"].lower() != fare_type.lower():
            return {"status": "error", "error": f"Choose the {fare_type} fare on the new flight."}
        new_amt = target_flight["price"]
        try:
            resched = await tx_reschedule_booking(
                booking_ref=clean_ref,
                new_flight_id=int(new_flight_id),
                new_seat_number=new_seat,
                new_amount=new_amt,
                payment_method=booking.get("payment_method", "GCash"),
                user_id=session_id or booking.get("user_id"),
                prelocked_new_seat=False,
                simulate_random_failure=False,
            )
            return {
                "status": "rescheduled",
                "booking_confirmation": resched["booking"],
                "reschedule_confirmation": resched["reschedule_confirmation"],
                "payment_receipt": resched.get("payment_receipt"),
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    resolved_date = _resolve_date_str(new_date) if new_date else None
    alt_flights = await tx_search_flights(
        departure=booking["departure_city"],
        destination=booking["destination_city"],
        date=resolved_date,
        passengers=1,
    )
    note = None
    if not alt_flights:
        alt_flights = await tx_search_flights(
            departure=booking["departure_city"],
            destination=booking["destination_city"],
            date=None,
            passengers=1,
        )
        if resolved_date:
            note = f"No flights on {resolved_date}; showing available dates on the same route."

    enriched = _enrich_flights(alt_flights, fare_type=fare_type, passengers=1)
    return {
        "status": "ok",
        "current_booking": booking,
        "booking_detail": booking,
        "new_date": resolved_date,
        "note": note,
        "flights": enriched,
    }


async def get_booking(booking_ref: str, session_id: str | None = None) -> dict[str, Any]:
    """Tool 6: Get details for a specific booking reference."""
    if not session_id:
        return {"status": "error", "error": "A valid chat session is required."}
    clean_ref = (booking_ref or "").strip().upper()
    booking = await get_booking_by_ref(clean_ref)
    if not booking:
        return {"status": "error", "error": f"Booking {clean_ref} was not found."}
    if booking.get("user_id") != session_id:
        return {"status": "error", "error": f"Booking {clean_ref} was not found."}
    return {
        "status": "ok",
        "booking_detail": booking,
        "booking_confirmation": booking if booking["status"] == "confirmed" else None,
    }


async def get_booking_history(
    user_name: str = "",
    session_id: str | None = None,
) -> dict[str, Any]:
    """Tool 7: Get up to 5 most recent bookings for the current user/session or passenger name."""
    if not session_id:
        return {"status": "error", "error": "A valid chat session is required."}
    async with _transaction_scope(None) as tx_session:
        stmt = select(Booking).where(Booking.user_id == session_id)
        stmt = stmt.order_by(Booking.created_at.desc(), Booking.id.desc()).limit(5)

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
            action="GET_BOOKING_HISTORY",
            status="SUCCESS",
            user_id=session_id,
            details=f"count={len(history)}",
            session=tx_session,
        )

    return {
        "status": "ok",
        "booking_history": history,
        "count": len(history),
    }


async def get_flight_status(
    flight_number: str,
    date: str | None = None,
) -> dict[str, Any]:
    """Tool 8: Check live status (on_time / delayed / cancelled) and seat availability of a flight."""
    clean_fn = re.sub(r"\s+", "", (flight_number or "").strip().upper())
    resolved_date = _resolve_date_str(date) if date else None

    async with _transaction_scope(None) as tx_session:
        stmt = select(Flight).order_by(Flight.departure_time.asc())
        if resolved_date:
            stmt = stmt.where(func.date(Flight.departure_time) == resolved_date)
        else:
            stmt = stmt.where(Flight.departure_time >= datetime.now())
        res = await tx_session.execute(stmt)
        all_flights = res.scalars().all()

        matches = [
            f for f in all_flights
            if re.sub(r"\s+", "", f.flight_number.upper()) == clean_fn
        ]

        if not matches:
            return {
                "status": "error",
                "error": f"Flight {flight_number} was not found in our schedule.",
            }

        target = matches[0]
        seat_res = await tx_session.execute(
            select(Seat).where(Seat.flight_id == target.id, Seat.is_booked.is_(False))
        )
        free_seats = list(seat_res.scalars().all())
        flight_dict = target.to_dict(available_seats=len(free_seats))
        return {
            "status": "ok",
            "flight": flight_dict,
            "flight_status": flight_dict["status"],
            "delay_minutes": flight_dict["delay_minutes"],
            "available_seats": len(free_seats),
        }


DESTINATION_SUGGESTIONS: dict[str, list[dict[str, str]]] = {
    "swimming": [
        {"destination": "Palawan", "code": "PPS", "tier": "best", "reason": "El Nido and Coron — best swimming and lagoons in the PH."},
        {"destination": "Siargao", "code": "IAO", "tier": "good", "reason": "Sugba Lagoon and rock pools, great beach vibes."},
        {"destination": "Cebu", "code": "CEB", "tier": "decent", "reason": "Moalboal sardine run and Mactan beaches."},
    ],
    "beaches": [
        {"destination": "Palawan", "code": "PPS", "tier": "best", "reason": "El Nido and Coron — best beaches and lagoons in the PH."},
        {"destination": "Siargao", "code": "IAO", "tier": "good", "reason": "White sand islands and palm-lined beaches."},
        {"destination": "Cebu", "code": "CEB", "tier": "decent", "reason": "Easy beach resorts in Mactan, Bantayan, and Malapascua."},
    ],
    "surfing": [
        {"destination": "Siargao", "code": "IAO", "tier": "best", "reason": "Cloud 9 and world-class reef breaks."},
        {"destination": "Cebu", "code": "CEB", "tier": "good", "reason": "Good coastal water sports and easy flight connections."},
    ],
    "mountains": [
        {"destination": "Baguio", "code": "BAG", "tier": "best", "reason": "Cool pine mountain weather and highland views."},
        {"destination": "Banaue", "code": "BNU", "tier": "good", "reason": "Iconic mountain rice terraces and cool treks."},
    ],
    "cool weather": [
        {"destination": "Baguio", "code": "BAG", "tier": "best", "reason": "Coolest mountain city climate in the Philippines."},
        {"destination": "Banaue", "code": "BNU", "tier": "good", "reason": "Crisp Cordillera highland weather."},
    ],
    "budget": [
        {"destination": "Cebu", "code": "CEB", "tier": "best", "reason": "Most frequent flights and lowest Saver fares from ₱1,199."},
        {"destination": "Davao", "code": "DAV", "tier": "good", "reason": "Affordable food, nature, and frequent low-fare seats."},
    ],
    "islands": [
        {"destination": "Palawan", "code": "PPS", "tier": "best", "reason": "Unbeatable island-hopping in El Nido and Coron."},
        {"destination": "Siargao", "code": "IAO", "tier": "good", "reason": "Naked, Daku, and Guyam island-hopping."},
        {"destination": "Bohol", "code": "TAG", "tier": "good", "reason": "Panglao, Balicasag, and Virgin Island."},
    ],
    "food": [
        {"destination": "Cebu", "code": "CEB", "tier": "best", "reason": "Famous Cebu lechon, seafood, and street food scene."},
        {"destination": "Davao", "code": "DAV", "tier": "good", "reason": "Fresh tuna, durian, and Mindanaoan cuisine."},
    ],
}


async def suggest_destination(
    origin: str = "MNL",
    interest: str = "beaches",
) -> dict[str, Any]:
    """Tool 9: Return top 1-2 PH destinations matching the user's interest (beaches, surfing, mountains, food, budget, swimming, islands)."""
    norm_origin = normalize_city(origin) or origin or "Manila"
    origin_code = CITY_IATA_CODES.get(norm_origin, norm_origin.upper()[:3])
    q = (interest or "beaches").strip().lower()

    matched_key = "beaches"
    if any(k in q for k in ("swim", "water", "snorkel", "dive")):
        matched_key = "swimming"
    elif any(k in q for k in ("beach", "sand", "relax", "sun")):
        matched_key = "beaches"
    elif any(k in q for k in ("surf", "wave")):
        matched_key = "surfing"
    elif any(k in q for k in ("mountain", "hike", "trek", "cold", "chill")):
        matched_key = "mountains"
    elif "cool" in q or "weather" in q:
        matched_key = "cool weather"
    elif any(k in q for k in ("budget", "cheap", "affordable", "low cost")):
        matched_key = "budget"
    elif any(k in q for k in ("island", "hop", "lagoon")):
        matched_key = "islands"
    elif any(k in q for k in ("food", "eat", "culinary", "lechon", "seafood")):
        matched_key = "food"

    picks = DESTINATION_SUGGESTIONS[matched_key][:2]
    return {
        "status": "ok",
        "origin": norm_origin,
        "origin_code": origin_code,
        "interest": matched_key,
        "top_pick": picks[0],
        "runner_up": picks[1] if len(picks) > 1 else None,
        "recommendations": picks,
    }


async def execute_tool(
    func_name: str,
    func_args: dict[str, Any],
    session_id: str | None = None,
) -> dict[str, Any]:
    """Dispatch a tool call from the LLM to the corresponding function in tools.py."""
    safe_args = dict(func_args)
    if "payment_details" in safe_args:
        safe_args["payment_details"] = "[REDACTED DEMO DETAILS]"
    logger.info("Executing tool=%s args=%s session=%s", func_name, safe_args, session_id)
    try:
        if func_name == "search_flights":
            return await search_flights(
                departure=func_args.get("departure", ""),
                destination=func_args.get("destination", ""),
                date=func_args.get("date", ""),
                passengers=int(func_args.get("passengers") or 1),
                fare_type=func_args.get("fare_type") or "saver",
            )
        if func_name == "get_seat_map":
            return await get_seat_map(flight_id=int(func_args["flight_id"]))
        if func_name == "prepare_checkout":
            return await prepare_checkout(int(func_args["flight_id"]), str(func_args["seat"]),
                                          int(func_args.get("passengers", 1)), func_args.get("user_name"))
        if func_name == "book_flight":
            return await book_flight(
                flight_id=int(func_args["flight_id"]),
                seat=str(func_args.get("seat", "")),
                fare_type=str(func_args.get("fare_type") or "saver"),
                payment_method=str(func_args.get("payment_method") or "GCash"),
                payment_details=(
                    str(func_args["payment_details"])
                    if func_args.get("payment_details") is not None
                    else None
                ),
                passengers=int(func_args.get("passengers") or 1),
                user_name=func_args.get("user_name"),
                session_id=session_id,
            )
        if func_name == "cancel_booking":
            return await cancel_booking(
                booking_ref=str(func_args.get("booking_ref", "")),
                session_id=session_id,
            )
        if func_name == "change_booking":
            return await change_booking(
                booking_ref=str(func_args.get("booking_ref", "")),
                new_date=str(func_args.get("new_date", "")),
                new_flight_id=func_args.get("new_flight_id"),
                new_seat=func_args.get("new_seat"),
                session_id=session_id,
            )
        if func_name == "get_booking":
            return await get_booking(
                booking_ref=str(func_args.get("booking_ref", "")),
                session_id=session_id,
            )
        if func_name == "get_booking_history":
            return await get_booking_history(
                user_name=str(func_args.get("user_name") or ""),
                session_id=session_id,
            )
        if func_name == "get_flight_status":
            return await get_flight_status(
                flight_number=str(func_args.get("flight_number", "")),
                date=func_args.get("date"),
            )
        if func_name == "suggest_destination":
            return await suggest_destination(
                origin=str(func_args.get("origin") or "MNL"),
                interest=str(func_args.get("interest") or "beaches"),
            )
        return {"status": "error", "error": f"Unknown tool: {func_name}"}
    except Exception as exc:
        logger.exception("Error executing tool %s: %s", func_name, exc)
        return {"status": "error", "error": str(exc)}
