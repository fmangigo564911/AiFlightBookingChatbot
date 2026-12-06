import logging
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "your_key_here")
OPENROUTER_BASE_URL: str = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "google/gemini-2.0-flash-001")
OPENROUTER_FALLBACK_MODEL: str = os.getenv("OPENROUTER_FALLBACK_MODEL", "openrouter/auto")
ADMIN_RESET_TOKEN: str = os.getenv("ADMIN_RESET_TOKEN", "")
_cors_origins = os.getenv("CORS_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000")
CORS_ORIGINS: list[str] = [origin.strip() for origin in _cors_origins.split(",") if origin.strip()]

_raw_db_url = os.getenv("DATABASE_URL", "")
if not _raw_db_url or _raw_db_url == "sqlite+aiosqlite:///./flights.db":
    DATABASE_URL: str = f"sqlite+aiosqlite:///{(BASE_DIR / 'flights.db').as_posix()}"
else:
    DATABASE_URL = _raw_db_url

NLU_CONFIDENCE_THRESHOLD: float = float(os.getenv("NLU_CONFIDENCE_THRESHOLD", "0.7"))

# Canonical Philippine city/island names and common airport code aliases
CITY_ALIASES: dict[str, str] = {
    "manila": "Manila",
    "metro manila": "Manila",
    "mnl": "Manila",
    "naia": "Manila",
    "ncr": "Manila",
    "cebu": "Cebu",
    "cebu city": "Cebu",
    "mactan": "Cebu",
    "ceb": "Cebu",
    "davao": "Davao",
    "davao city": "Davao",
    "dvo": "Davao",
    "dav": "Davao",
    "boracay": "Boracay",
    "caticlan": "Boracay",
    "mph": "Boracay",
    "rtc": "Boracay",
    "kalibo": "Boracay",
    "klb": "Boracay",
    "palawan": "Palawan",
    "puerto princesa": "Palawan",
    "pps": "Palawan",
    "el nido": "El Nido",
    "eni": "El Nido",
    "coron": "Coron",
    "busuanga": "Coron",
    "usu": "Coron",
    "siargao": "Siargao",
    "iao": "Siargao",
    "sayak": "Siargao",
    "bohol": "Bohol",
    "panglao": "Bohol",
    "tagbilaran": "Bohol",
    "tag": "Bohol",
    "iloilo": "Iloilo",
    "iloilo city": "Iloilo",
    "ilo": "Iloilo",
    "bacolod": "Bacolod",
    "bcd": "Bacolod",
    "cagayan de oro": "Cagayan de Oro",
    "cdo": "Cagayan de Oro",
    "cgm": "Cagayan de Oro",
    "cgy": "Cagayan de Oro",
    "cag": "Cagayan de Oro",
    "zamboanga": "Zamboanga",
    "zam": "Zamboanga",
    "general santos": "General Santos",
    "gensan": "General Santos",
    "ges": "General Santos",
    "clark": "Clark",
    "pampanga": "Clark",
    "angeles": "Clark",
    "crk": "Clark",
    "legazpi": "Legazpi",
    "bicol": "Legazpi",
    "daraga": "Legazpi",
    "drp": "Legazpi",
    "lgp": "Legazpi",
    "tacloban": "Tacloban",
    "tac": "Tacloban",
    "dumaguete": "Dumaguete",
    "dgt": "Dumaguete",
    "batanes": "Batanes",
    "basco": "Batanes",
    "bso": "Batanes",
    "laoag": "Laoag",
    "lao": "Laoag",
}

CITY_IATA_CODES: dict[str, str] = {
    "Manila": "MNL",
    "Cebu": "CEB",
    "Davao": "DAV",
    "Boracay": "RTC",
    "Palawan": "PPS",
    "El Nido": "ENI",
    "Coron": "USU",
    "Siargao": "IAO",
    "Bohol": "TAG",
    "Iloilo": "ILO",
    "Bacolod": "BCD",
    "Cagayan de Oro": "CAG",
    "Zamboanga": "ZAM",
    "General Santos": "GES",
    "Clark": "CRK",
    "Legazpi": "DRP",
    "Tacloban": "TAC",
    "Dumaguete": "DGT",
    "Batanes": "BSO",
    "Laoag": "LAO",
}

CITY_DISPLAY_NAMES: dict[str, str] = {
    city: f"{city} ({code})" for city, code in CITY_IATA_CODES.items()
}

VALID_CITIES: set[str] = set(CITY_ALIASES.values())

# Fare types (Saver, Flex, Business)
VALID_FARE_TYPES: dict[str, str] = {
    "saver": "Saver",
    "economy": "Saver",
    "econ": "Saver",
    "regular": "Saver",
    "standard": "Saver",
    "flex": "Flex",
    "flexible": "Flex",
    "premium": "Flex",
    "premium economy": "Flex",
    "business": "Business",
    "business class": "Business",
    "biz": "Business",
    "first": "Business",
    "first class": "Business",
}

VALID_CABIN_CLASSES = VALID_FARE_TYPES

FARE_MULTIPLIERS: dict[str, float] = {
    "Saver": 1.0,
    "Flex": 1.46,
    "Business": 2.96,
}

CABIN_PRICE_MULTIPLIERS = FARE_MULTIPLIERS

FARE_RULES: dict[str, dict[str, object]] = {
    "Saver": {
        "cancel_fee_rate": 0.50,
        "changeable": False,
        "baggage": "20kg checked + 7kg carry-on",
        "cancel_label": "Non-refundable",
        "short_desc": "No changes · 50% cancel fee (>=24h) · 20kg",
    },
    "Flex": {
        "cancel_fee_rate": 0.25,
        "changeable": True,
        "baggage": "20kg checked + 7kg carry-on",
        "cancel_label": "25% cancel fee",
        "short_desc": "Free rebooking · 25% cancel fee · 20kg",
    },
    "Business": {
        "cancel_fee_rate": 0.10,
        "changeable": True,
        "baggage": "30kg checked + 7kg carry-on",
        "cancel_label": "10% cancel fee",
        "short_desc": "Free rebooking · 10% cancel fee · 30kg",
    },
}

PAYMENT_METHOD_ALIASES: dict[str, str] = {
    "gcash": "GCash",
    "g-cash": "GCash",
    "maya": "Maya",
    "paymaya": "Maya",
    "visa": "Visa",
    "mastercard": "Mastercard",
    "master card": "Mastercard",
    "credit": "Visa",
    "credit card": "Visa",
    "debit": "Visa",
    "debit card": "Visa",
    "card": "Visa",
    "over-the-counter": "Over-the-counter",
    "over the counter": "Over-the-counter",
    "otc": "Over-the-counter",
    "7-eleven": "Over-the-counter (7-Eleven)",
    "7 eleven": "Over-the-counter (7-Eleven)",
    "711": "Over-the-counter (7-Eleven)",
    "cebuana": "Over-the-counter (Cebuana)",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("flight_chatbot")


def normalize_city(city_input: str | None) -> str | None:
    """Normalize a Philippine city name or airport code to its canonical city name, or None if invalid."""
    if not city_input or not isinstance(city_input, str):
        return None
    cleaned = city_input.strip().lower()
    return CITY_ALIASES.get(cleaned)


def normalize_cabin(cabin_input: str | None) -> str | None:
    """Normalize a fare/cabin string to Saver, Flex, or Business, or None if invalid."""
    if not cabin_input or not isinstance(cabin_input, str):
        return None
    cleaned = cabin_input.strip().lower()
    return VALID_FARE_TYPES.get(cleaned)


def normalize_payment_method(method_input: str | None) -> str | None:
    """Normalize a payment method string to one of the supported PH payment methods, or None."""
    if not method_input or not isinstance(method_input, str):
        return None
    cleaned = method_input.strip().lower()
    if cleaned in PAYMENT_METHOD_ALIASES:
        return PAYMENT_METHOD_ALIASES[cleaned]
    for key, canonical in PAYMENT_METHOD_ALIASES.items():
        if key in cleaned:
            return canonical
    return None


def format_php(amount: float | int) -> str:
    """Format an amount in Philippine Pesos as '₱1,299' (or with decimals if non-integer)."""
    val = float(amount)
    if abs(val - round(val)) < 0.005:
        return f"₱{int(round(val)):,}"
    return f"₱{val:,.2f}"
