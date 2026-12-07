"""Handle the reservation desk's route, fare, seat and demo checkout controls."""
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from config import format_php, normalize_city
from tools import book_flight, get_booking, get_booking_history, get_seat_map, prepare_checkout, search_flights


ROUTE = re.compile(
    r"(?:(?:can|could|would) you\s+)?(?:please\s+)?"
    r"(?:(?:search(?: for)?|find|show|suggest|recommend)(?: me)?\s+)?"
    r"(?:(?:a |the )?(?:direct )?(?:flights?|routes?)\s+)?(?:(?:from|for)\s+)?"
    r"(?P<origin>[a-z ]+?)\s+(?:to|→)\s+(?P<destination>[a-z ]+?)(?:\s+(?:on\s+)?"
    r"(?P<date>today|tomorrow|day after tomorrow|\d{4}-\d{1,2}-\d{1,2}|"
    r"(?:next )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"[a-z]{3,9} \d{1,2}(?:,? \d{4})?))?[.!?]?", re.I
)
FARE = re.compile(r"Select flight .+ \(ID (\d+)\) (Saver|Flex|Business)", re.I)
SEAT = re.compile(r"Select seat ([1-9]\d*[A-F]) on flight .+ \(ID (\d+)\)", re.I)
METHODS = {"gcash": "GCash", "maya": "Maya", "visa": "Visa", "mastercard": "Mastercard",
           "over-the-counter": "Over-the-counter"}


@dataclass
class Selection:
    fares: dict = field(default_factory=dict)
    flight_id: int | None = None
    seat: str = ""
    method: str = ""
    example: str = ""
    user_name: str | None = None

    @classmethod
    def from_flights(cls, flights):
        selection = cls()
        for flight in flights[:6]:
            for tier, fid in flight["tier_flight_ids"].items():
                selection.fares[fid] = (tier, flight["fares"].get(tier), flight["flight_number"])
        return selection

    @classmethod
    def from_checkout(cls, details):
        fid = details["flight_id"]
        fare = (details["fare_type"], details["price"], details["flight_number"])
        return cls(fares={fid: fare}, flight_id=fid, seat=details["seat"], user_name=details["user_name"])


def _date_arg(value):
    if not re.fullmatch(r"[a-zA-Z]+ \d{1,2}(?:,? \d{4})?", value):
        return value
    parts = value.replace(",", "").split()
    today = date.today()
    year = int(parts[2]) if len(parts) == 3 else today.year
    try:
        month = datetime.strptime(parts[0][:3].title(), "%b").month
        requested = date(year, month, int(parts[1]))
        if len(parts) == 2 and requested < today:
            requested = requested.replace(year=year + 1)
        return requested.isoformat()
    except ValueError:
        return value


async def handle_booking_control(message, user_id, key, selections):
    """Return (tool, result, wording, state), or None for a free-form AI turn."""
    message = message.strip()
    route = ROUTE.fullmatch(message)
    if route and normalize_city(route["origin"]) and normalize_city(route["destination"]):
        selections.pop(key, None)
        origin, destination = route["origin"], route["destination"]
        result = await search_flights(origin, destination, _date_arg(route["date"]) if route["date"] else None)
        if result.get("status") == "route_dates":
            return "search_flights", result, result["message"], "SELECTING"
        prefix = ""
        if result.get("suggested_date") and result["suggested_date"] > result["date"]:
            prefix = f"No departures on {result['date']}. "
            result = await search_flights(origin, destination, result["suggested_date"])
        selections[key] = Selection.from_flights(result.get("flights", []))
        reply = result.get("error") or f"{prefix}Showing {result['departure_code']} → {result['destination_code']} on {result['date']}. Choose a fare to see seats."
        return "search_flights", result, reply, None

    if message.casefold() in {"show my bookings", "my bookings"}:
        selections.pop(key, None)
        result = await get_booking_history(session_id=user_id)
        reply = "Here are your recent reservations." if result["booking_history"] else "You have no bookings yet. Choose a route to get started."
        return "get_booking_history", result, reply, None

    detail = re.fullmatch(r"View booking ([a-z0-9]{6})", message, re.I)
    if detail:
        selections.pop(key, None)
        result = await get_booking(detail[1], session_id=user_id)
        return "get_booking", result, result.get("error") or f"Reservation {detail[1]}.", None

    selection = selections.get(key)
    if message.casefold() == "confirm demo payment" and not (selection and selection.example):
        return "", {}, "Choose a fare, seat and demo payment method before confirming.", "ACTIVE"
    if selection is None:
        return None
    fare = FARE.fullmatch(message)
    if fare and int(fare[1]) in selection.fares:
        fid = int(fare[1])
        selection.flight_id, selection.seat, selection.method, selection.example = fid, "", "", ""
        result = await get_seat_map(fid)
        return "get_seat_map", result, result.get("error") or f"Choose an open seat on {selection.fares[fid][2]}.", None
    if selection.flight_id is None:
        return None

    fid = selection.flight_id
    tier, price, number = selection.fares[fid]
    seat = SEAT.fullmatch(message)
    typed = re.fullmatch(r"(?:seat\s+)?([1-9]\d*[A-F])", message, re.I)
    if (seat and int(seat[2]) == fid) or typed:
        selection.seat, selection.method, selection.example = "", "", ""
        result = await prepare_checkout(fid, (seat or typed)[1], user_name=selection.user_name)
        if "checkout" not in result:
            return "prepare_checkout", result, result["error"], None
        selection.seat = result["checkout"]["seat"]
        return "prepare_checkout", result, result["message"], "CONFIRMING"
    if message.casefold() == "go back":
        selection.seat, selection.method, selection.example = "", "", ""
        result = await get_seat_map(fid)
        return "get_seat_map", result, result.get("error") or "Choose another open seat.", None
    if not selection.seat:
        return None
    if message.casefold() == "change payment method":
        selection.method = selection.example = ""
        return "", {}, f"Choose a demo payment method for seat {selection.seat}.", "CONFIRMING"

    method = METHODS.get(message.casefold())
    if method:
        result = await book_flight(fid, selection.seat, tier, method, session_id=user_id)
        selection.method, selection.example = method, result.get("payment_example", "")
        if not selection.example:
            return "book_flight", result, result["error"], None
        return "", {}, f"Book {number}, seat {selection.seat}, for {format_php(price)} via simulated {method}? Select **Confirm demo payment** to finish.", "AWAITING_PAYMENT"
    if message.casefold() == "confirm demo payment" and selection.example:
        example, selection.example = selection.example, ""
        result = await book_flight(fid, selection.seat, tier, selection.method, example,
                                   user_name=selection.user_name, session_id=user_id)
        booking = result.get("booking_confirmation")
        if booking:
            if selections.get(key) is selection:
                selections.pop(key, None)
            return "book_flight", result, f"Booking {booking['booking_ref']} confirmed. Your seat is {booking['seat_number']} on {number}.", None
        return "book_flight", result, result.get("error", "Please choose a payment method and try again."), "CONFIRMING"
    return None
