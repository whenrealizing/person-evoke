from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from evoke.config import STATIC_DIR
from evoke.db import db
from evoke.routers import agent, band, context, goals, health, ingestion, reviews, schedule, study, system
from evoke.services.agent_service import on_band_event
from evoke.services.band_manager import band_manager
from evoke.services.exceptions import DomainNotFoundError, DomainValidationError
from evoke.services.scheduler import create_scheduler


def create_app(db_path: Optional[Path] = None, enable_scheduler: bool = True) -> FastAPI:
    if db_path is not None:
        db.set_path(db_path)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        db.init_db()
        band_manager.set_event_callback(on_band_event)
        scheduler = create_scheduler() if enable_scheduler else None
        if scheduler is not None:
            scheduler.start()
        try:
            yield
        finally:
            if scheduler is not None:
                with contextlib.suppress(Exception):
                    scheduler.shutdown(wait=False)
            await band_manager.close()

    application = FastAPI(title="Person Evoke", lifespan=lifespan)

    @application.exception_handler(DomainValidationError)
    async def _validation_handler(_req: Request, exc: DomainValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @application.exception_handler(DomainNotFoundError)
    async def _not_found_handler(_req: Request, exc: DomainNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    if STATIC_DIR.exists():
        application.add_api_route("/static/index.html", system.index, include_in_schema=False)
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    for r in (
        system.router,
        ingestion.router,
        band.router,
        health.router,
        schedule.router,
        study.router,
        context.router,
        agent.router,
        goals.router,
        reviews.router,
    ):
        application.include_router(r)

    return application


app = create_app()
