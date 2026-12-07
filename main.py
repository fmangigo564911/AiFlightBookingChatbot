from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any


from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import ADMIN_RESET_TOKEN, CORS_ORIGINS, logger
from auth import authenticate_token, issue_token, register_user
import schedule_service as schedule
from schedule_service import FlightCreate, FlightUpdate
from nlu import process_message
from seed_data import reset_and_seed_database, seed_database

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting Flight Booking Chatbot application...")
    await seed_database()
    yield
    logger.info("Shutting down Flight Booking Chatbot application...")


app = FastAPI(
    title="Conversational AI Flight Booking Chatbot",
    description="Conversational AI Flight Booking Assistant with Gemini LLM Tool-Calling, 8 Domain Tools, and ACID SQLAlchemy Transaction Engine.",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class ChatRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=128)
    message: str


class Credentials(BaseModel):
    username: str
    password: str


class ChatResponse(BaseModel):
    reply: str
    structured_data: dict[str, Any] | None = None
    flight_results: list[dict[str, Any]] | None = None
    seat_map: dict[str, Any] | None = None
    payment_receipt: dict[str, Any] | None = None
    booking_confirmation: dict[str, Any] | None = None
    booking_history: list[dict[str, Any]] | None = None
    booking_detail: dict[str, Any] | None = None
    reschedule_confirmation: dict[str, Any] | None = None
    state: str | None = None
    session_id: str | None = None


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend index.html not found.")
    return FileResponse(index_file)


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "service": "flight-booking-chatbot"}


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")


@app.post("/api/auth/register")
async def register_endpoint(payload: Credentials):
    try:
        user = await register_user(payload.username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"username": user.username, "message": "Registration successful. Please log in."}


@app.post("/api/auth/login")
async def login_endpoint(payload: Credentials):
    try:
        user, token = await issue_token(payload.username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return {"access_token": token, "token_type": "bearer", "username": user.username}


def _require_admin_token(x_admin_token: str | None) -> None:
    if not ADMIN_RESET_TOKEN or x_admin_token != ADMIN_RESET_TOKEN:
        raise HTTPException(status_code=404, detail="Not found.")


@app.exception_handler(schedule.ScheduleError)
async def handle_schedule_error(request, exc):
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


@app.get("/api/admin/flights")
async def list_flights_endpoint(
    x_admin_token: str | None = Header(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    _require_admin_token(x_admin_token)
    return {"items": await schedule.list_flights(limit, offset), "limit": limit, "offset": offset}


@app.get("/api/admin/flights/{flight_id}")
async def get_flight_endpoint(flight_id: int, x_admin_token: str | None = Header(default=None)):
    _require_admin_token(x_admin_token)
    return await schedule.get_flight(flight_id)


@app.post("/api/admin/flights", status_code=201)
async def create_flight_endpoint(
    payload: FlightCreate,
    x_admin_token: str | None = Header(default=None),
):
    _require_admin_token(x_admin_token)
    return await schedule.create_flight(payload)


@app.patch("/api/admin/flights/{flight_id}")
async def update_flight_endpoint(
    flight_id: int,
    payload: FlightUpdate,
    x_admin_token: str | None = Header(default=None),
):
    _require_admin_token(x_admin_token)
    return await schedule.update_flight(flight_id, payload)


@app.delete("/api/admin/flights/{flight_id}")
async def delete_flight_endpoint(flight_id: int, x_admin_token: str | None = Header(default=None)):
    _require_admin_token(x_admin_token)
    return await schedule.delete_flight(flight_id)


@app.api_route("/api/reset-seed", methods=["POST", "GET"])
async def reset_seed_endpoint(x_admin_token: str | None = Header(default=None)):
    """Drop existing flights/seats/bookings and re-seed 312 Philippine domestic flights."""
    _require_admin_token(x_admin_token)
    summary = await reset_and_seed_database()
    return summary


@app.post("/api/chat", response_model=ChatResponse, response_model_exclude_none=True)
async def chat_endpoint(
    payload: ChatRequest,
    authorization: str | None = Header(default=None),
):
    scheme, _, token = (authorization or "").partition(" ")
    user = await authenticate_token(token if scheme.lower() == "bearer" else None)
    if user is None:
        raise HTTPException(status_code=401, detail="A valid bearer token is required.")

    session_id = user.id
    try:
        result = await process_message(
            session_id=session_id, user_message=payload.message, conversation_id=payload.session_id
        )
        return ChatResponse(
            reply=result["reply"],
            structured_data=result.get("structured_data"),
            flight_results=result.get("flight_results"),
            seat_map=result.get("seat_map"),
            payment_receipt=result.get("payment_receipt"),
            booking_confirmation=result.get("booking_confirmation"),
            booking_history=result.get("booking_history"),
            booking_detail=result.get("booking_detail"),
            reschedule_confirmation=result.get("reschedule_confirmation"),
            state=result.get("state", "IDLE"),
            session_id=payload.session_id or session_id,
        )
    except Exception as exc:
        logger.exception("Unhandled error in /api/chat for session=%s: %s", session_id, exc)
        return ChatResponse(
            reply="I'm sorry, an unexpected error occurred while processing your request. Please try again.",
            session_id=payload.session_id or session_id,
        )
