"""Application factory. Every setting and the engine are injectable so tests own them."""

from __future__ import annotations

from fastapi import FastAPI
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from .alerts.sms import SmsGateway, build_gateway
from .api import admin, alerts, health, webhooks
from .config import Settings
from .db import create_schema, install_append_only_triggers


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    sms_gateway: SmsGateway | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = engine or create_engine(settings.database_url, future=True)

    app = FastAPI(
        title="Northstar Fleet Dispatch & Cold-Chain Alert Portal",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)
    app.state.sms_gateway = sms_gateway or build_gateway(settings)

    create_schema(engine)
    install_append_only_triggers(engine)

    app.include_router(health.router)
    app.include_router(webhooks.router, prefix="/api/v1")
    app.include_router(admin.router, prefix="/api/v1")
    app.include_router(alerts.router, prefix="/api/v1")
    return app


app = create_app()
