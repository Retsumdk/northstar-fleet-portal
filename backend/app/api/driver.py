"""The driver's day: start a shift with a photo and a temperature, arrive, sign, end.

REQ-03 is a mobile flow in five beats, and every beat is a fact this router writes:
a shift opens once per driver, a shipment is cut for the vehicle's route run, a stop's
arrival is stamped once, and proof of delivery is an append-only, hash-chained row whose
signature hash names bytes the blob store still holds (DESIGN §0.12, §3).

Guards that matter and are asserted in `tests/test_driver.py`: one open shift per driver,
only the driver assigned to the vehicle may start it, only the driver who owns the shipment
may stamp its stops, a photo above 5 MB or a signature above 200 KB is refused before it is
stored, and a file whose bytes do not match its declared image type is refused rather than
stored under a lie.
"""

from __future__ import annotations

import base64
import binascii
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit.chain import chain_hash, link, write_audit
from ..models import PodRecord, Shift, Shipment, Stop, User, Vehicle
from ..schemas import (
    PodOut,
    PodRequest,
    ShiftOut,
    ShiftStartRequest,
    ShipmentOut,
    StopOut,
)
from ..storage.blobs import BlobError, BlobStore
from .deps import get_session, require_user

router = APIRouter()

# What may be uploaded, and the bytes each type must begin with. HEIC arrives from an iPhone
# and is stored as uploaded (DESIGN §0.12), so its brand is checked inside the ISO-BMFF box.
PHOTO_TYPES: dict[str, tuple[bytes, ...]] = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
}
HEIC_BRANDS = (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1")
SIGNATURE_TYPES: dict[str, tuple[bytes, ...]] = {"image/png": (b"\x89PNG\r\n\x1a\n",)}

STOP_OPEN = "open"
STOP_CLOSED = "closed"


def _decode(value: str, label: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise HTTPException(status_code=422, detail=f"{label} is not valid base64") from error


def _looks_like(data: bytes, mime: str) -> bool:
    if mime == "image/heic" or mime == "image/heif":
        return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in HEIC_BRANDS
    prefixes = PHOTO_TYPES.get(mime) or SIGNATURE_TYPES.get(mime)
    return prefixes is not None and any(data.startswith(prefix) for prefix in prefixes)


def _accept_image(
    data: bytes, mime: str, allowed: dict[str, tuple[bytes, ...]], limit: int, label: str
) -> str:
    """Refuse the wrong size, the wrong declared type, and bytes that contradict the label."""
    mime = mime.strip().lower()
    if len(data) > limit:
        raise HTTPException(
            status_code=413,
            detail=f"{label} is {len(data)} bytes; the limit is {limit}",
        )
    if not data:
        raise HTTPException(status_code=422, detail=f"{label} is empty")
    heic = mime in {"image/heic", "image/heif"}
    if mime not in allowed and not (heic and allowed is PHOTO_TYPES):
        raise HTTPException(
            status_code=415,
            detail=f"{label} must be one of {sorted(allowed)}; got {mime!r}",
        )
    if not _looks_like(data, mime):
        raise HTTPException(
            status_code=422, detail=f"{label} is not the image type it claims ({mime})"
        )
    return mime


def _store(request: Request, data: bytes, mime: str) -> str:
    store: BlobStore = request.app.state.blob_store
    try:
        return store.put(data, mime).sha256
    except BlobError as error:  # pragma: no cover - a failing store is an infrastructure fault
        raise HTTPException(
            status_code=503, detail=f"the blob store refused the upload: {error}"
        ) from error


def _open_shift(session: Session, driver_id: int) -> Shift | None:
    return session.execute(
        select(Shift)
        .where(Shift.driver_id == driver_id, Shift.ended_at.is_(None))
        .order_by(Shift.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _shipment_code(session: Session, vehicle: Vehicle, day: datetime) -> str:
    prefix = f"SHP-{day.strftime('%Y%m%d')}-{vehicle.vehicle_id}-"
    used = session.execute(
        select(func.count(Shipment.id)).where(Shipment.code.like(f"{prefix}%"))
    ).scalar_one()
    return f"{prefix}{int(used) + 1}"


def _pods(session: Session, shipment_id: int) -> dict[int, PodRecord]:
    rows = session.execute(
        select(PodRecord).where(PodRecord.shipment_id == shipment_id)
    ).scalars()
    return {pod.stop_id: pod for pod in rows}


def _shift_out(
    session: Session, shift: Shift, vehicle: Vehicle, driver_name: str
) -> ShiftOut:
    shipment = session.execute(
        select(Shipment).where(Shipment.shift_id == shift.id).order_by(Shipment.id.desc()).limit(1)
    ).scalar_one_or_none()
    stops: list[Stop] = []
    pods: dict[int, PodRecord] = {}
    if shipment is not None:
        stops = list(
            session.execute(
                select(Stop).where(Stop.shipment_id == shipment.id).order_by(Stop.seq, Stop.id)
            ).scalars()
        )
        pods = _pods(session, shipment.id)
    return ShiftOut(
        id=shift.id,
        vehicle_id=vehicle.vehicle_id,
        driver=driver_name,
        started_at=_aware(shift.started_at),
        ended_at=_aware(shift.ended_at) if shift.ended_at is not None else None,
        pretrip_temp_f=round(float(shift.pretrip_temp_f), 1),
        pretrip_photo_sha256=shift.pretrip_photo_hash,
        shipment=(
            ShipmentOut(
                code=shipment.code, route_name=shipment.route_name, status=shipment.status
            )
            if shipment is not None
            else None
        ),
        stops=[
            StopOut(
                id=stop.id,
                seq=stop.seq,
                name=stop.name,
                lat=stop.lat,
                lng=stop.lng,
                arrived_at=_aware(stop.arrived_at) if stop.arrived_at is not None else None,
                pod_at=_aware(pods[stop.id].at) if stop.id in pods else None,
                recipient_name=pods[stop.id].recipient_name if stop.id in pods else None,
            )
            for stop in stops
        ],
    )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _own_stop(session: Session, user: User, stop_id: int) -> tuple[Stop, Shipment]:
    """The stop, if it belongs to a shipment on this driver's open shift."""
    stop = session.get(Stop, stop_id)
    if stop is None:
        raise HTTPException(status_code=404, detail=f"no stop {stop_id}")
    shipment = session.get(Shipment, stop.shipment_id)
    if shipment is None:  # pragma: no cover - a stop always has a shipment by FK
        raise HTTPException(status_code=404, detail=f"no stop {stop_id}")
    shift = session.get(Shift, shipment.shift_id)
    if shift is None or shift.driver_id != user.id:
        raise HTTPException(status_code=403, detail="this stop is not on your shift")
    if shift.ended_at is not None:
        raise HTTPException(status_code=409, detail="your shift has ended")
    return stop, shipment


@router.post("/driver/shifts/start", response_model=ShiftOut)
def start_shift(
    request: Request,
    body: ShiftStartRequest,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> ShiftOut:
    """Open the shift once: one driver, one vehicle, one pre-trip photo and temperature."""
    settings = request.app.state.settings
    vehicle = session.execute(
        select(Vehicle).where(Vehicle.vehicle_id == body.vehicle_id.strip())
    ).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail=f"no vehicle {body.vehicle_id!r}")
    if not vehicle.active:
        raise HTTPException(status_code=409, detail=f"{vehicle.vehicle_id} is not in service")
    if vehicle.assigned_driver_id is not None and vehicle.assigned_driver_id != user.id:
        raise HTTPException(status_code=403, detail="this vehicle is assigned to another driver")
    if _open_shift(session, user.id) is not None:
        raise HTTPException(
            status_code=409,
            detail="you already have an open shift; end it before starting another",
        )
    if not (
        settings.pretrip_temp_min_f <= body.pretrip_temp_f <= settings.pretrip_temp_max_f
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "pretrip_temp_f must be between "
                f"{settings.pretrip_temp_min_f} and {settings.pretrip_temp_max_f}"
            ),
        )
    photo = _decode(body.photo_base64, "photo")
    mime = _accept_image(
        photo, body.photo_mime, PHOTO_TYPES, settings.max_photo_bytes, "photo"
    )
    photo_hash = _store(request, photo, mime)

    started = datetime.now(UTC)
    shift = Shift(
        driver_id=user.id,
        vehicle_pk=vehicle.id,
        started_at=started,
        pretrip_temp_f=float(body.pretrip_temp_f),
        pretrip_photo_hash=photo_hash,
        pretrip_photo_mime=mime,
    )
    session.add(shift)
    session.flush()
    shipment = Shipment(
        code=_shipment_code(session, vehicle, started),
        shift_id=shift.id,
        route_name=(body.route_name or vehicle.corridor or vehicle.vehicle_id).strip(),
        status=STOP_OPEN,
    )
    session.add(shipment)
    session.flush()
    for index, stop in enumerate(body.stops, start=1):
        session.add(
            Stop(
                shipment_id=shipment.id,
                seq=index,
                name=stop.name.strip(),
                lat=stop.lat,
                lng=stop.lng,
            )
        )
    write_audit(
        session,
        actor=user.email,
        action="shift.start",
        target=vehicle.vehicle_id,
        detail={
            "shift_id": shift.id,
            "shipment": shipment.code,
            "pretrip_temp_f": round(float(body.pretrip_temp_f), 1),
            "photo_sha256": photo_hash,
            "photo_bytes": len(photo),
        },
    )
    session.commit()
    return _shift_out(session, shift, vehicle, user.name)


@router.post("/driver/shifts/end", response_model=ShiftOut)
def end_shift(
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> ShiftOut:
    shift = _open_shift(session, user.id)
    if shift is None:
        raise HTTPException(status_code=409, detail="you have no open shift to end")
    vehicle = session.get(Vehicle, shift.vehicle_pk)
    if vehicle is None:  # pragma: no cover - a shift always has a vehicle by FK
        raise HTTPException(status_code=409, detail="the vehicle on this shift is missing")
    ended = datetime.now(UTC)
    shift.ended_at = ended
    shipments = list(
        session.execute(select(Shipment).where(Shipment.shift_id == shift.id)).scalars()
    )
    for shipment in shipments:
        if shipment.status == STOP_OPEN:
            shipment.status = STOP_CLOSED
            shipment.closed_at = ended
    write_audit(
        session,
        actor=user.email,
        action="shift.end",
        target=vehicle.vehicle_id,
        detail={
            "shift_id": shift.id,
            "shipments": [shipment.code for shipment in shipments],
            "ended_at": ended.isoformat(),
        },
    )
    session.commit()
    return _shift_out(session, shift, vehicle, user.name)


@router.get("/driver/shifts/current", response_model=ShiftOut)
def current_shift(
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> ShiftOut:
    shift = _open_shift(session, user.id)
    if shift is None:
        raise HTTPException(status_code=404, detail="no open shift")
    vehicle = session.get(Vehicle, shift.vehicle_pk)
    if vehicle is None:  # pragma: no cover - a shift always has a vehicle by FK
        raise HTTPException(status_code=404, detail="the vehicle on this shift is missing")
    return _shift_out(session, shift, vehicle, user.name)


@router.post("/driver/stops/{stop_id}/arrive", response_model=StopOut)
def arrive(
    stop_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> StopOut:
    """Stamp the first arrival. A second call keeps the first time: evidence is not overwritten."""
    stop, _shipment = _own_stop(session, user, stop_id)
    if stop.arrived_at is None:
        stop.arrived_at = datetime.now(UTC)
        write_audit(
            session,
            actor=user.email,
            action="stop.arrive",
            target=str(stop.id),
            detail={"stop": stop.name, "shipment_id": stop.shipment_id},
        )
        session.commit()
    return StopOut(
        id=stop.id,
        seq=stop.seq,
        name=stop.name,
        lat=stop.lat,
        lng=stop.lng,
        arrived_at=_aware(stop.arrived_at) if stop.arrived_at is not None else None,
    )


@router.post("/driver/stops/{stop_id}/pod", response_model=PodOut)
def proof_of_delivery(
    request: Request,
    stop_id: int,
    body: PodRequest,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> PodOut:
    """Store the signature (and optional photo) as bytes, then chain the row that names them."""
    settings = request.app.state.settings
    stop, shipment = _own_stop(session, user, stop_id)
    existing = session.execute(
        select(PodRecord).where(PodRecord.stop_id == stop.id)
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="this stop already has a proof of delivery")

    signature = _decode(body.signature_base64, "signature")
    signature_mime = _accept_image(
        signature, body.signature_mime, SIGNATURE_TYPES, settings.max_signature_bytes, "signature"
    )
    photo_hash: str | None = None
    if body.photo_base64:
        photo = _decode(body.photo_base64, "photo")
        photo_mime = _accept_image(
            photo,
            body.photo_mime or "image/jpeg",
            PHOTO_TYPES,
            settings.max_photo_bytes,
            "photo",
        )
        photo_hash = _store(request, photo, photo_mime)
    signature_hash = _store(request, signature, signature_mime)

    at = datetime.now(UTC)
    if stop.arrived_at is None:
        stop.arrived_at = at
    payload: dict[str, Any] = {
        "at": at.isoformat(),
        "shipment_id": shipment.id,
        "stop_id": stop.id,
        "driver_id": user.id,
        "recipient_name": body.recipient_name.strip(),
        "signature_hash": signature_hash,
        "photo_hash": photo_hash,
        "lat": body.lat,
        "lng": body.lng,
    }
    prev, row_hash = link(session, PodRecord, payload)
    pod = PodRecord(
        shipment_id=shipment.id,
        stop_id=stop.id,
        driver_id=user.id,
        recipient_name=payload["recipient_name"],
        signature_hash=signature_hash,
        photo_hash=photo_hash,
        lat=body.lat,
        lng=body.lng,
        at=at,
        prev_hash=prev,
        row_hash=row_hash,
    )
    session.add(pod)
    write_audit(
        session,
        actor=user.email,
        action="pod.recorded",
        target=str(stop.id),
        detail={
            "shipment": shipment.code,
            "signature_sha256": signature_hash,
            "signature_bytes": len(signature),
            "photo_sha256": photo_hash,
            "row_hash": row_hash,
        },
    )
    session.commit()
    return PodOut(
        stop_id=stop.id,
        shipment_code=shipment.code,
        recipient_name=pod.recipient_name,
        signature_sha256=signature_hash,
        photo_sha256=photo_hash,
        at=at,
        lat=body.lat,
        lng=body.lng,
        driver=user.name,
    )


# The canonical form of a POD row, for the chain check and (in M5) for exports.
# `at` is an ISO string rather than a datetime on purpose: SQLite drops tzinfo on the way
# back, so hashing the live object would prove a different string than the row stores.
def pod_payload(pod: PodRecord) -> dict[str, Any]:
    return {
        "at": _aware(pod.at).isoformat(),
        "shipment_id": pod.shipment_id,
        "stop_id": pod.stop_id,
        "driver_id": pod.driver_id,
        "recipient_name": pod.recipient_name,
        "signature_hash": pod.signature_hash,
        "photo_hash": pod.photo_hash,
        "lat": pod.lat,
        "lng": pod.lng,
    }


def verify_pod_chain(session: Session) -> tuple[bool, int | None]:
    """Recompute the POD chain; `(True, None)` or the first row that does not link."""
    previous = ""
    for pod in session.execute(select(PodRecord).order_by(PodRecord.id)).scalars():
        expected = chain_hash(pod_payload(pod), previous)
        if pod.prev_hash != previous or pod.row_hash != expected:
            return False, pod.id
        previous = pod.row_hash
    return True, None
