from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import uuid

from sqlalchemy import delete, select

from models import AsyncSessionLocal, AuthToken, User, utc_now

TOKEN_TTL = timedelta(hours=12)


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=16384,
        r=8,
        p=1,
    )
    return f"scrypt${salt.hex()}${digest.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, salt_hex, digest_hex = encoded.split("$", 2)
        if algorithm != "scrypt":
            return False
        expected = _hash_password(password, bytes.fromhex(salt_hex)).split("$", 2)[2]
        return hmac.compare_digest(expected, digest_hex)
    except (ValueError, TypeError):
        return False


async def register_user(username: str, password: str) -> User:
    clean_username = username.strip().lower()
    if len(clean_username) < 3 or len(clean_username) > 64:
        raise ValueError("Username must be between 3 and 64 characters.")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")

    async with AsyncSessionLocal() as session:
        async with session.begin():
            existing = await session.scalar(select(User).where(User.username == clean_username))
            if existing is not None:
                raise ValueError("Username is already registered.")
            user = User(
                id=str(uuid.uuid4()),
                username=clean_username,
                password_hash=_hash_password(password),
            )
            session.add(user)
            await session.flush()
            return user


async def issue_token(username: str, password: str) -> tuple[User, str]:
    clean_username = username.strip().lower()
    async with AsyncSessionLocal() as session:
        async with session.begin():
            user = await session.scalar(select(User).where(User.username == clean_username))
            if user is None or not _verify_password(password, user.password_hash):
                raise ValueError("Invalid username or password.")

            raw_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            session.add(
                AuthToken(
                    token_hash=token_hash,
                    user_id=user.id,
                    expires_at=utc_now() + TOKEN_TTL,
                )
            )
            await session.execute(
                delete(AuthToken).where(
                    AuthToken.user_id == user.id,
                    AuthToken.expires_at <= utc_now(),
                )
            )
            return user, raw_token


async def authenticate_token(raw_token: str | None) -> User | None:
    if not raw_token:
        return None
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    async with AsyncSessionLocal() as session:
        stmt = (
            select(User)
            .join(AuthToken, AuthToken.user_id == User.id)
            .where(
                AuthToken.token_hash == token_hash,
                AuthToken.expires_at > datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        return await session.scalar(stmt)
