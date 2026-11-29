"""Tenant + correlation context middleware (pure ASGI).

One middleware, wired once in the shared app factory, that makes the NFR *"every log line + span is
tenant/correlation tagged"* hold for HTTP:

* a **correlation id** is taken from the inbound ``X-Correlation-Id`` / ``X-Request-Id`` header (or
  minted), bound into the log + span context immediately (so even pre-auth and error logs carry it),
  echoed back on the response, and threaded into the tenancy context-var so events published mid
  request inherit it;
* the **tenant id** is bound onto logs + span as soon as it is known. The authoritative tenant comes
  from the verified token (the ``current_auth`` dependency calls ``set_request_context``, which
  mirrors it onto logs + span). As a convenience for trusted service-to-service hops the inbound
  ``X-Crucibix-Tenant`` header is also read, but **only** as an observability hint — it is never used
  for data scoping and the verified-token value always wins.

It is a *pure ASGI* middleware on purpose: it runs the downstream app in the **same** task/context,
so tenant context set deep inside the request (by the auth dependency) is visible when this
middleware resumes to emit the access log — unlike Starlette's ``BaseHTTPMiddleware``, which runs the
endpoint in a detached context and would read the tenant back as ``None``.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from fastapi import FastAPI

from crucibix_platform.observability.context import (
    bind_observability_context,
    clear_observability_context,
)
from crucibix_platform.tenancy.context import current_tenant_id, set_correlation_id

#: The (non-authoritative) tenant hint header for trusted internal hops. Lower-cased for ASGI.
TENANT_HEADER = "x-crucibix-tenant"
CORRELATION_HEADERS = ("x-correlation-id", "x-request-id")

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def _header_tenant(headers: dict[str, str]) -> uuid.UUID | None:
    """Parse the tenant-hint header as a UUID; ignore anything malformed (never trust it blindly)."""
    raw = headers.get(TENANT_HEADER)
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


class TenantContextMiddleware:
    def __init__(self, app: ASGIApp, *, logger_name: str = "http") -> None:
        self.app = app
        self._log = structlog.get_logger(logger_name)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        correlation_id = next(
            (headers[h] for h in CORRELATION_HEADERS if headers.get(h)), None
        ) or str(uuid.uuid4())
        tenant_hint = _header_tenant(headers)

        # Fresh context for this request; bind what we know up front (correlation always, tenant hint
        # if a trusted upstream sent one). The verified token overrides tenant later, if present.
        clear_observability_context()
        set_correlation_id(correlation_id)
        bind_observability_context(correlation_id=correlation_id, tenant_id=tenant_hint)

        start = time.perf_counter()
        status = 500

        async def _send(message: dict[str, Any]) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", []).append(
                    (b"x-correlation-id", correlation_id.encode("latin-1"))
                )
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            # Same task/context → the tenant set by the auth dependency is visible here.
            tenant = current_tenant_id()
            self._log.info(
                "request",
                method=scope.get("method"),
                path=scope.get("path"),
                status=status,
                duration_ms=duration_ms,
                correlation_id=correlation_id,
                tenant_id=str(tenant) if tenant else None,
            )
            clear_observability_context()


def install_tenant_context_middleware(app: FastAPI) -> None:
    """Add :class:`TenantContextMiddleware` as the outermost middleware (one line for a service)."""
    app.add_middleware(TenantContextMiddleware)


__all__ = ["TenantContextMiddleware", "install_tenant_context_middleware", "TENANT_HEADER"]
