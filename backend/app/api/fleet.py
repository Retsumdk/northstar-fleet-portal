"""The fleet board and one vehicle's readings.

`/fleet` answers from `vehicle_states` — the cursor the rule already keeps — not from the
telemetry table, so 35 vans answer in one query whatever the archive weighs (100 k readings is
about a day at 30-second intervals). A van that has gone quiet is shown as `STALE` even before a
sweep has run, because a silent van must never look healthy (DESIGN §0.4).
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..engine import thresholds as engine
from ..models import TelemetryReading, User, Vehicle, VehicleStateRow
from ..schemas import FleetOut, FleetRow, ReadingOut, TelemetryOut
from ..security import DRIVER
from .deps import get_session, require_user

router = APIRouter()

NO_DATA = "NO_DATA"

# Every state the fleet board can print, including the two that are not engine verdicts:
# NO_DATA (never heard from) and STALE (silent longer than the gap the rule tolerates).
FLEET_STATES = (engine.OK, engine.WATCH, engine.EXCURSION, engine.ALERT, engine.STALE, NO_DATA)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _driver_names(session: Session, vehicles: list[Vehicle]) -> dict[int, str]:
    ids = {vehicle.assigned_driver_id for vehicle in vehicles if vehicle.assigned_driver_id}
    if not ids:
        return {}
    rows = session.execute(select(User.id, User.name).where(User.id.in_(ids))).all()
    return {int(user_id): str(name) for user_id, name in rows}


def _row(
    vehicle: Vehicle,
    state: VehicleStateRow | None,
    drivers: dict[int, str],
    now: datetime,
    stale_s: int,
) -> FleetRow:
    last_ts = _aware(state.last_at) if state is not None and state.last_at is not None else None
    age_s = round((now - last_ts).total_seconds(), 1) if last_ts is not None else None
    if last_ts is None:
        display = NO_DATA
    elif age_s is not None and age_s > stale_s:
        display = engine.STALE
    else:
        display = str(state.state) if state is not None and state.state else engine.OK
    driver = drivers.get(vehicle.assigned_driver_id or 0) or vehicle.assigned_driver_name
    excursion_minutes = 0.0
    if state is not None and state.excursion_seconds:
        excursion_minutes = round(float(state.excursion_seconds) / 60.0, 1)
    return FleetRow(
        vehicle_id=vehicle.vehicle_id,
        driver=driver,
        corridor=vehicle.corridor or None,
        temp_f=(
            round(float(state.last_temp_f), 1)
            if state is not None and state.last_temp_f is not None
            else None
        ),
        state=display,
        excursion_minutes=excursion_minutes,
        last_ts=last_ts,
        age_s=age_s,
        lat=state.last_lat if state is not None else None,
        lng=state.last_lng if state is not None else None,
    )


@router.get("/fleet", response_model=FleetOut)
def fleet(
    request: Request,
    corridor: str | None = Query(default=None, max_length=64),
    state: str | None = Query(
        default=None, pattern="^(OK|WATCH|EXCURSION|ALERT|STALE|NO_DATA)$"
    ),
    include_inactive: bool = Query(default=False),
    session: Session = Depends(get_session),
    _: User = Depends(require_user),
) -> FleetOut:
    settings = request.app.state.settings
    now = datetime.now(UTC)
    statement = (
        select(Vehicle, VehicleStateRow)
        .outerjoin(VehicleStateRow, VehicleStateRow.vehicle_pk == Vehicle.id)
        .order_by(Vehicle.vehicle_id)
    )
    if not include_inactive:
        statement = statement.where(Vehicle.active.is_(True))
    if corridor:
        statement = statement.where(func.lower(Vehicle.corridor) == corridor.strip().lower())
    rows = session.execute(statement).all()
    vehicles = [vehicle for vehicle, _state_row in rows]
    drivers = _driver_names(session, vehicles)
    fleet_rows = [
        _row(vehicle, state_row, drivers, now, settings.stale_gap_seconds)
        for vehicle, state_row in rows
    ]
    if state:
        fleet_rows = [row for row in fleet_rows if row.state == state]
    return FleetOut(
        generated_at=now,
        count=len(fleet_rows),
        stale_after_s=settings.stale_gap_seconds,
        fleet=fleet_rows,
    )


@router.get("/vehicles/{vehicle_id}/telemetry", response_model=TelemetryOut)
def telemetry(
    vehicle_id: str,
    request: Request,
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=200, ge=1, le=1000),
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> TelemetryOut:
    """Newest first. A driver may read the vehicle they are assigned to and no other."""
    vehicle = session.execute(
        select(Vehicle).where(Vehicle.vehicle_id == vehicle_id)
    ).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail=f"no vehicle {vehicle_id!r}")
    if user.role == DRIVER and vehicle.assigned_driver_id != user.id:
        raise HTTPException(status_code=403, detail="drivers may read only their own vehicle")
    for label, value in (("from", date_from), ("to", date_to)):
        if value is not None and value.tzinfo is None:
            raise HTTPException(
                status_code=422, detail=f"{label} must carry a timezone (send Z or an offset)"
            )
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(status_code=422, detail="from must not be later than to")
    limit = min(limit, request.app.state.settings.max_fleet_telemetry_rows)
    statement = (
        select(TelemetryReading)
        .where(TelemetryReading.vehicle_pk == vehicle.id)
        .order_by(TelemetryReading.device_ts.desc(), TelemetryReading.id.desc())
        .limit(limit)
    )
    if date_from is not None:
        statement = statement.where(TelemetryReading.device_ts >= date_from)
    if date_to is not None:
        statement = statement.where(TelemetryReading.device_ts <= date_to)
    readings = session.execute(statement).scalars().all()
    return TelemetryOut(
        vehicle_id=vehicle.vehicle_id,
        count=len(readings),
        readings=[
            ReadingOut(
                event_id=reading.event_id,
                at=_aware(reading.device_ts),
                received_at=_aware(reading.received_at),
                temp_c=reading.temp_c,
                temp_f=reading.temp_f,
                setpoint_c=reading.setpoint_c,
                lat=reading.lat,
                lng=reading.lng,
                speed_mph=reading.speed_mph,
            )
            for reading in readings
        ],
    )
