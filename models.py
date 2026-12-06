from datetime import datetime, timedelta, timezone
import os

os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT", "1")

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, relationship

from config import CITY_ALIASES, CITY_DISPLAY_NAMES, CITY_IATA_CODES, DATABASE_URL, FARE_MULTIPLIERS, VALID_CITIES

# Register the 12 PH domestic airports from the specification into config lookup tables
_SPEC_AIRPORTS = {
    "MNL": ("Manila", ["manila", "metro manila", "mnl", "naia", "ninoy aquino intl"]),
    "CEB": ("Cebu", ["cebu", "cebu city", "mactan", "ceb", "mactan-cebu intl"]),
    "DAV": ("Davao", ["davao", "davao city", "dav", "dvo", "francisco bangoy intl"]),
    "CAG": ("Cagayan de Oro", ["cagayan de oro", "cag", "cdo", "cgm", "cgy"]),
    "RTC": ("Zamboanga", ["zamboanga", "rtc", "zam", "zamboanga intl"]),
    "PPS": ("Puerto Princesa", ["puerto princesa", "palawan", "pps", "puerto princesa intl"]),
    "IAO": ("Siargao", ["siargao", "iao", "sayak", "lebak bay airport"]),
    "BAC": ("Bacolod", ["bacolod", "bac", "bcd", "bacolod-silay airport"]),
    "TAC": ("Tacloban", ["tacloban", "tac", "daniel z. romualdez airport"]),
    "USU": ("Iloilo", ["iloilo", "iloilo city", "usu", "ilo", "iloilo intl"]),
    "LMP": ("Legazpi", ["legazpi", "lmp", "bicol", "daraga", "drp", "lgp"]),
    "TUB": ("Tuguegarao", ["tuguegarao", "tub", "tug", "tuguegarao airport"]),
}
for _code, (_city, _aliases) in _SPEC_AIRPORTS.items():
    CITY_IATA_CODES[_city] = _code
    CITY_DISPLAY_NAMES[_city] = f"{_city} ({_code})"
    VALID_CITIES.add(_city)
    for _alias in _aliases:
        CITY_ALIASES[_alias] = _city

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    future=True,
    connect_args={"timeout": 30},
)


@event.listens_for(engine.sync_engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Flight(Base):
    __tablename__ = "flights"
    __table_args__ = (
        Index(
            "ix_flights_route_departure",
            "departure_city",
            "destination_city",
            "departure_time",
        ),
    )

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    airline = Column(String(64), nullable=False)
    flight_number = Column(String(32), nullable=False, index=True)
    departure_city = Column(String(64), nullable=False, index=True)
    destination_city = Column(String(64), nullable=False, index=True)
    departure_time = Column(DateTime, nullable=False, index=True)
    arrival_time = Column(DateTime, nullable=False)
    price = Column(Numeric(12, 2), nullable=False)
    total_seats = Column(Integer, nullable=False, default=180)
    aircraft = Column(String(32), nullable=False, default="A320")
    duration_minutes = Column(Integer, nullable=False, default=75)
    fare_type = Column(String(32), nullable=False, default="saver")  # saver | flex | business
    fare_class = Column(String(32), nullable=False, default="economy")
    cancellation_fee = Column(Numeric(12, 2), nullable=False, default=0.25)
    status = Column(String(32), nullable=False, default="on_time")  # on_time | delayed | cancelled
    delay_minutes = Column(Integer, nullable=False, default=0)

    seats = relationship("Seat", back_populates="flight", cascade="all, delete-orphan")
    bookings = relationship("Booking", back_populates="flight")

    def to_dict(self, available_seats: int | None = None) -> dict:
        dep_dt = self.departure_time if isinstance(self.departure_time, datetime) else datetime.fromisoformat(str(self.departure_time))
        arr_dt = self.arrival_time if isinstance(self.arrival_time, datetime) else datetime.fromisoformat(str(self.arrival_time))
        checkin_dt = dep_dt - timedelta(hours=2)

        dep_str = dep_dt.strftime("%Y-%m-%d %H:%M")
        arr_str = arr_dt.strftime("%Y-%m-%d %H:%M")
        date_str = dep_dt.strftime("%Y-%m-%d")
        dep_24h = dep_dt.strftime("%H:%M")
        arr_24h = arr_dt.strftime("%H:%M")
        checkin_24h = checkin_dt.strftime("%H:%M")

        row_price = round(float(self.price))
        ft = (self.fare_type or "saver").lower()
        if ft == "flex":
            saver_price = int(round((row_price / 1.35) / 50.0) * 50)
            flex_price = row_price
            business_price = int(round((saver_price * 2.8) / 50.0) * 50)
        elif ft == "business":
            saver_price = int(round((row_price / 2.8) / 50.0) * 50)
            flex_price = int(round((saver_price * 1.35) / 50.0) * 50)
            business_price = row_price
        else:
            saver_price = row_price
            flex_price = int(round((row_price * 1.35) / 50.0) * 50)
            business_price = int(round((row_price * 2.8) / 50.0) * 50)

        dur_min = int(self.duration_minutes or max(30, int((arr_dt - dep_dt).total_seconds() // 60)))

        data = {
            "id": self.id,
            "airline": self.airline,
            "flight_number": self.flight_number,
            "aircraft": self.aircraft or "A320",
            "duration_minutes": dur_min,
            "fare_type": ft,
            "departure_city": self.departure_city,
            "destination_city": self.destination_city,
            "departure_code": CITY_IATA_CODES.get(self.departure_city, self.departure_city[:3].upper()),
            "destination_code": CITY_IATA_CODES.get(self.destination_city, self.destination_city[:3].upper()),
            "departure_time": dep_str,
            "arrival_time": arr_str,
            "date": date_str,
            "dep_time_24h": dep_24h,
            "arr_time_24h": arr_24h,
            "checkin_time_24h": checkin_24h,
            "price": float(row_price),
            "saver_price": saver_price,
            "flex_price": flex_price,
            "business_price": business_price,
            "total_seats": self.total_seats,
            "fare_class": self.fare_class,
            "cancellation_fee": round(float(self.cancellation_fee or 0.0), 2),
            "status": self.status or "on_time",
            "delay_minutes": int(self.delay_minutes or 0),
        }
        if available_seats is not None:
            data["available_seats"] = available_seats
        return data


class Seat(Base):
    __tablename__ = "seats"
    __table_args__ = (
        UniqueConstraint("flight_id", "seat_number", name="uq_seat_flight_number"),
    )

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    flight_id = Column(Integer, ForeignKey("flights.id", ondelete="CASCADE"), nullable=False, index=True)
    seat_number = Column(String(16), nullable=False)
    is_booked = Column(Boolean, nullable=False, default=False, index=True)

    flight = relationship("Flight", back_populates="seats")
    bookings = relationship("Booking", back_populates="seat")


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed', 'cancelled')",
            name="ck_booking_status",
        ),
    )

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    booking_ref = Column(String(16), unique=True, nullable=False, index=True)
    user_id = Column(String(128), nullable=False, index=True)
    passenger_name = Column(String(128), nullable=True)
    flight_id = Column(Integer, ForeignKey("flights.id"), nullable=False, index=True)
    seat_id = Column(Integer, ForeignKey("seats.id"), nullable=False, index=True)
    fare_type = Column(String(32), nullable=False, default="Saver")
    payment_method = Column(String(64), nullable=False, default="GCash")
    amount = Column(Numeric(12, 2), nullable=False)
    cancellation_fee = Column(Numeric(12, 2), nullable=False, default=0.0)
    refund_amount = Column(Numeric(12, 2), nullable=False, default=0.0)
    status = Column(String(32), nullable=False, default="confirmed")  # confirmed / cancelled
    created_at = Column(DateTime, nullable=False, default=utc_now)
    cancelled_at = Column(DateTime, nullable=True)

    flight = relationship("Flight", back_populates="bookings")
    seat = relationship("Seat", back_populates="bookings")


class TransactionLog(Base):
    __tablename__ = "transaction_log"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    timestamp = Column(DateTime, nullable=False, default=utc_now, index=True)
    action = Column(String(64), nullable=False, index=True)
    user_id = Column(String(128), nullable=True, index=True)
    booking_ref = Column(String(16), nullable=True, index=True)
    status = Column(String(32), nullable=False)
    details = Column(Text, nullable=True)


class User(Base):
    __tablename__ = "users"

    id = Column(String(36), primary_key=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    password_hash = Column(String(256), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utc_now)


class AuthToken(Base):
    __tablename__ = "auth_tokens"

    token_hash = Column(String(128), primary_key=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=utc_now)


async def init_db() -> None:
    """Create database tables if they do not exist."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db():
    """FastAPI dependency for providing an async database session."""
    async with AsyncSessionLocal() as session:
        yield session
