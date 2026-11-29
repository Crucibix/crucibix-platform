"""Observability: structlog JSON logging + OpenTelemetry tracing/metrics, with tenant + correlation
context on every log line and span, for both HTTP and event consumers.

Wiring (a service gets HTTP observability for free via ``create_app``; consumers wire one line):

    from crucibix_platform.observability import observe_handlers
    SqsConsumer(..., handlers=observe_handlers(handlers))
"""

from __future__ import annotations

from crucibix_platform.observability.consumer import (
    consumer_span,
    observe_handler,
    observe_handlers,
)
from crucibix_platform.observability.context import (
    bind_observability_context,
    clear_observability_context,
)
from crucibix_platform.observability.middleware import (
    TENANT_HEADER,
    TenantContextMiddleware,
    install_tenant_context_middleware,
)
from crucibix_platform.observability.otel import (
    ConsumerMetrics,
    configure_logging,
    configure_observability,
    consumer_metrics,
)

__all__ = [
    "configure_observability",
    "configure_logging",
    "consumer_metrics",
    "ConsumerMetrics",
    "bind_observability_context",
    "clear_observability_context",
    "TenantContextMiddleware",
    "install_tenant_context_middleware",
    "TENANT_HEADER",
    "consumer_span",
    "observe_handler",
    "observe_handlers",
]
