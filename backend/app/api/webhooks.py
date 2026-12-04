"""POST /api/v1/webhooks/samsara — the only inbound route in milestone 1."""

from __future__ import annotations

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..alerts.service import config_for, evaluate_reading
from ..engine import Reading
from ..ingest.samsara import IngestResult, WebhookError, ingest
from ..models import Vehicle
from ..schemas import WebhookAck

router = APIRouter()


@router.post("/webhooks/samsara", status_code=202, response_model=WebhookAck)
async def samsara_webhook(
    request: Request,
    x_samsara_signature: str | None = Header(default=None),
    x_samsara_timestamp: str | None = Header(default=None),
) -> WebhookAck | JSONResponse:
    """Read the raw bytes (the HMAC covers them), then do the blocking work off the loop."""
    raw = await request.body()
    settings = request.app.state.settings
    factory = request.app.state.session_factory

    def work() -> IngestResult:
        session = factory()
        try:
            result = ingest(session, raw, x_samsara_signature, x_samsara_timestamp, settings)
            if (
                result.status == "accepted"
                and result.vehicle_pk is not None
                and result.device_ts is not None
                and result.temp_c is not None
            ):
                vehicle = session.get(Vehicle, result.vehicle_pk)
                if vehicle is not None:
                    evaluate_reading(
                        session,
                        vehicle,
                        Reading(at=result.device_ts, temp_c=result.temp_c),
                        config_for(settings),
                        request.app.state.sms_gateway,
                        list(settings.alert_sms_to),
                        position=result.position,
                    )
            return result
        finally:
            session.close()

    try:
        result = await run_in_threadpool(work)
    except WebhookError as error:
        return JSONResponse(
            status_code=error.status_code,
            content={"error": error.code, "detail": error.detail},
        )
    return WebhookAck(eventId=result.event_id, status=result.status)
