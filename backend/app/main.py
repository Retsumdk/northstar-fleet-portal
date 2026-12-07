"""Application factory. Every setting and the engine are injectable so tests own them."""

from __future__ import annotations

import secrets
from pathlib import Path

from fastapi import Depends, FastAPI
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from .alerts.sms import SmsGateway, build_gateway
from .api import admin, alerts, auth, driver, fleet, health, records, webhooks
from .api.deps import access_control
from .config import Settings
from .db import create_schema, install_append_only_triggers
from .storage.blobs import build_blob_store
from .web import pages


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    sms_gateway: SmsGateway | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = engine or create_engine(settings.database_url, future=True)

    app = FastAPI(
        title="Northstar Fleet Dispatch & Cold-Chain Alert Portal",
        version="0.3.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        dependencies=[Depends(access_control)],
    )
    app.state.settings = settings
    # One secret per process unless the deployment supplies one: a missing JWT_SECRET
    # shortens sessions on restart, it never leaves the API open.
    app.state.jwt_secret = settings.jwt_secret or secrets.token_urlsafe(48)
    app.state.engine = engine
    app.state.session_factory = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)
    app.state.sms_gateway = sms_gateway or build_gateway(settings)
    app.state.blob_store = build_blob_store(settings)
    app.state.archive_dir = Path(settings.archive_dir)

    create_schema(engine)
    install_append_only_triggers(engine)

    app.include_router(health.router)
    app.include_router(webhooks.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(fleet.router, prefix="/api/v1")
    app.include_router(admin.router, prefix="/api/v1")
    app.include_router(alerts.router, prefix="/api/v1")
    app.include_router(driver.router, prefix="/api/v1")
    app.include_router(records.router, prefix="/api/v1")
    app.include_router(pages.router)
    return app


app = create_app()
