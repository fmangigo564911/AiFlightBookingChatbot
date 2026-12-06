import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import create_async_engine

import main
import nlu
import seed_data
from models import AsyncSessionLocal, AuthToken, Flight, Seat, User, _set_sqlite_pragma
from schedule_service import FlightCreate, create_flight
from tools import _resolve_date_str, book_flight, cancel_booking, change_booking, get_booking, search_flights
from transactions import get_flight_seats


def setUpModule():
    directory = TemporaryDirectory()
    unittest.addModuleCleanup(directory.cleanup)
    database = (Path(directory.name) / "tests.db").as_posix()
    engine = create_async_engine("sqlite+aiosqlite:///" + database)
    event.listen(engine.sync_engine, "connect", _set_sqlite_pragma)
    original_engine = seed_data.engine
    AsyncSessionLocal.configure(bind=engine)
    unittest.addModuleCleanup(AsyncSessionLocal.configure, bind=original_engine)
    override = patch.object(seed_data, "engine", engine)
    override.start()
    unittest.addModuleCleanup(override.stop)
    unittest.addModuleCleanup(lambda: asyncio.run(engine.dispose()))
    asyncio.run(seed_data.seed_database())


async def available_seat():
    async with AsyncSessionLocal() as session:
        return await session.scalar(
            select(Seat).join(Flight)
            .where(Seat.is_booked.is_(False), Flight.departure_time > datetime.now(),
                   Flight.status != "cancelled", Flight.fare_type == "saver")
            .order_by(Flight.id, Seat.id).limit(1)
        )


class FlightBookingAppTests(unittest.TestCase):
    def test_route_shortcuts_and_checkout_without_ai(self):
        async def check():
            async def chat(message):
                return await nlu.process_message("route-test-user", message, "route-test-chat")

            with patch.object(nlu, "_call_openrouter_with_fallback") as provider:
                for origin, destination in [("MNL", "CEB"), ("CEB", "IAO")]:
                    result = await chat(f"Search flights from {origin} to {destination} tomorrow")
                    flight = result["flight_results"][0]
                    self.assertEqual((flight["departure_code"], flight["destination_code"]), (origin, destination))
                    self.assertIn(flight["date"], result["reply"])

                fid = flight["tier_flight_ids"]["saver"]
                number = flight["flight_number"]
                mapped = await chat(f"Select flight {number} (ID {fid}) Saver")
                seat = next(s["seat_number"] for s in mapped["seat_map"]["seats"] if not s["is_booked"])
                selected = await chat(f"Select seat {seat} on flight {number} (ID {fid})")
                self.assertEqual(selected["state"], "CONFIRMING")
                self.assertEqual((await chat("Maya"))["state"], "AWAITING_PAYMENT")
                with patch("transactions.random.random", return_value=0):
                    booked = await chat("Confirm demo payment")
                self.assertEqual(booked["booking_confirmation"]["seat_number"], seat)
                self.assertNotIn("booking_confirmation", await chat("Confirm demo payment"))
                history = await chat("Show my bookings")
                self.assertEqual(history["booking_history"][0]["booking_ref"], booked["booking_confirmation"]["booking_ref"])
                provider.assert_not_called()

        asyncio.run(check())

    def test_health_and_protected_chat(self):
        with TestClient(main.app) as client:
            self.assertEqual(client.get("/api/health").status_code, 200)
            response = client.post("/api/chat", json={"message": "hello"})
            self.assertEqual(response.status_code, 401)

    def test_register_and_login(self):
        username = f"test_{uuid.uuid4().hex[:12]}"
        password = "test-password-123"
        try:
            with TestClient(main.app) as client:
                register = client.post(
                    "/api/auth/register",
                    json={"username": username, "password": password},
                )
                self.assertEqual(register.status_code, 200, register.text)

                login = client.post(
                    "/api/auth/login",
                    json={"username": username, "password": password},
                )
                self.assertEqual(login.status_code, 200, login.text)
                self.assertTrue(login.json()["access_token"])

                invalid_login = client.post(
                    "/api/auth/login",
                    json={"username": username, "password": "wrong-password"},
                )
                self.assertEqual(invalid_login.status_code, 401)
        finally:
            asyncio.run(self._delete_user(username))

    def test_reset_endpoint_is_protected(self):
        with TestClient(main.app) as client:
            self.assertEqual(client.get("/api/reset-seed").status_code, 404)

    def test_admin_flight_crud(self):
        original_token = main.ADMIN_RESET_TOKEN
        main.ADMIN_RESET_TOKEN = "test-admin-token"
        payload = {
            "airline": "Test Air",
            "flight_number": "TA 9000",
            "departure_city": "Manila",
            "destination_city": "Cebu",
            "departure_time": (datetime.now() + timedelta(days=30)).replace(microsecond=0).isoformat(),
            "arrival_time": (datetime.now() + timedelta(days=30, hours=2)).replace(microsecond=0).isoformat(),
            "price": 1500,
            "total_seats": 7,
        }
        try:
            with TestClient(main.app) as client:
                unauthorized = client.get("/api/admin/flights")
                self.assertEqual(unauthorized.status_code, 404)

                created = client.post(
                    "/api/admin/flights",
                    headers={"X-Admin-Token": "test-admin-token"},
                    json=payload,
                )
                self.assertEqual(created.status_code, 201, created.text)
                flight_id = created.json()["id"]
                seats = asyncio.run(get_flight_seats(flight_id))
                self.assertEqual(
                    [seat["seat_number"] for seat in seats],
                    ["1A", "1B", "1C", "1D", "1E", "1F", "2A"],
                )

                fetched = client.get(
                    f"/api/admin/flights/{flight_id}",
                    headers={"X-Admin-Token": "test-admin-token"},
                )
                self.assertEqual(fetched.status_code, 200)
                self.assertEqual(fetched.json()["flight_number"], "TA 9000")

                updated = client.patch(
                    f"/api/admin/flights/{flight_id}",
                    headers={"X-Admin-Token": "test-admin-token"},
                    json={"status": "delayed", "delay_minutes": 20},
                )
                self.assertEqual(updated.status_code, 200, updated.text)
                self.assertEqual(updated.json()["status"], "delayed")

                deleted = client.delete(
                    f"/api/admin/flights/{flight_id}",
                    headers={"X-Admin-Token": "test-admin-token"},
                )
                self.assertEqual(deleted.status_code, 200, deleted.text)
                self.assertEqual(
                    client.get(
                        f"/api/admin/flights/{flight_id}",
                        headers={"X-Admin-Token": "test-admin-token"},
                    ).status_code,
                    404,
                )
        finally:
            main.ADMIN_RESET_TOKEN = original_token

    def test_date_parsing_and_booking_guards(self):
        self.assertRegex(_resolve_date_str("monday"), r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(
            asyncio.run(get_booking("ABC123"))["status"],
            "error",
        )

        async def check_multi_passenger_guard():
            seat = await available_seat()
            result = await book_flight(
                flight_id=seat.flight_id,
                seat=seat.seat_number,
                fare_type="saver",
                payment_method="GCash",
                passengers=2,
                session_id="test-session",
            )
            return result

        result = asyncio.run(check_multi_passenger_guard())
        self.assertEqual(result["status"], "error")
        self.assertIn("Multi-passenger", result["error"])

    def test_destination_airport_and_schedule_bounds(self):
        async def run_checks():
            beyond_seeded_schedule = (datetime.now().date() + timedelta(days=45)).isoformat()
            airport_result = await search_flights("Davao", "Tagaytay", beyond_seeded_schedule)
            schedule_result = await search_flights("Davao", "Manila", beyond_seeded_schedule)
            return airport_result, schedule_result

        airport_result, schedule_result = asyncio.run(run_checks())
        self.assertEqual(airport_result["status"], "airport_required")
        self.assertIn("Manila (MNL)", airport_result["error"])
        self.assertEqual(schedule_result["status"], "no_schedule")
        self.assertIn("current timetable covers", schedule_result["error"])
        self.assertIn("latest available date", schedule_result["error"])

    def test_demo_payment_requires_details(self):
        async def run_check():
            seat = await available_seat()
            return await book_flight(
                flight_id=seat.flight_id,
                seat=seat.seat_number,
                fare_type="saver",
                payment_method="GCash",
                passengers=1,
                session_id="demo-payment-user",
            )

        result = asyncio.run(run_check())
        self.assertEqual(result["status"], "payment_details_required")
        self.assertIn("OTP 123456", result["error"])

    def test_payment_failure_rolls_back_seat(self):
        async def run_check():
            seat = await available_seat()

            result = await book_flight(
                flight_id=seat.flight_id,
                seat=seat.seat_number,
                fare_type="saver",
                payment_method="GCash",
                payment_details="09171234567 / OTP 123456",
                passengers=1,
                session_id="decline_card",
            )

            async with AsyncSessionLocal() as session:
                refreshed = await session.scalar(select(Seat).where(Seat.id == seat.id))
                return result, refreshed.is_booked

        result, is_booked = asyncio.run(run_check())
        self.assertEqual(result["status"], "payment_failed")
        self.assertFalse(is_booked)

    @staticmethod
    async def _delete_user(username: str):
        async with AsyncSessionLocal() as session:
            async with session.begin():
                user = await session.scalar(select(User).where(User.username == username))
                if user is not None:
                    await session.execute(delete(AuthToken).where(AuthToken.user_id == user.id))
                    await session.execute(delete(User).where(User.id == user.id))

    def test_simultaneous_requests_reserve_one_seat(self):
        async def reserve():
            seat = await available_seat()
            with patch("transactions.random.random", return_value=0):
                results = await asyncio.gather(*(
                    book_flight(seat.flight_id, seat.seat_number, payment_details="09171234567 / OTP 123456",
                                session_id=f"traveler-{n}")
                    for n in range(2)
                ))
            self.assertCountEqual([result["status"] for result in results], ["ok", "error"])
            confirmed = next(result for result in results if result["status"] == "ok")
            self.assertEqual(confirmed["booking_confirmation"]["seat_number"], seat.seat_number)
            self.assertEqual(confirmed["payment_receipt"]["booking_ref"], confirmed["booking_confirmation"]["booking_ref"])

        asyncio.run(reserve())

    def test_flex_reschedule_uses_published_fare_and_releases_seats(self):
        async def run_trip():
            flights = []
            for days, price in [(3, 2200), (4, 2400)]:
                dep = datetime.now() + timedelta(days=days)
                flights.append(await create_flight(FlightCreate(
                    airline="Test Air", flight_number=f"TA {days}", departure_city="Manila",
                    destination_city="Cebu", departure_time=dep, arrival_time=dep + timedelta(hours=1),
                    price=price, total_seats=1, fare_type="flex",
                )))
            original, target = flights
            with patch("transactions.random.random", return_value=0):
                result = await book_flight(original["id"], "1A", fare_type="flex",
                                           payment_details="09171234567 / OTP 123456", session_id="traveler")
            ref = result["booking_confirmation"]["booking_ref"]
            moved = await change_booking(ref, target["date"], target["id"], "1A", session_id="traveler")
            self.assertEqual(moved["reschedule_confirmation"]["price_diff"], 200)
            self.assertFalse((await get_flight_seats(original["id"]))[0]["is_booked"])
            self.assertTrue((await get_flight_seats(target["id"]))[0]["is_booked"])
            self.assertEqual((await cancel_booking(ref, session_id="traveler"))["status"], "ok")
            self.assertFalse((await get_flight_seats(target["id"]))[0]["is_booked"])

        asyncio.run(run_trip())


if __name__ == "__main__":
    unittest.main()
