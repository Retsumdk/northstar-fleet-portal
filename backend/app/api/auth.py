"""Sign in, refresh, and who am I.

The access token lives 15 minutes and the refresh token 7 days (DESIGN §0.15). Nothing here
decides roles — that is `security.PERMISSIONS`, enforced for every route by `deps.access_control`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..models import User
from ..schemas import LoginRequest, RefreshRequest, TokenPairOut, UserOut
from ..security import (
    REFRESH,
    AuthError,
    TokenError,
    authenticate,
    decode_token,
    issue_tokens,
    user_from_claims,
)
from .deps import get_session, require_user

router = APIRouter()


def _pair(request: Request, user: User) -> TokenPairOut:
    settings = request.app.state.settings
    tokens = issue_tokens(
        user,
        request.app.state.jwt_secret,
        access_minutes=settings.access_token_minutes,
        refresh_days=settings.refresh_token_days,
    )
    return TokenPairOut(
        access=tokens.access,
        refresh=tokens.refresh,
        role=user.role,
        expires_in=tokens.expires_in,
    )


@router.post("/auth/login", response_model=TokenPairOut)
def login(
    body: LoginRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> TokenPairOut:
    settings = request.app.state.settings
    try:
        user = authenticate(
            session,
            body.email,
            body.password,
            max_failures=settings.login_max_failures,
            lockout_minutes=settings.login_lockout_minutes,
        )
    except AuthError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error
    return _pair(request, user)


@router.post("/auth/refresh", response_model=TokenPairOut)
def refresh(
    body: RefreshRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> TokenPairOut:
    try:
        claims = decode_token(body.refresh, request.app.state.jwt_secret, REFRESH)
    except TokenError as error:
        raise HTTPException(
            status_code=401, detail="invalid or expired refresh token"
        ) from error
    user = user_from_claims(session, claims)
    if user is None:
        raise HTTPException(status_code=401, detail="the account for this token is not active")
    return _pair(request, user)


@router.get("/auth/me", response_model=UserOut)
def me(user: User = Depends(require_user)) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        phone=user.phone,
        sms_alerts=bool(user.sms_alerts),
        active=bool(user.active),
    )
