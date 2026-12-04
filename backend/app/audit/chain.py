"""One hash chain per append-only table: row_hash = SHA-256(previous hash + canonical fields).

A chain does not prevent an edit by someone with database access; it makes one detectable,
which is the property FSMA record-keeping actually needs.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session


def canonical(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def digest(prev_hash: str, payload: Mapping[str, Any]) -> str:
    return hashlib.sha256((prev_hash + canonical(payload)).encode("utf-8")).hexdigest()


def link(session: Session, model: Any, payload: Mapping[str, Any]) -> tuple[str, str]:
    """Return (prev_hash, row_hash) for the next row of `model`'s chain."""
    session.flush()
    prev = (
        session.execute(
            select(model.row_hash).order_by(model.id.desc()).limit(1)
        ).scalar_one_or_none()
        or ""
    )
    return prev, digest(prev, payload)


def head_hash(session: Session, model: Any) -> str:
    """The hash of the newest row in this table's chain ("" for the first row)."""
    session.flush()
    return (
        session.execute(
            select(model.row_hash).order_by(model.id.desc()).limit(1)
        ).scalar_one_or_none()
        or ""
    )


def chain_hash(payload: Mapping[str, Any], prev_hash: str) -> str:
    """The row hash for a payload that follows `prev_hash`."""
    return digest(prev_hash, payload)
