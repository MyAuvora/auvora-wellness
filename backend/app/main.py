"""Auvora Wellness CRM FastAPI application."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Route

from .api import router
from .assistant import router as assistant_router
from .client_assistant import router as client_assistant_router
from .client_portal import router as client_portal_router
from .communications_api import router as communications_router
from .config import get_settings
from .database import engine
from .delivery import outbox_worker
from .documents import router as documents_router
from .leads import router as leads_router
from .messaging_setup import public_router as twilio_public_router
from .messaging_setup import router as messaging_setup_router
from .public_api import router as public_router
from .quickbooks import quickbooks_worker
from .quickbooks import router as quickbooks_router
from .reports import router as reports_router
from .signup import router as signup_router
from .staff_pay import router as staff_pay_router
from .studio_settings import router as studio_settings_router
from .team import router as team_router

settings = get_settings()
logger = logging.getLogger("uvicorn.error")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _route_path(request: Request) -> str:
    route = request.scope.get("route")
    return route.path if isinstance(route, Route) else "<unmatched>"


@asynccontextmanager
async def lifespan(_application: FastAPI) -> AsyncIterator[None]:
    settings.validate_runtime()
    worker = (
        asyncio.create_task(outbox_worker(settings))
        if settings.communications_dispatch_interval_seconds > 0
        else None
    )
    books = (
        asyncio.create_task(quickbooks_worker(settings))
        if settings.quickbooks_sync_interval_seconds > 0
        else None
    )
    yield
    for task in (worker, books):
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None if settings.is_production else "/redoc",
    lifespan=lifespan,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Auvora-Dev-Organization",
        "X-Auvora-Demo-Role",
        "X-Auvora-Dev-Role",
        "X-Auvora-Dev-User",
        "X-Auvora-Studio",
        "X-Request-ID",
    ],
)


@app.middleware("http")
async def secure_and_observe_requests(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    supplied_request_id = request.headers.get("X-Request-ID", "")
    request_id = (
        supplied_request_id if REQUEST_ID_PATTERN.fullmatch(supplied_request_id) else uuid4().hex
    )
    request.state.request_id = request_id
    started_at = perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.error(
            json.dumps(
                {
                    "event": "http_request",
                    "request_id": request_id,
                    "method": request.method,
                    "path": _route_path(request),
                    "status_code": 500,
                    "duration_ms": round((perf_counter() - started_at) * 1000, 2),
                },
                separators=(",", ":"),
            )
        )
        response = JSONResponse(
            {"detail": "Internal server error"},
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    else:
        logger.info(
            json.dumps(
                {
                    "event": "http_request",
                    "request_id": request_id,
                    "method": request.method,
                    "path": _route_path(request),
                    "status_code": response.status_code,
                    "duration_ms": round((perf_counter() - started_at) * 1000, 2),
                },
                separators=(",", ":"),
            )
        )
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=()"
    if settings.is_production:
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return response


app.include_router(public_router)
app.include_router(router)
app.include_router(communications_router)
app.include_router(reports_router)
app.include_router(client_portal_router)
app.include_router(documents_router)
app.include_router(client_assistant_router)
app.include_router(assistant_router)
app.include_router(team_router)
app.include_router(signup_router)
app.include_router(staff_pay_router)
app.include_router(quickbooks_router)
app.include_router(leads_router)
app.include_router(studio_settings_router)
app.include_router(messaging_setup_router)
app.include_router(twilio_public_router)


def _readiness() -> tuple[dict[str, str], int]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.warning("Database readiness check failed")
        return (
            {"status": "unhealthy", "service": "auvora-wellness-backend"},
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return (
        {"status": "ready", "service": "auvora-wellness-backend"},
        status.HTTP_200_OK,
    )


@app.get("/health/live")
def liveness() -> dict[str, str]:
    return {"status": "live", "service": "auvora-wellness-backend"}


@app.get("/health/ready")
def readiness() -> Response:
    payload, status_code = _readiness()
    return JSONResponse(payload, status_code=status_code)


@app.get("/health")
def health() -> Response:
    payload, status_code = _readiness()
    if status_code == status.HTTP_200_OK:
        payload["status"] = "healthy"
    return JSONResponse(payload, status_code=status_code)
