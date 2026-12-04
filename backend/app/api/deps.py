"""Shared FastAPI dependencies: a database session, the caller, and the permission gate."""

from __future__ import annotations

import re
from collections.abc import Iterator

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from ..models import User
from ..security import ACCESS, PERMISSIONS, PUBLIC, TokenError, decode_token, user_from_claims


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="a bearer token is required")
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="a bearer token is required")
    return token


def _caller(
    request: Request, session: Session, authorization: str | None
) -> User:
    token = _bearer(authorization)
    secret = getattr(request.app.state, "jwt_secret", None)
    if not secret:  # pragma: no cover - create_app always sets one
        raise HTTPException(status_code=503, detail="the server has no token secret")
    try:
        claims = decode_token(token, str(secret), ACCESS)
    except TokenError as error:
        raise HTTPException(status_code=401, detail=f"invalid or expired token: {error}") from error
    user = user_from_claims(session, claims)
    if user is None:
        raise HTTPException(status_code=401, detail="the account for this token is not active")
    return user


def _compile(template: str) -> re.Pattern[str]:
    parts = re.split(r"\{[^/{}]+\}", template)
    return re.compile("^" + "[^/]+".join(re.escape(part) for part in parts) + "$")


# The matrix, compiled once: (method, template, pattern, roles). Matching the request's real
# path against the templates keeps the check independent of how this FastAPI version nests
# an included router - `scope["route"].path` is relative to that router and its prefix is not
# in the scope, so a lookup by route object would quietly miss every prefixed address.
_ROUTES: tuple[tuple[str, str, re.Pattern[str], tuple[str, ...]], ...] = tuple(
    (method, template, _compile(template), roles)
    for (method, template), roles in PERMISSIONS.items()
)


def route_spec(method: str, path: str) -> tuple[str, tuple[str, ...]] | None:
    """The matrix entry for this method and path, or None when the route is unlisted."""
    for route_method, template, pattern, roles in _ROUTES:
        if route_method == method and pattern.match(path):
            return template, roles
    return None


def access_control(
    request: Request,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> User | None:
    """The permission matrix, enforced before the handler or its body validation runs.

    A route that is not listed is refused with 500 rather than left open, so shipping an
    endpoint means adding it to `security.PERMISSIONS` in the same commit.
    """
    method = request.method
    path = request.url.path
    spec = route_spec(method, path)
    if spec is None:
        raise HTTPException(
            status_code=500,
            detail=f"{method} {path} is not in the permission matrix",
        )
    _template, allowed = spec
    if allowed == PUBLIC:
        return None
    user = _caller(request, session, authorization)
    if user.role not in allowed:
        raise HTTPException(
            status_code=403, detail=f"your role ({user.role}) cannot use this route"
        )
    return user


def require_user(user: User | None = Depends(access_control)) -> User:
    """For protected handlers: the already-authenticated caller."""
    if user is None:  # pragma: no cover - a public route asking for a user is a bug
        raise HTTPException(status_code=401, detail="a bearer token is required")
    return user
