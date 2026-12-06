from datetime import date, datetime, time, timedelta
import os
import random
from typing import Any

os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT", "1")

from sqlalchemy import delete, func, select, text

from config import logger
from models import AsyncSessionLocal, Base, Booking, Flight, Seat, TransactionLog, engine

# 12 PH domestic airports
AIRPORTS: dict[str, dict[str, str]] = {
    "MNL": {"city": "Manila", "name": "Ninoy Aquino Intl"},
    "CEB": {"city": "Cebu", "name": "Mactan-Cebu Intl"},
    "DAV": {"city": "Davao", "name": "Francisco Bangoy Intl"},
    "CAG": {"city": "Cagayan de Oro", "name": "Cagayan de Oro Intl"},
    "RTC": {"city": "Zamboanga", "name": "Zamboanga Intl"},
    "PPS": {"city": "Puerto Princesa", "name": "Puerto Princesa Intl"},
    "IAO": {"city": "Siargao", "name": "Lebak Bay Airport"},
    "BAC": {"city": "Bacolod", "name": "Bacolod-Silay Airport"},
    "TAC": {"city": "Tacloban", "name": "Daniel Z. Romualdez Airport"},
    "USU": {"city": "Iloilo", "name": "Iloilo Intl"},
    "LMP": {"city": "Legazpi", "name": "Legazpi Airport"},
    "TUB": {"city": "Tuguegarao", "name": "Tuguegarao Airport"},
}

# 4 Airlines & Aircraft
AIRLINES: list[dict[str, Any]] = [
    {"name": "Cebu Pacific", "code": "5J", "aircraft": ["A320", "A319"]},
    {"name": "Cebu Pacific Xpress", "code": "5J", "aircraft": ["A320"]},
    {"name": "Philippine Airlines", "code": "PR", "aircraft": ["737-800", "737 MAX 8"]},
    {"name": "AirAsia Philippines", "code": "Z2", "aircraft": ["A320"]},
]

# 15 Route pairs: (origin_code, dest_code, duration_minutes, base_saver_php, has_business, weight)
ROUTE_PAIRS: list[tuple[str, str, int, int, bool, int]] = [
    ("MNL", "CEB", 75, 1350, True, 4),
    ("MNL", "DAV", 90, 1650, True, 3),
    ("MNL", "CAG", 70, 1450, False, 3),
    ("MNL", "PPS", 80, 1950, True, 2),
    ("MNL", "BAC", 65, 1250, False, 3),
    ("MNL", "USU", 60, 1200, False, 2),
    ("MNL", "RTC", 70, 1550, False, 2),
    ("MNL", "TAC", 55, 1150, False, 2),
    ("MNL", "LMP", 50, 1099, False, 2),
    ("MNL", "TUB", 45, 999, False, 2),
    ("CEB", "DAV", 80, 1350, False, 2),
    ("CEB", "IAO", 75, 2150, True, 2),
    ("CEB", "BAC", 40, 999, False, 1),
    ("DAV", "CAG", 35, 999, False, 1),
    ("DAV", "IAO", 70, 2450, False, 1),
]

BUSINESS_ROUTES = {
    frozenset(("MNL", "CEB")),
    frozenset(("MNL", "DAV")),
    frozenset(("MNL", "PPS")),
    frozenset(("CEB", "IAO")),
}

# 90 seats per flight (15 rows x 6 columns A-F = 90 seats, matching the 15x6 frontend seat grid)
SEAT_ROWS = range(1, 16)  # Rows 1..15
SEAT_LETTERS = ["A", "B", "C", "D", "E", "F"]  # 15 * 6 = 90 seats
ALL_SEAT_NUMBERS = [f"{r}{col}" for r in SEAT_ROWS for col in SEAT_LETTERS]


def _round_nearest_50(amount: float) -> int:
    return int(round(amount / 50.0) * 50)


def _is_holiday(d: date) -> bool:
    return (
        (d.month == 12 and d.day in (1, 24, 25, 26, 30, 31))
        or (d.month == 5 and d.day == 1)
    )


def _compute_fare_prices(base_saver: int, flight_date: date, has_business: bool) -> dict[str, int]:
    surcharge = 1.0
    if flight_date.weekday() in (4, 5, 6):  # Fri, Sat, Sun (+15%)
        surcharge *= 1.15
    if _is_holiday(flight_date):  # Holiday (+25%)
        surcharge *= 1.25

    saver = max(999, int(round(base_saver * surcharge)))
    flex = _round_nearest_50(saver * 1.35)
    prices = {"saver": saver, "flex": flex}
    if has_business:
        prices["business"] = _round_nearest_50(saver * 2.8)
    return prices


def _prebooked_seat_count(rng: random.Random, flight_date: date, total_seats: int = 180) -> int:
    if flight_date.month == 12 and flight_date.day in (24, 25, 26):
        low, high = int(round(total_seats * 0.80)), int(round(total_seats * 0.95))
    elif flight_date.month == 12 and flight_date.day in (30, 31):
        low, high = int(round(total_seats * 0.75)), int(round(total_seats * 0.90))
    elif flight_date.weekday() in (4, 5, 6):  # Weekend: 40-70%
        low, high = int(round(total_seats * 0.40)), int(round(total_seats * 0.70))
    else:  # Weekday: 15-35%
        low, high = int(round(total_seats * 0.15)), int(round(total_seats * 0.35))
    return rng.randint(low, high)


async def _ensure_schema_columns() -> None:
    """Ensure all columns on `flights` and `bookings` exist if an older DB file is present."""
    async with engine.begin() as conn:
        await conn.execute(text("BEGIN IMMEDIATE"))
        await conn.run_sync(Base.metadata.create_all)

        f_res = await conn.execute(text("PRAGMA table_info(flights)"))
        f_cols = {row[1] for row in f_res.fetchall()}
        if "aircraft" not in f_cols:
            await conn.execute(text("ALTER TABLE flights ADD COLUMN aircraft VARCHAR(32) NOT NULL DEFAULT 'A320'"))
        if "duration_minutes" not in f_cols:
            await conn.execute(text("ALTER TABLE flights ADD COLUMN duration_minutes INTEGER NOT NULL DEFAULT 75"))
        if "fare_type" not in f_cols:
            await conn.execute(text("ALTER TABLE flights ADD COLUMN fare_type VARCHAR(32) NOT NULL DEFAULT 'saver'"))
        if "fare_class" not in f_cols:
            await conn.execute(text("ALTER TABLE flights ADD COLUMN fare_class VARCHAR(32) NOT NULL DEFAULT 'economy'"))
        if "cancellation_fee" not in f_cols:
            await conn.execute(text("ALTER TABLE flights ADD COLUMN cancellation_fee REAL NOT NULL DEFAULT 0.25"))
        if "status" not in f_cols:
            await conn.execute(text("ALTER TABLE flights ADD COLUMN status VARCHAR(32) NOT NULL DEFAULT 'on_time'"))
        if "delay_minutes" not in f_cols:
            await conn.execute(text("ALTER TABLE flights ADD COLUMN delay_minutes INTEGER NOT NULL DEFAULT 0"))

        b_res = await conn.execute(text("PRAGMA table_info(bookings)"))
        b_cols = {row[1] for row in b_res.fetchall()}
        if "passenger_name" not in b_cols:
            await conn.execute(text("ALTER TABLE bookings ADD COLUMN passenger_name VARCHAR(128)"))
        if "fare_type" not in b_cols:
            await conn.execute(text("ALTER TABLE bookings ADD COLUMN fare_type VARCHAR(32) NOT NULL DEFAULT 'Saver'"))
        if "payment_method" not in b_cols:
            await conn.execute(text("ALTER TABLE bookings ADD COLUMN payment_method VARCHAR(64) NOT NULL DEFAULT 'GCash'"))
        if "cancellation_fee" not in b_cols:
            await conn.execute(text("ALTER TABLE bookings ADD COLUMN cancellation_fee REAL NOT NULL DEFAULT 0.0"))
        if "refund_amount" not in b_cols:
            await conn.execute(text("ALTER TABLE bookings ADD COLUMN refund_amount REAL NOT NULL DEFAULT 0.0"))
        if "cancelled_at" not in b_cols:
            await conn.execute(text("ALTER TABLE bookings ADD COLUMN cancelled_at DATETIME"))


def _build_flight_rows(start_date: date, num_days: int = 14) -> list[dict[str, Any]]:
    """
    Generate 312 realistic Philippine domestic flight rows across 14 days (`start_date` to `start_date + 13 days`),
    covering all 15 routes (both directions), 12 airports, and 4 airlines.
    Each scheduled flight generates 2 rows (saver, flex) or 3 rows (saver, flex, business on trunk/island routes).
    """
    rng = random.Random(20261112)

    # Expand 15 route pairs in both directions (30 directed legs)
    directed_routes: list[tuple[str, str, int, int, bool, int]] = []
    for orig, dest, dur, saver_php, has_biz, weight in ROUTE_PAIRS:
        directed_routes.append((orig, dest, dur, saver_php, has_biz, weight))
        directed_routes.append((dest, orig, dur, saver_php, has_biz, weight))

    # Build a schedule of physical flights across the 14 days that totals exactly 312 fare-type rows:
    # - 48 business-eligible flights (48 * 3 fare rows = 144 rows)
    # - 84 two-fare flights (84 * 2 fare rows = 168 rows)
    # Total = 144 + 168 = 312 flight rows across 14 days, covering every route, airport, and airline.
    biz_legs = [r for r in directed_routes if r[4]]      # 8 directed legs (MNL↔CEB, MNL↔DAV, MNL↔PPS, CEB↔IAO)
    non_biz_legs = [r for r in directed_routes if not r[4]]  # 22 directed legs

    scheduled_legs_by_day: dict[int, list[tuple[str, str, int, int, bool]]] = {d: [] for d in range(num_days)}

    # Distribute 48 business-route flights across the 14 days (3–4 per day)
    for i in range(48):
        day_idx = i % num_days
        orig, dest, dur, saver_php, has_biz, _ = biz_legs[i % len(biz_legs)]
        scheduled_legs_by_day[day_idx].append((orig, dest, dur, saver_php, True))

    # Distribute 84 non-business-route flights across the 14 days (6 per day)
    for i in range(84):
        day_idx = i % num_days
        orig, dest, dur, saver_php, has_biz, _ = non_biz_legs[i % len(non_biz_legs)]
        scheduled_legs_by_day[day_idx].append((orig, dest, dur, saver_php, False))

    # Departure candidate slots between 05:00 and 21:30 spaced >= 55 minutes apart
    time_slots: list[tuple[int, int]] = [
        (5, 15), (6, 20), (7, 30), (8, 45), (10, 0), (11, 15),
        (12, 30), (13, 45), (15, 0), (16, 15), (17, 30), (18, 45), (20, 0), (21, 15),
    ]

    # Exact status pool for 312 rows: 88% on_time (274), 10% delayed (31), 2% cancelled (7)
    statuses: list[str] = (["on_time"] * 274) + (["delayed"] * 31) + (["cancelled"] * 7)
    rng.shuffle(statuses)

    rows: list[dict[str, Any]] = []
    airline_idx = 0

    for day_idx in range(num_days):
        flight_date = start_date + timedelta(days=day_idx)
        legs = scheduled_legs_by_day[day_idx]

        # Sequential flight number counters per airline code per day
        seq_counters = {"5J": 1001, "PR": 1201, "Z2": 501}
        used_route_airline_times: dict[tuple[str, str, str], list[int]] = {}

        for leg_i, (orig_code, dest_code, dur_min, base_saver, has_biz) in enumerate(legs):
            airline_info = AIRLINES[airline_idx % len(AIRLINES)]
            airline_idx += 1
            airline_name = airline_info["name"]
            airline_code = airline_info["code"]
            aircraft = airline_info["aircraft"][(day_idx + leg_i) % len(airline_info["aircraft"])]

            flight_num = f"{airline_code} {seq_counters[airline_code]}"
            seq_counters[airline_code] += 1

            # Pick a departure slot ensuring >= 45 min spacing on same route + airline
            slot_idx = (leg_i + day_idx) % len(time_slots)
            dep_h, dep_m = time_slots[slot_idx]
            dep_total_min = dep_h * 60 + dep_m
            key = (orig_code, dest_code, airline_code)
            existing_mins = used_route_airline_times.setdefault(key, [])
            while any(abs(dep_total_min - prev) < 45 for prev in existing_mins):
                slot_idx = (slot_idx + 1) % len(time_slots)
                dep_h, dep_m = time_slots[slot_idx]
                dep_total_min = dep_h * 60 + dep_m
            existing_mins.append(dep_total_min)

            dep_dt = datetime.combine(flight_date, time(hour=dep_h, minute=dep_m))
            arr_dt = dep_dt + timedelta(minutes=dur_min)

            fare_prices = _compute_fare_prices(base_saver, flight_date, has_biz)
            fare_tiers = ["saver", "flex"] + (["business"] if has_biz else [])
            booked_cnt = _prebooked_seat_count(rng, flight_date, total_seats=90)
            prebooked_seats = list(rng.sample(ALL_SEAT_NUMBERS, booked_cnt))

            for ft in fare_tiers:
                status_val = statuses[len(rows)]
                delay_min = rng.randint(15, 75) if status_val == "delayed" else 0
                cancel_fee = 0.10 if ft == "business" else (0.25 if ft == "flex" else 0.50)
                fare_class = "business" if ft == "business" else "economy"

                rows.append(
                    {
                        "airline": airline_name,
                        "flight_number": flight_num,
                        "aircraft": aircraft,
                        "duration_minutes": dur_min,
                        "fare_type": ft,
                        "fare_class": fare_class,
                        "departure_city": AIRPORTS[orig_code]["city"],
                        "destination_city": AIRPORTS[dest_code]["city"],
                        "departure_time": dep_dt,
                        "arrival_time": arr_dt,
                        "price": float(fare_prices[ft]),
                        "total_seats": 90,
                        "cancellation_fee": cancel_fee,
                        "status": status_val,
                        "delay_minutes": delay_min,
                        "booked_count": booked_cnt,
                        "prebooked_seats": prebooked_seats,
                    }
                )

    return rows


async def seed_database(force_reset: bool = False) -> dict[str, Any]:
    """
    Seed 312 realistic Philippine domestic flights across 15 routes, 12 airports, and 4 airlines
    for today + 14 days, with 90 seats per fare row.
    Append a new timetable when the existing timetable has expired.
    """
    await _ensure_schema_columns()

    async with AsyncSessionLocal() as session:
        async with session.begin():
            # The web and desktop apps can start against the same file at once.
            await session.execute(text("BEGIN IMMEDIATE"))
            today = date.today()
            if force_reset:
                await session.execute(delete(Booking))
                await session.execute(delete(Seat))
                await session.execute(delete(Flight))
                await session.execute(delete(TransactionLog))
            else:
                existing_count, last_departure = (await session.execute(
                    select(func.count(Flight.id), func.max(Flight.departure_time))
                )).one()
                if last_departure and last_departure.date() >= today:
                    return {"status": "skipped", "flights": existing_count}

            end_date = today + timedelta(days=13)
            flight_specs = _build_flight_rows(start_date=today, num_days=14)
            rng = random.Random(42)

            flight_objects: list[Flight] = []
            for spec in flight_specs:
                flight = Flight(
                    airline=spec["airline"],
                    flight_number=spec["flight_number"],
                    aircraft=spec["aircraft"],
                    duration_minutes=spec["duration_minutes"],
                    fare_type=spec["fare_type"],
                    fare_class=spec["fare_class"],
                    departure_city=spec["departure_city"],
                    destination_city=spec["destination_city"],
                    departure_time=spec["departure_time"],
                    arrival_time=spec["arrival_time"],
                    price=spec["price"],
                    total_seats=spec["total_seats"],
                    cancellation_fee=spec["cancellation_fee"],
                    status=spec["status"],
                    delay_minutes=spec["delay_minutes"],
                )
                session.add(flight)
                flight_objects.append(flight)

            await session.flush()

            total_seats = 0
            total_booked = 0
            seat_mappings: list[dict[str, Any]] = []

            for flight, spec in zip(flight_objects, flight_specs):
                booked_count = spec["booked_count"]
                prebooked_set = set(spec.get("prebooked_seats") or rng.sample(ALL_SEAT_NUMBERS, booked_count))
                total_seats += len(ALL_SEAT_NUMBERS)
                total_booked += booked_count

                for seat_num in ALL_SEAT_NUMBERS:
                    seat_mappings.append(
                        {
                            "flight_id": flight.id,
                            "seat_number": seat_num,
                            "is_booked": seat_num in prebooked_set,
                        }
                    )

            # Bulk insert all 56,160 seats rapidly
            await session.run_sync(lambda sync_sess: sync_sess.bulk_insert_mappings(Seat, seat_mappings))

            on_time_cnt = sum(1 for s in flight_specs if s["status"] == "on_time")
            delayed_cnt = sum(1 for s in flight_specs if s["status"] == "delayed")
            cancelled_cnt = sum(1 for s in flight_specs if s["status"] == "cancelled")
            booked_pct = (total_booked / total_seats * 100.0) if total_seats else 0.0

            summary_text = (
                f"Seeded {len(flight_objects)} flights across {len(ROUTE_PAIRS)} routes, "
                f"{len(AIRPORTS)} airports, {len(AIRLINES)} airlines.\n"
                f"Date range: {today.isoformat()} to {end_date.isoformat()}\n"
                f"Total seats: {total_seats:,}\n"
                f"Booked: {total_booked:,} ({booked_pct:.1f}%)\n"
                f"Status: {on_time_cnt} on_time, {delayed_cnt} delayed, {cancelled_cnt} cancelled"
            )
            print(summary_text)
            logger.info("\n%s", summary_text)

            return {
                "status": "seeded",
                "flights": len(flight_objects),
                "routes": len(ROUTE_PAIRS),
                "airports": len(AIRPORTS),
                "airlines": len(AIRLINES),
                "date_range": f"{today.isoformat()} to {end_date.isoformat()}",
                "total_seats": total_seats,
                "booked_seats": total_booked,
                "booked_percentage": round(booked_pct, 1),
                "on_time": on_time_cnt,
                "delayed": delayed_cnt,
                "cancelled": cancelled_cnt,
                "summary": summary_text,
            }


async def reset_and_seed_database() -> dict[str, Any]:
    """Drop all existing flights/seats/bookings and re-seed 312 flights."""
    return await seed_database(force_reset=True)


if __name__ == "__main__":
    import asyncio

    asyncio.run(reset_and_seed_database())
