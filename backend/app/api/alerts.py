"""Alert feed and the two decisions a dispatcher can make about an alert.

Acknowledge and resolve append events; they never edit one. The guards that matter live in
`alerts/service.py` (a note is required, a resolved alert cannot be resolved twice, and a van
that is still warm cannot be resolved without an explicit, recorded exception).
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..alerts.service import (
    AlertError,
    AlertView,
    acknowledge,
    get_alert,
    list_alerts,
    resolve,
)
from ..engine import ThresholdConfig
from ..models import User
from ..schemas import AlertList, AlertOut, NoteRequest, ResolveRequest
from .deps import get_session, require_user

router = APIRouter()


def _out(view: AlertView) -> AlertOut:
    return AlertOut(
        alert_key=view.alert_key,
        vehicle_id=view.vehicle_id,
        status=view.status,
        state=view.state,
        opened_at=view.opened_at,
        acknowledged_at=view.acknowledged_at,
        resolved_at=view.resolved_at,
        temp_f=view.temp_f,
        minutes=view.minutes,
        ack_note=view.ack_note,
        resolve_note=view.resolve_note,
    )


def _error(error: AlertError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code, content={"error": error.code, "detail": error.detail}
    )


def _thresholds(request: Request) -> ThresholdConfig:
    settings = request.app.state.settings
    return ThresholdConfig(
        alert_f=settings.alert_threshold_f,
        watch_f=settings.watch_f,
        alert_after_minutes=settings.excursion_alert_minutes,
        stale_gap_seconds=settings.stale_gap_seconds,
        no_signal_after_minutes=settings.stale_alert_minutes,
    )


@router.get("/alerts", response_model=AlertList)
def alerts(
    status: str = Query(default="active", pattern="^(active|all)$"),
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> AlertList:
    views = list_alerts(session, status=status)
    active = len([view for view in views if view.status != "resolved"])
    return AlertList(alerts=[_out(view) for view in views], active=active)


@router.get("/alerts/{alert_key}", response_model=AlertOut)
def alert(
    alert_key: str,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> AlertOut | JSONResponse:
    try:
        return _out(get_alert(session, alert_key))
    except AlertError as error:
        return _error(error)


@router.post("/alerts/{alert_key}/acknowledge", response_model=AlertOut)
def acknowledge_alert(
    alert_key: str,
    body: NoteRequest,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> AlertOut | JSONResponse:
    try:
        return _out(
            acknowledge(session, alert_key, body.note, user.email, datetime.now(UTC))
        )
    except AlertError as error:
        return _error(error)


@router.post("/alerts/{alert_key}/resolve", response_model=AlertOut)
def resolve_alert(
    alert_key: str,
    body: ResolveRequest,
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> AlertOut | JSONResponse:
    try:
        return _out(
            resolve(
                session,
                alert_key,
                body.note,
                user.email,
                datetime.now(UTC),
                _thresholds(request),
                force=body.force,
            )
        )
    except AlertError as error:
        return _error(error)
