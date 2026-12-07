"""Who you are, what you may do, and the one table that answers the second question.

Every route is listed in `PERMISSIONS`; `api.deps.access_control` refuses a route that is not
in it, so a new endpoint cannot go live unguarded by accident. Passwords are hashed with
argon2id; tokens are short-lived HS256 JWTs (15 minute access, 7 day refresh), and five failed
logins lock an account for fifteen minutes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .engine.thresholds import aware
from .models import User

DRIVER = "driver"
DISPATCHER = "dispatcher"
FLEET_MANAGER = "fleet_manager"
ROLES: tuple[str, ...] = (DRIVER, DISPATCHER, FLEET_MANAGER)

ACCESS = "access"
REFRESH = "refresh"

# `PUBLIC` is a role list that means "no token at all"; every other entry names the roles
# allowed to call the route. The matrix is keyed by (method, path template) and iterated by
# tests/test_permissions.py, which calls each route as each role.
PUBLIC: tuple[str, ...] = ("*",)
ANY_ROLE: tuple[str, ...] = ROLES
FLEET_READERS: tuple[str, ...] = (DISPATCHER, FLEET_MANAGER)
ALERT_READERS: tuple[str, ...] = (DISPATCHER, FLEET_MANAGER)
ALERT_DECIDERS: tuple[str, ...] = (DISPATCHER, FLEET_MANAGER)
MANAGERS: tuple[str, ...] = (FLEET_MANAGER,)

PERMISSIONS: dict[tuple[str, str], tuple[str, ...]] = {
    ("GET", "/healthz"): PUBLIC,
    ("GET", "/readyz"): PUBLIC,
    ("POST", "/api/v1/webhooks/samsara"): PUBLIC,
    ("POST", "/api/v1/auth/login"): PUBLIC,
    ("POST", "/api/v1/auth/refresh"): PUBLIC,
    ("GET", "/api/v1/auth/me"): ANY_ROLE,
    ("GET", "/api/v1/fleet"): FLEET_READERS,
    ("GET", "/api/v1/vehicles/{vehicle_id}/telemetry"): FLEET_READERS + (DRIVER,),
    ("GET", "/api/v1/alerts"): ALERT_READERS,
    ("GET", "/api/v1/alerts/{alert_key}"): ALERT_READERS,
    ("POST", "/api/v1/alerts/{alert_key}/acknowledge"): ALERT_DECIDERS,
    ("POST", "/api/v1/alerts/{alert_key}/resolve"): ALERT_DECIDERS,
    ("POST", "/api/v1/driver/shifts/start"): (DRIVER,),
    ("POST", "/api/v1/driver/shifts/end"): (DRIVER,),
    ("GET", "/api/v1/driver/shifts/current"): (DRIVER,),
    ("POST", "/api/v1/driver/stops/{stop_id}/arrive"): (DRIVER,),
    ("POST", "/api/v1/driver/stops/{stop_id}/pod"): (DRIVER,),
    ("POST", "/api/v1/admin/vehicles/import"): MANAGERS,
    ("GET", "/api/v1/admin/vehicles"): MANAGERS,
    ("GET", "/api/v1/exports/shipments/{code}.json"): MANAGERS,
    ("GET", "/api/v1/exports/shipments/{code}.csv"): MANAGERS,
    ("GET", "/api/v1/exports/shipments/{code}.pdf"): MANAGERS,
    ("GET", "/api/v1/exports/range.csv"): MANAGERS,
    ("GET", "/api/v1/audit/verify"): MANAGERS,
    ("GET", "/api/v1/audit/log"): MANAGERS,
    ("POST", "/api/v1/admin/retention/purge"): MANAGERS,
    # The screens: a public shell that fetches everything through the matrix above.
    ("GET", "/"): PUBLIC,
    ("GET", "/ui"): PUBLIC,
    ("GET", "/ui/app.js"): PUBLIC,
    ("GET", "/ui/app.css"): PUBLIC,
}

PUBLIC_PATHS: frozenset[tuple[str, str]] = frozenset(
    key for key, roles in PERMISSIONS.items() if roles == PUBLIC
)

TOKEN_ALGORITHM = "HS256"
MIN_PASSWORD = 10
_MIN_EMAIL = 3
_MAX_EMAIL = 254

_hasher = PasswordHasher(time_cost=2, memory_cost=32 * 1024, parallelism=2)
_dummy_hash = _hasher.hash("not-a-real-password")


class AuthError(Exception):
    """A refused sign-in. 401 for bad credentials, 423 while an account is locked."""

    status_code = 401
    code = "invalid_credentials"

    def __init__(self, detail: str = "email or password is incorrect") -> None:
        super().__init__(detail)
        self.detail = detail


class LockedOut(AuthError):
    status_code = 423
    code = "locked_out"


class TokenError(Exception):
    """A token that is missing, expired, the wrong kind, or not signed by us."""


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password must be at least {MIN_PASSWORD} characters")
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def normalise_email(email: str) -> str:
    clean = (email or "").strip().lower()
    if not _MIN_EMAIL <= len(clean) <= _MAX_EMAIL or "@" not in clean:
        raise ValueError("a valid email address is required")
    return clean


def create_user(
    session: Session,
    *,
    email: str,
    password: str,
    name: str,
    role: str,
    phone: str | None = None,
    sms_alerts: bool = False,
) -> User:
    """The only way a user is created: validates the role, hashes the password, commits."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if not name.strip():
        raise ValueError("name is required")
    user = User(
        email=normalise_email(email),
        password_hash=hash_password(password),
        name=name.strip(),
        role=role,
        phone=(phone or "").strip() or None,
        sms_alerts=sms_alerts,
    )
    session.add(user)
    session.commit()
    return user


def authenticate(
    session: Session,
    email: str,
    password: str,
    *,
    max_failures: int = 5,
    lockout_minutes: int = 15,
    now: datetime | None = None,
) -> User:
    """Check a password, count the failure, and lock the account on the fifth one.

    An unknown email costs the same argon2 verification as a real one, so the response time
    does not tell an attacker whether the address exists.
    """
    moment = now or datetime.now(UTC)
    try:
        clean = normalise_email(email)
    except ValueError:
        verify_password(_dummy_hash, password)
        raise AuthError("email or password is incorrect") from None
    user = session.execute(select(User).where(User.email == clean)).scalar_one_or_none()
    if user is None:
        verify_password(_dummy_hash, password)
        raise AuthError("email or password is incorrect")
    if not user.active:
        raise AuthError("this account is not active")
    if user.locked_until is not None and aware(user.locked_until) > moment:
        minutes = max(1, int((aware(user.locked_until) - moment).total_seconds() // 60) + 1)
        raise LockedOut(f"too many failed attempts; try again in about {minutes} minutes")
    if verify_password(user.password_hash, password):
        user.failed_logins = 0
        user.last_failed_at = None
        user.locked_until = None
        session.commit()
        return user
    user.failed_logins = int(user.failed_logins or 0) + 1
    user.last_failed_at = moment
    if user.failed_logins >= max_failures:
        user.failed_logins = 0
        user.locked_until = moment + timedelta(minutes=lockout_minutes)
    session.commit()
    raise AuthError("email or password is incorrect")


@dataclass(frozen=True)
class TokenPair:
    access: str
    refresh: str
    expires_in: int


def issue_tokens(
    user: User,
    secret: str,
    *,
    access_minutes: int = 15,
    refresh_days: int = 7,
    now: datetime | None = None,
) -> TokenPair:
    moment = now or datetime.now(UTC)
    access_exp = moment + timedelta(minutes=access_minutes)
    refresh_exp = moment + timedelta(days=refresh_days)
    base = {"sub": str(user.id), "role": user.role, "name": user.name}
    access = jwt.encode(
        {**base, "type": ACCESS, "iat": moment, "exp": access_exp},
        secret,
        algorithm=TOKEN_ALGORITHM,
    )
    refresh = jwt.encode(
        {**base, "type": REFRESH, "iat": moment, "exp": refresh_exp},
        secret,
        algorithm=TOKEN_ALGORITHM,
    )
    return TokenPair(access=access, refresh=refresh, expires_in=access_minutes * 60)


def decode_token(token: str, secret: str, kind: str) -> dict[str, object]:
    """Verify signature, expiry and kind. Anything wrong raises `TokenError`."""
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[TOKEN_ALGORITHM],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.PyJWTError as error:
        raise TokenError(str(error)) from error
    if claims.get("type") != kind:
        raise TokenError(f"expected a {kind} token")
    return dict(claims)


def user_from_claims(session: Session, claims: dict[str, object]) -> User | None:
    try:
        user_id = int(str(claims.get("sub")))
    except (TypeError, ValueError):
        return None
    user = session.get(User, user_id)
    if user is None or not user.active:
        return None
    return user
