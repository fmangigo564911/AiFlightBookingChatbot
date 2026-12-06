"""Flight schedule operations shared by the API and local desktop."""
from datetime import datetime

from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from models import AsyncSessionLocal, Booking, Flight, Seat


class ScheduleError(ValueError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code


class FlightCreate(BaseModel):
    airline: str = Field(min_length=1, max_length=64)
    flight_number: str = Field(min_length=1, max_length=32)
    departure_city: str = Field(min_length=1, max_length=64)
    destination_city: str = Field(min_length=1, max_length=64)
    departure_time: datetime
    arrival_time: datetime
    price: float = Field(gt=0)
    total_seats: int = Field(default=90, ge=1, le=180)
    aircraft: str = Field(default="A320", min_length=1, max_length=32)
    duration_minutes: int = Field(default=75, ge=1, le=1440)
    fare_type: str = Field(default="saver", min_length=1, max_length=32)
    fare_class: str = Field(default="economy", min_length=1, max_length=32)
    cancellation_fee: float = Field(default=0.25, ge=0, le=1)
    status: str = Field(default="on_time", pattern="^(on_time|delayed|cancelled)$")
    delay_minutes: int = Field(default=0, ge=0, le=1440)


class FlightUpdate(BaseModel):
    airline: str | None = Field(default=None, min_length=1, max_length=64)
    flight_number: str | None = Field(default=None, min_length=1, max_length=32)
    departure_city: str | None = Field(default=None, min_length=1, max_length=64)
    destination_city: str | None = Field(default=None, min_length=1, max_length=64)
    departure_time: datetime | None = None
    arrival_time: datetime | None = None
    price: float | None = Field(default=None, gt=0)
    aircraft: str | None = Field(default=None, min_length=1, max_length=32)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    fare_type: str | None = Field(default=None, min_length=1, max_length=32)
    fare_class: str | None = Field(default=None, min_length=1, max_length=32)
    cancellation_fee: float | None = Field(default=None, ge=0, le=1)
    status: str | None = Field(default=None, pattern="^(on_time|delayed|cancelled)$")
    delay_minutes: int | None = Field(default=None, ge=0, le=1440)


def _validate_flight_payload(payload: FlightCreate | FlightUpdate) -> None:
    if payload.departure_city is not None and payload.destination_city is not None:
        if payload.departure_city.strip().lower() == payload.destination_city.strip().lower():
            raise ScheduleError(status_code=422, detail="Departure and destination must be different.")
    if payload.departure_time is not None and payload.arrival_time is not None:
        if payload.arrival_time <= payload.departure_time:
            raise ScheduleError(status_code=422, detail="Arrival time must be after departure time.")


async def list_flights(limit: int | None = None, offset: int = 0):
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Flight)
            .order_by(Flight.departure_time.asc(), Flight.id.asc())
            .offset(offset)
            .limit(limit)
        )
        flights = list(result.scalars().all())
        return [flight.to_dict() for flight in flights]

async def get_flight(flight_id: int):
    async with AsyncSessionLocal() as session:
        flight = await session.get(Flight, flight_id)
        if flight is None:
            raise ScheduleError(status_code=404, detail="Flight not found.")
        return flight.to_dict()

async def create_flight(payload: FlightCreate):
    _validate_flight_payload(payload)

    async with AsyncSessionLocal() as session:
        async with session.begin():
            flight = Flight(**payload.model_dump())
            session.add(flight)
            await session.flush()
            for index in range(payload.total_seats):
                row, column = divmod(index, 6)
                seat_number = f"{row + 1}{'ABCDEF'[column]}"
                session.add(Seat(flight_id=flight.id, seat_number=seat_number))
            await session.flush()
            return flight.to_dict()

async def update_flight(flight_id: int, payload: FlightUpdate):
    _validate_flight_payload(payload)
    async with AsyncSessionLocal() as session:
        async with session.begin():
            flight = await session.get(Flight, flight_id)
            if flight is None:
                raise ScheduleError(status_code=404, detail="Flight not found.")
            updates = payload.model_dump(exclude_unset=True)
            for field, value in updates.items():
                setattr(flight, field, value)
            if flight.departure_city.strip().lower() == flight.destination_city.strip().lower():
                raise ScheduleError(status_code=422, detail="Departure and destination must be different.")
            if flight.arrival_time <= flight.departure_time:
                raise ScheduleError(status_code=422, detail="Arrival time must be after departure time.")
            await session.flush()
            return flight.to_dict()

async def delete_flight(flight_id: int):
    async with AsyncSessionLocal() as session:
        async with session.begin():
            flight = await session.get(Flight, flight_id)
            if flight is None:
                raise ScheduleError(status_code=404, detail="Flight not found.")
            booking_exists = await session.scalar(
                select(Booking.id).where(Booking.flight_id == flight_id).limit(1)
            )
            if booking_exists is not None:
                raise ScheduleError(
                    status_code=409,
                    detail="Flight cannot be deleted because it has bookings.",
                )
            await session.execute(delete(Seat).where(Seat.flight_id == flight_id))
            await session.delete(flight)
    return {"message": "Flight deleted.", "id": flight_id}
