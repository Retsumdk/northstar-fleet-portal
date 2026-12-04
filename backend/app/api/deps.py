"""Shared FastAPI dependencies."""

from __future__ import annotations

import hmac
from collections.abc import Iterator

from fastapi import Header, HTTPException, Request
from sqlalchemy.orm import Session


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


def require_admin_token(
    request: Request,
    x_admin_token: str | None = Header(default=None),
) -> str:
    """The M1 bootstrap guard for write endpoints.

    Role-based access control (dispatcher / fleet manager / driver) is milestone 3; until it
    lands, every administrative route needs the owner's bootstrap token. With no token
    configured, the routes refuse rather than run open.
    """
    expected = request.app.state.settings.admin_bootstrap_token
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="ADMIN_BOOTSTRAP_TOKEN is not configured; administrative routes are closed",
        )
    if not x_admin_token or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(status_code=401, detail="invalid admin token")
    return "admin"
