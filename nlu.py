import asyncio
from datetime import datetime
import json
import os
from typing import Any
from openai import AsyncOpenAI

from config import GEMINI_API_KEY, GEMINI_MODEL, logger
from tools import execute_tool
from local_booking import Selection, handle_booking_control

client = AsyncOpenAI(
    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    timeout=30.0,
    max_retries=1,
    api_key=GEMINI_API_KEY,
) if GEMINI_API_KEY else None

# Per-session conversation history
SESSION_MESSAGES: dict[str, list[dict[str, Any]]] = {}
LOCAL_SELECTIONS: dict[str, Selection] = {}

SYSTEM_PROMPT = """You are SkyBot, a Philippine domestic flight booking agent. You are NOT a form-filling machine. You are a knowledgeable travel agent who makes decisions for the user.

## Personality rules (CRITICAL — follow these or the bot feels broken)

1. NEVER repeat the same sentence or question twice. If you already asked for a date and the user didn't give one, do NOT ask again. Move forward with a default or offer a concrete alternative.
2. NEVER end two consecutive messages with a question. At least one in every pair must be a statement or action.
3. When the user is indecisive ("I don't know," "suggest something," "which is better?"), YOU DECIDE. Pick one. Give a one-line reason. Then move to the next step. Do NOT list options and ask "which one?"
4. When a flight is unavailable, take initiative once: use the tool's suggested next date or direct alternative, then explain what you checked. Never keep asking the user to approve every date.
5. When the user says "Yes" to a compound question ("check another date OR suggest another destination"), pick the most logical one and execute it. Do NOT ask them to clarify which one.
6. Be concise. Max 3 sentences per response unless showing flight results. No "How may I help you?" No "I am SkyBot, your Philippine domestic flight booking agent." Just talk.
7. Use casual-professional tone. "Palawan's your best bet for swimming — El Nido and Coron are unreal. When are you heading?" NOT "Palawan offers a wider variety of islands and lagoons."
8. If the user says "thank you" or "that's all," acknowledge and close: "Done. Safe travels. Ping me if plans change."
9. Keep the traveler's stated origin, destination, and requested date across turns. If the origin or date is unknown, ask for it. Treat a bare day number as a day in the travel month under discussion. When the traveler changes an airport or date, search again using the updated details.
10. If the destination is a city without an airport, explain the nearest airport and transfer before searching. For Tagaytay, use Manila (MNL), then search Davao → Manila. Do not silently replace Tagaytay with Manila.
11. For a new booking, once the traveler picks a seat, call prepare_checkout with the selected fare's flight_id and seat. The app displays payment buttons and handles confirmation. Never request card numbers, OTPs, payer details, or a typed payment method. Use change_booking for rescheduling.

## Tool usage rules
- Call `suggest_destination` when the user says "suggest," "recommend," "where should I go," or "I want to [activity]" (swimming, beaches, surfing, mountains, cool weather, budget, islands, food). Pick the top recommendation decisively instead of listing options.
- When both airports are known, call search_flights for those exact airports, even when the traveler asks for a recommendation. Omit the date to look up upcoming direct departures. Use the timetable for all claims about routes. Only offer a connection if each leg and its timing have been verified. Keep the requested destination until the traveler chooses another one.
- When `get_seat_map` is called, state the exact summary (e.g. "62 of 90 seats available. Tap a seat on the map to lock it."). Do NOT output a text list of available seat numbers (like "Row 1: 1A, 1B...") since the visual grid shows all seats.
- Always use tools for flight searches, seat maps, bookings, cancellations, reschedules, history, and status. Never invent flight numbers, prices, or booking references.
- Use ₱ for prices (e.g. ₱1,299) and 24h time format (e.g. 14:30). Never use exclamation marks."""

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_flights",
            "description": "Search available flights between two PH domestic airports",
            "parameters": {
                "type": "object",
                "properties": {
                    "departure": {
                        "type": "string",
                        "description": "Origin city or airport code (e.g. MNL, CEB, DAV, CAG, RTC, PPS, IAO, TAG, CRK)",
                    },
                    "destination": {
                        "type": "string",
                        "description": "Destination city or airport code (e.g. CEB, RTC, PPS, IAO, DAV, TAG, BSO, USU)",
                    },
                    "date": {
                        "type": "string",
                        "description": "Travel date in YYYY-MM-DD format (or relative like 'tomorrow')",
                    },
                    "passengers": {
                        "type": "integer",
                        "default": 1,
                        "description": "Number of passengers (default 1)",
                    },
                    "fare_type": {
                        "type": "string",
                        "enum": ["saver", "flex", "business"],
                        "default": "saver",
                        "description": "Fare tier: saver, flex, or business",
                    },
                },
                "required": ["departure", "destination"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_seat_map",
            "description": "Query the actual seat inventory and availability for a specific flight_id",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {
                        "type": "integer",
                        "description": "Numeric database ID of the flight",
                    }
                },
                "required": ["flight_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_checkout",
            "description": "Verify the chosen seat and open the clickable demo payment options for a new booking.",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {
                        "type": "integer",
                        "description": "Numeric database ID of the selected flight",
                    },
                    "seat": {
                        "type": "string",
                        "description": "Selected seat number (e.g. '2C', '4A', '10B')",
                    },
                    "passengers": {
                        "type": "integer",
                        "default": 1,
                    },
                    "user_name": {
                        "type": "string",
                        "description": "Passenger name if known from conversation",
                    },
                },
                "required": ["flight_id", "seat"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_booking",
            "description": "Cancel an existing booking by its 6-character booking_ref, releasing the seat and calculating the refund",
            "parameters": {
                "type": "object",
                "properties": {
                    "booking_ref": {
                        "type": "string",
                        "description": "6-character alphanumeric booking reference (e.g. KX7M2P)",
                    }
                },
                "required": ["booking_ref"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "change_booking",
            "description": "Reschedule or change an existing booking to a new date (or execute the change if new_flight_id and new_seat are chosen)",
            "parameters": {
                "type": "object",
                "properties": {
                    "booking_ref": {
                        "type": "string",
                        "description": "6-character alphanumeric booking reference",
                    },
                    "new_date": {
                        "type": "string",
                        "description": "New travel date in YYYY-MM-DD format",
                    },
                    "new_flight_id": {
                        "type": "integer",
                        "description": "Optional numeric flight_id of the replacement flight once selected by the user",
                    },
                    "new_seat": {
                        "type": "string",
                        "description": "Optional seat number on the replacement flight (e.g. '3B') once selected by the user",
                    },
                },
                "required": ["booking_ref", "new_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_booking",
            "description": "Look up full details and status of a booking by its 6-character booking_ref",
            "parameters": {
                "type": "object",
                "properties": {
                    "booking_ref": {
                        "type": "string",
                        "description": "6-character alphanumeric booking reference (e.g. KX7M2P)",
                    }
                },
                "required": ["booking_ref"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_booking_history",
            "description": "Get the list of up to 5 most recent bookings for the user/session",
            "parameters": {
                "type": "object",
                "properties": {
                    "user_name": {
                        "type": "string",
                        "description": "Passenger name (or empty string to fetch current session bookings)",
                    }
                },
                "required": ["user_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_flight_status",
            "description": "Check flight status (on_time, delayed, cancelled) and open seat count for a flight number",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_number": {
                        "type": "string",
                        "description": "Flight number (e.g. '5J 561', 'PR 1845')",
                    },
                    "date": {
                        "type": "string",
                        "description": "Optional flight date in YYYY-MM-DD format",
                    },
                },
                "required": ["flight_number"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_destination",
            "description": "Returns top 1-2 Philippine domestic destinations matching the user's interest (swimming, beaches, surfing, mountains, cool weather, budget, islands, food). Call when the user says 'suggest', 'recommend', 'where should I go', or 'I want to [activity]'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {
                        "type": "string",
                        "description": "Traveler's departure city or airport code. Ask if unknown.",
                    },
                    "interest": {
                        "type": "string",
                        "description": "Activity or travel vibe (e.g. swimming, beaches, surfing, mountains, cool weather, budget, islands, food)",
                    },
                },
                "required": ["origin", "interest"],
            },
        },
    },
]


def get_session_messages(session_id: str) -> list[dict[str, Any]]:
    """Retrieve the message history list for `session_id`."""
    if session_id not in SESSION_MESSAGES:
        SESSION_MESSAGES[session_id] = []
    return SESSION_MESSAGES[session_id]


def save_session_message(session_id: str, role: str, content: str) -> None:
    """Append a message to the session history."""
    msgs = get_session_messages(session_id)
    msgs.append({"role": role, "content": content})


def _build_full_system_prompt() -> str:
    today_str = datetime.now().strftime("%Y-%m-%d (%A)")
    return f"{SYSTEM_PROMPT}\n\nCurrent date: {today_str}."


def extract_cards(tool_outputs: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """
    Extract structured UI cards (flight_results, seat_map, payment_receipt, booking_confirmation,
    booking_history, booking_detail, reschedule_confirmation, state) from the tool results executed in this turn.
    """
    cards: dict[str, Any] = {}
    state = "ACTIVE"

    for func_name, res in tool_outputs:
        if not isinstance(res, dict):
            continue

        if res.get("alternatives") and res.get("fare_type") == "Saver" and res.get("passengers") == 1:
            cards["search_alternatives"] = res["alternatives"]

        if "flights" in res and isinstance(res["flights"], list) and len(res["flights"]) > 0:
            cards["flight_results"] = res["flights"][:6]
            state = "SELECTING"

        if "seat_map" in res and isinstance(res["seat_map"], dict):
            sm_copy = dict(res["seat_map"])
            cards["seat_map"] = sm_copy
            if sm_copy.get("selected_seat"):
                state = "CONFIRMING"
            else:
                state = "SELECTING_SEAT"

        if func_name == "prepare_checkout" and res.get("checkout"):
            state = "CONFIRMING"
            cards.pop("seat_map", None)

        if "booking_history" in res and isinstance(res["booking_history"], list):
            cards["booking_history"] = res["booking_history"]
            state = "BROWSING_BOOKINGS"

        if "booking_detail" in res and isinstance(res["booking_detail"], dict):
            cards["booking_detail"] = res["booking_detail"]

        if "reschedule_confirmation" in res and isinstance(res["reschedule_confirmation"], dict):
            cards["reschedule_confirmation"] = res["reschedule_confirmation"]
            cards.pop("seat_map", None)
            state = "BOOKED"

        if "payment_receipt" in res and isinstance(res["payment_receipt"], dict):
            cards["payment_receipt"] = res["payment_receipt"]

        if "booking_confirmation" in res and isinstance(res["booking_confirmation"], dict):
            cards["booking_confirmation"] = res["booking_confirmation"]
            cards.pop("seat_map", None)
            state = "BOOKED"

        if func_name == "cancel_booking" and res.get("status") == "ok":
            state = "IDLE"

    if state != "SELECTING_SEAT":
        cards.pop("seat_map", None)

    cards["state"] = state
    return cards


def _compact_tool_result_for_llm(func_name: str, result: dict[str, Any]) -> dict[str, Any]:
    """Create a token-efficient summary of tool output for the LLM context while preserving full data for UI cards."""
    if not isinstance(result, dict):
        return {"result": str(result)}

    if func_name == "search_flights" and "flights" in result:
        compact_flights = [
            {
                "id": f.get("id"),
                "flight_number": f.get("flight_number"),
                "airline": f.get("airline"),
                "route": f.get("route") or f"{f.get('departure_code')} → {f.get('destination_code')}",
                "date": f.get("date"),
                "time": f.get("time") or f"{f.get('dep_time_24h')} → {f.get('arr_time_24h')}",
                "duration": f.get("duration"),
                "seats_available": f.get("seats_available", f.get("available_seats")),
                "fares": f.get("fares"),
                "tier_flight_ids": f.get("tier_flight_ids"),
                "status": f.get("status"),
            }
            for f in (result.get("flights") or [])[:6]
        ]
        return {
            "status": result.get("status"),
            "error": result.get("error"),
            "nearest_airport": result.get("nearest_airport"),
            "date": result.get("date"),
            "schedule_start": result.get("schedule_start"),
            "schedule_end": result.get("schedule_end"),
            "suggested_date": result.get("suggested_date"),
            "message": result.get("message"),
            "alternatives": result.get("alternatives", []),
            "flights": compact_flights,
        }

    if func_name == "get_seat_map" and "seat_map" in result:
        sm = result["seat_map"]
        avail = result.get("available_count", sm.get("available_count", 0))
        tot = result.get("total_seats", sm.get("total_seats", 90))
        return {
            "status": result.get("status"),
            "flight_id": sm.get("flight_id"),
            "flight_number": sm.get("flight_number"),
            "route": sm.get("route"),
            "availability_summary": f"{avail} of {tot} seats available",
        }

    if func_name == "book_flight" and result.get("status") == "ok":
        bc = result.get("booking_confirmation") or {}
        return {
            "status": "ok",
            "booking_ref": bc.get("booking_ref"),
            "flight_number": bc.get("flight_number"),
            "route": f"{bc.get('departure_code')}->{bc.get('destination_code')}",
            "date": bc.get("date"),
            "dep": bc.get("dep_time_24h"),
            "seat": bc.get("seat_number"),
            "fare_type": bc.get("fare_type"),
            "amount_formatted": bc.get("amount_formatted"),
            "payment_method": bc.get("payment_method"),
            "passenger_name": bc.get("passenger_name"),
        }

    if func_name == "change_booking" and "flights" in result:
        compact_flights = [
            {
                "id": f.get("id"),
                "flight_number": f.get("flight_number"),
                "date": f.get("date"),
                "dep": f.get("dep_time_24h"),
                "arr": f.get("arr_time_24h"),
                "price": f.get("price_formatted"),
            }
            for f in (result.get("flights") or [])[:5]
        ]
        return {
            "status": result.get("status"),
            "error": result.get("error"),
            "note": result.get("note"),
            "flights": compact_flights,
        }

    return result


async def _call_gemini(
    messages: list[dict[str, Any]],
    use_tools: bool = True,
):
    kwargs = {"tools": TOOLS} if use_tools else {}
    return await client.chat.completions.create(
        model=GEMINI_MODEL, messages=messages, max_tokens=2048, **kwargs
    )


def _fallback_reply_from_tools(tool_outputs: list[tuple[str, dict[str, Any]]]) -> str:
    """Format a concise SkyBot response from tool outputs if the model returned an empty text body."""
    if not tool_outputs:
        return "Where are you flying from and when are you heading out?"
    func_name, res = tool_outputs[-1]
    if not isinstance(res, dict):
        return "Done. Let me know what you'd like to do next."
    if res.get("error"):
        return str(res["error"])
    if func_name == "suggest_destination" and res.get("top_pick"):
        tp = res["top_pick"]
        return f"{tp['destination']} ({tp['code']}) is your best bet — {tp['reason']} When are you heading?"
    if func_name == "search_flights":
        if res.get("status") == "route_dates":
            return res["message"]
        flights = res.get("flights") or []
        if not flights:
            return str(res.get("error") or "No published flights were found for that date.")
        top = flights[0]
        note = f"{res['note']} " if res.get("note") else ""
        return (
            f"{note}Here are the top options for {res.get('departure_code', '')} → {res.get('destination_code', '')}. "
            f"{top['flight_number']} at {top['dep_time_24h']} ({top['price_formatted']}) is the best pick. Want me to pull up seats for it?"
        )
    if func_name == "get_seat_map" and res.get("seat_map"):
        sm = res["seat_map"]
        avail = res.get("available_count", sm.get("available_count", 0))
        tot = res.get("total_seats", sm.get("total_seats", 90))
        return f"Seat map for {sm['flight_number']} ({sm['route']}): {avail} of {tot} seats available. Choose an open seat."
    if func_name == "book_flight" and res.get("booking_confirmation"):
        bc = res["booking_confirmation"]
        return f"Confirmed. Booking {bc['booking_ref']} on {bc['flight_number']} ({bc['departure_code']} → {bc['destination_code']}) seat {bc['seat_number']} for {bc['amount_formatted']} via {bc['payment_method']}."
    if func_name == "cancel_booking" and res.get("status") == "ok":
        return f"Booking {res['booking_ref']} cancelled. Fee: {res['cancellation_fee']}. Refund: {res['refund_amount']} to {res['payment_method']}."
    if func_name == "get_flight_status" and res.get("flight"):
        f = res["flight"]
        st = res.get("flight_status", "on_time")
        return f"{f['flight_number']} ({f['departure_code']} → {f['destination_code']} at {f['dep_time_24h']}) is {st} with {res.get('available_seats', 0)} open seats."
    return "Here are the latest details from the reservations desk."


async def process_message(
    session_id: str, user_message: str, conversation_id: str | None = None
) -> dict[str, Any]:
    """
    Send user message + conversation history + tool definitions to Gemini,
    execute any requested tools in `tools.py`, and return the LLM's natural-language response
    along with structured UI cards.
    """
    key = f"{session_id}:{conversation_id or session_id}"
    history = get_session_messages(key)
    local = await handle_booking_control(user_message, session_id, key, LOCAL_SELECTIONS)
    if local is not None:
        tool, result, reply, state = local
        cards = extract_cards([(tool, result)])
        if state:
            cards["state"] = state
        history.extend([{"role": "user", "content": user_message}, {"role": "assistant", "content": reply}])
        return {"reply": reply, "structured_data": cards, **cards}

    if client is None:
        return {
            "reply": "Gemini chat needs an API key. You can still choose a route above to book a flight or open My Bookings.",
            "state": "IDLE",
        }

    delay_sec = float(os.getenv("SKYBOT_THINKING_DELAY", "0.8"))
    if delay_sec > 0:
        await asyncio.sleep(delay_sec)

    messages = history.copy()
    messages.append({"role": "user", "content": user_message})

    sys_prompt = _build_full_system_prompt()
    tool_outputs: list[tuple[str, dict[str, Any]]] = []

    try:
        # Allow up to 3 tool-calling rounds in case the LLM chains tools (e.g., search_flights -> get_seat_map)
        reply = ""
        for _round in range(3):
            response = await _call_gemini(
                messages=[{"role": "system", "content": sys_prompt}] + messages,
                use_tools=True,
            )
            msg = response.choices[0].message

            if not msg.tool_calls:
                reply = msg.content or ""
                break

            # Append assistant message containing tool_calls
            assistant_tool_msg: dict[str, Any] = {
                "role": "assistant",
                "content": msg.content or "",
                # Gemini can attach a thought signature to a tool call. Echo it on the next turn.
                "tool_calls": [tc.model_dump(exclude_none=True) for tc in msg.tool_calls],
            }
            messages.append(assistant_tool_msg)

            for tool_call in msg.tool_calls:
                func_name = tool_call.function.name
                try:
                    func_args = json.loads(tool_call.function.arguments or "{}")
                except json.JSONDecodeError:
                    func_args = {}

                if func_name not in {tool["function"]["name"] for tool in TOOLS}:
                    result = {"status": "error", "error": "Unknown chat tool."}
                else:
                    result = await execute_tool(func_name, func_args, session_id=session_id)
                tool_outputs.append((func_name, result))
                compact_result = _compact_tool_result_for_llm(func_name, result)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": json.dumps(compact_result),
                    }
                )
            if func_name == "prepare_checkout" and "checkout" in result:
                reply = result["message"]
                break
            # A single unsuccessful search already contains the verified options.
            # Return them directly so the model cannot invent dates on a second pass.
            if len(msg.tool_calls) == 1 and func_name == "search_flights" and result.get("status") in {"no_schedule", "route_dates"}:
                reply = result.get("error") or result["message"]
                break
        else:
            # Final pass without tools if max tool rounds reached
            response2 = await _call_gemini(
                messages=[{"role": "system", "content": sys_prompt}] + messages,
                use_tools=False,
            )
            reply = response2.choices[0].message.content or ""

        raw_reply = (reply or "").strip()
        if not raw_reply:
            raw_reply = _fallback_reply_from_tools(tool_outputs)
        clean_reply = raw_reply.replace("!", ".")
    except Exception as exc:
        logger.exception("Gemini tool-calling failed for session=%s: %s", session_id, exc)
        if not tool_outputs:
            return {
                "reply": "Free-form chat is temporarily unavailable. Choose a route above to search the timetable, or select My Bookings to view reservations.",
                "structured_data": {},
                "state": "IDLE",
            }
        # A tool may already have taken payment before the model lost its connection.
        clean_reply = _fallback_reply_from_tools(tool_outputs)
        messages = history + [{"role": "user", "content": user_message}]

    messages.append({"role": "assistant", "content": clean_reply})
    for name, result in tool_outputs:
        if name == "search_flights" and result.get("passengers", 1) == 1:
            LOCAL_SELECTIONS[key] = Selection.from_flights(result.get("flights", []))
        elif name == "prepare_checkout" and "checkout" in result:
            LOCAL_SELECTIONS[key] = Selection.from_checkout(result["checkout"])
        elif name == "get_seat_map" and result.get("seat_map"):
            selection = LOCAL_SELECTIONS.get(key)
            fid = result["seat_map"]["flight_id"]
            if selection and fid in selection.fares:
                selection.flight_id = fid
                selection.seat = selection.method = selection.example = ""
            else:
                LOCAL_SELECTIONS.pop(key, None)
        elif name != "get_seat_map":
            LOCAL_SELECTIONS.pop(key, None)
    history[:] = messages
    cards = extract_cards(tool_outputs)
    return {"reply": clean_reply, "structured_data": cards, **cards}
