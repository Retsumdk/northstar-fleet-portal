"""Liveness and readiness. Readiness touches the database."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..schemas import Health
from .deps import get_session

router = APIRouter()


@router.get("/healthz", response_model=Health)
def healthz() -> Health:
    return Health(status="ok")


@router.get("/readyz", response_model=Health)
def readyz(response: Response, session: Session = Depends(get_session)) -> Health:
    try:
        session.execute(text("SELECT 1"))
    except Exception:  # pragma: no cover - exercised by the readiness test with a closed engine
        response.status_code = 503
        return Health(status="database unavailable")
    return Health(status="ready")
