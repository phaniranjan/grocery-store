import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware

from app.api.error_handlers import register_exception_handlers
from app.api.health import metrics_router
from app.api.health import router as health_router
from app.api.v1.admin_reporting import (
    reports_admin_router as admin_reporting_v1_router,
)
from app.api.v1.auth import router as auth_v1_router
from app.api.v1.cart import router as cart_v1_router
from app.api.v1.catalogue import admin_router as catalogue_admin_v1_router
from app.api.v1.catalogue import public_router as catalogue_v1_router
from app.api.v1.checkout import router as checkout_v1_router
from app.api.v1.collections import admin_router as collections_admin_v1_router
from app.api.v1.customers import router as customers_v1_router
from app.api.v1.deliveries import admin_router as deliveries_admin_v1_router
from app.api.v1.inventory import admin_router as inventory_admin_v1_router
from app.api.v1.loyalty import admin_router as loyalty_admin_v1_router
from app.api.v1.loyalty import router as loyalty_v1_router
from app.api.v1.notifications import admin_router as notifications_admin_v1_router
from app.api.v1.notifications import router as notifications_v1_router
from app.api.v1.ops import admin_router as ops_admin_v1_router
from app.api.v1.orders import admin_router as orders_admin_v1_router
from app.api.v1.orders import router as orders_v1_router
from app.api.v1.payments import admin_router as payments_admin_v1_router
from app.api.v1.payments import reports_admin_router as reports_admin_v1_router
from app.api.v1.pricing_vat import admin_router as pricing_vat_admin_v1_router
from app.api.v1.promotions import admin_router as promotions_admin_v1_router
from app.api.v1.promotions import router as promotions_v1_router
from app.api.v1.purchasing import (
    purchase_orders_admin_router as purchase_orders_admin_v1_router,
)
from app.api.v1.purchasing import (
    suppliers_admin_router as suppliers_admin_v1_router,
)
from app.api.v1.returns_refunds import admin_router as returns_refunds_admin_v1_router
from app.api.v1.returns_refunds import customer_router as returns_refunds_v1_router
from app.api.v1.slots import admin_router as slots_admin_v1_router
from app.api.v1.slots import router as slots_v1_router
from app.api.v1.webhooks import router as webhooks_v1_router
from app.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.core.logging import configure_logging, correlation_id_ctx, request_id_ctx
from app.core.metrics import MetricsRegistry
from app.modules.catalogue.storage_factory import (
    build_media_storage_provider,
    validate_storage_capabilities,
)

_SAFE_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_ACCESS_LOGGER = logging.getLogger("app.http")


def resolve_request_id(header_value: str | None) -> str:
    """Validate incoming X-Request-ID (<=128 safe ASCII chars) or generate a fresh UUID."""
    if header_value is not None and _SAFE_REQUEST_ID_PATTERN.fullmatch(header_value):
        return header_value
    return str(uuid4())


def resolve_correlation_id(
    correlation_header: str | None,
    request_header: str | None = None,
) -> str:
    """Accept valid X-Correlation-ID or X-Request-ID (<=128 safe ASCII) or generate UUID."""
    for candidate in (correlation_header, request_header):
        if candidate is not None and _SAFE_REQUEST_ID_PATTERN.fullmatch(candidate):
            return candidate
    return str(uuid4())


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the FastAPI modular monolith application."""
    resolved_settings = settings or get_settings()
    configure_logging(
        resolved_settings.log_level,
        service_name=resolved_settings.app_name,
        environment=resolved_settings.app_env,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved_settings.validate_production_integrations()
        storage_provider = build_media_storage_provider(resolved_settings)
        validate_storage_capabilities(settings=resolved_settings, storage=storage_provider)
        app.state.media_storage = storage_provider
        engine = create_db_engine(resolved_settings)
        app.state.db_engine = engine
        app.state.session_factory = create_session_factory(engine)
        try:
            yield
        finally:
            await engine.dispose()

    is_prod = resolved_settings.app_env == "production"
    app = FastAPI(
        title=resolved_settings.app_name,
        debug=resolved_settings.app_debug,
        lifespan=lifespan,
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )
    app.state.settings = resolved_settings
    app.state.media_storage = build_media_storage_provider(resolved_settings)
    app.state.metrics = MetricsRegistry()

    cors_origins = resolved_settings.parse_cors_allowed_origins()
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "X-Request-ID",
                "X-Correlation-ID",
            ],
            expose_headers=["X-Request-ID", "X-Correlation-ID"],
        )

    trusted_hosts = resolved_settings.parse_trusted_hosts()
    if trusted_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=trusted_hosts)

    @app.middleware("http")
    async def request_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = resolve_correlation_id(
            request.headers.get("X-Correlation-ID"),
            request.headers.get("X-Request-ID"),
        )
        request.state.request_id = req_id
        request.state.correlation_id = req_id
        req_token = request_id_ctx.set(req_id)
        corr_token = correlation_id_ctx.set(req_id)
        started_mono = time.monotonic()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        finally:
            duration_seconds = max(0.0, time.monotonic() - started_mono)
            duration_ms = round(duration_seconds * 1000.0, 2)
            route = request.scope.get("route")
            matched_template = getattr(route, "path", None)
            metric_route = matched_template if isinstance(matched_template, str) else "unmatched"
            route_path = matched_template or request.url.path
            outcome = (
                "error" if status_code >= 500 else ("rejected" if status_code >= 400 else "success")
            )
            error_category = getattr(request.state, "error_category", None)
            app.state.metrics.record_http_request(
                method=request.method,
                route=metric_route,
                status_code=status_code,
                duration_seconds=duration_seconds,
                error_category=error_category,
            )
            log_extra = {
                "method": request.method,
                "path": request.url.path,
                "operation": f"{request.method} {route_path}",
                "status_code": status_code,
                "duration_ms": duration_ms,
                "outcome": outcome,
            }
            if request.url.path == "/health/live":
                _ACCESS_LOGGER.debug("http.request.completed", extra=log_extra)
            else:
                _ACCESS_LOGGER.info("http.request.completed", extra=log_extra)
            correlation_id_ctx.reset(corr_token)
            request_id_ctx.reset(req_token)
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Correlation-ID"] = req_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path == "/metrics":
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(metrics_router)
    app.include_router(auth_v1_router)
    app.include_router(customers_v1_router)
    app.include_router(catalogue_v1_router)
    app.include_router(catalogue_admin_v1_router)
    app.include_router(inventory_admin_v1_router)
    app.include_router(pricing_vat_admin_v1_router)
    app.include_router(promotions_v1_router)
    app.include_router(promotions_admin_v1_router)
    app.include_router(slots_v1_router)
    app.include_router(slots_admin_v1_router)
    app.include_router(cart_v1_router)
    app.include_router(checkout_v1_router)
    app.include_router(orders_v1_router)
    app.include_router(orders_admin_v1_router)
    app.include_router(deliveries_admin_v1_router)
    app.include_router(collections_admin_v1_router)
    app.include_router(payments_admin_v1_router)
    app.include_router(reports_admin_v1_router)
    app.include_router(admin_reporting_v1_router)
    app.include_router(suppliers_admin_v1_router)
    app.include_router(purchase_orders_admin_v1_router)
    app.include_router(returns_refunds_v1_router)
    app.include_router(returns_refunds_admin_v1_router)
    app.include_router(loyalty_v1_router)
    app.include_router(loyalty_admin_v1_router)
    app.include_router(notifications_v1_router)
    app.include_router(notifications_admin_v1_router)
    app.include_router(ops_admin_v1_router)
    app.include_router(webhooks_v1_router)
    return app


app = create_app()
