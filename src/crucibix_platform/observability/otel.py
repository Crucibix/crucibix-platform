"""Observability bootstrap.

``configure_observability(app, settings)`` is the single entry point every service's app factory
calls (it already does, via :func:`crucibix_platform.api.app.create_app`). It:

* always configures **structlog** JSON logging, and keeps query strings out of the uvicorn and httpx
  log lines; then
* if — and only if — ``settings.otel_exporter_otlp_endpoint`` is set (staging/prod, or a local
  collector), stands up a real OpenTelemetry pipeline: a ``TracerProvider`` + OTLP span exporter and
  a ``MeterProvider`` + OTLP metric exporter, both carrying a ``Resource`` with ``service.name`` /
  ``service.namespace`` / ``deployment.environment``, and auto-instruments **FastAPI + httpx +
  SQLAlchemy + logging**. FastAPI instrumentation emits request count + latency metrics for free;
  :func:`consumer_metrics` is the matching hook for event-consumer metrics.

Everything is guarded and idempotent: with no endpoint it is a pure no-op (so unit tests and local
runs need no collector), the SDK import is defensive, and the global providers / global instrumentors
are installed at most once per process even when many services build an app in the same interpreter.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import structlog
from fastapi import FastAPI

from crucibix_platform.config import PlatformSettings
from crucibix_platform.observability.query_strings import drop_query_strings

try:  # Shipped dependency; import defensively so a stripped image still boots (just un-traced).
    from opentelemetry import metrics, trace
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.logging import LoggingInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    _OTEL_IMPORTED = True
except Exception:  # pragma: no cover - defensive
    _OTEL_IMPORTED = False

_log = structlog.get_logger("observability")

# Process-global guards: providers and the global (non-per-app) instrumentors install once.
_providers_installed = False
_global_instrumented = False


def configure_logging(level: str = "INFO") -> None:
    """Structured JSON logging via structlog, and no query strings from the libraries' own loggers."""
    logging.basicConfig(level=level)
    drop_query_strings()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ]
    )


def _signal_endpoint(base: str, signal: str) -> str:
    """Derive the per-signal OTLP/HTTP URL from a base collector endpoint.

    The OTLP/HTTP exporter uses an explicit ``endpoint=`` verbatim (unlike the env var, it does not
    append the signal path), so we append ``/v1/<signal>`` to a bare base ourselves. A caller that
    already passes a full ``.../v1/traces`` URL is left untouched.
    """
    base = base.rstrip("/")
    if base.endswith(f"/v1/{signal}"):
        return base
    return f"{base}/v1/{signal}"


def _install_providers(settings: PlatformSettings, endpoint: str) -> None:
    global _providers_installed
    if _providers_installed:
        return
    resource = Resource.create(
        {
            "service.name": settings.service_name,
            "service.namespace": "crucibix",
            "deployment.environment": settings.environment,
        }
    )

    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=_signal_endpoint(endpoint, "traces")))
    )
    trace.set_tracer_provider(tracer_provider)

    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[
            PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=_signal_endpoint(endpoint, "metrics"))
            )
        ],
    )
    metrics.set_meter_provider(meter_provider)
    _providers_installed = True


def _server_request_hook(span: Any, scope: dict[str, Any]) -> None:
    """Stamp the inbound correlation id onto every server span — even unauthenticated requests, which
    never reach the auth dependency that otherwise binds tenant/correlation context."""
    if span is None or not getattr(span, "is_recording", lambda: False)():
        return
    headers = {k.decode().lower(): v.decode() for k, v in (scope.get("headers") or [])}
    correlation = headers.get("x-correlation-id") or headers.get("x-request-id")
    if correlation:
        from crucibix_platform.observability.context import CORRELATION_SPAN_ATTR

        span.set_attribute(CORRELATION_SPAN_ATTR, correlation)


def _instrument_global() -> None:
    global _global_instrumented
    if _global_instrumented:
        return
    # Inject trace/span ids into stdlib log records (structlog already renders JSON).
    actions: tuple[tuple[str, Callable[[], object]], ...] = (
        ("httpx", lambda: HTTPXClientInstrumentor().instrument()),
        ("sqlalchemy", lambda: SQLAlchemyInstrumentor().instrument()),
        ("logging", lambda: LoggingInstrumentor().instrument(set_logging_format=False)),
    )
    for name, action in actions:
        try:
            action()
        except Exception:  # pragma: no cover - already-instrumented or optional backend missing
            _log.warning("otel_instrumentation_unavailable", component=name)
    _global_instrumented = True


def configure_observability(app: FastAPI, settings: PlatformSettings) -> None:
    """Configure logging always; stand up tracing/metrics + instrumentation iff an OTLP endpoint is set."""
    configure_logging(settings.log_level)
    endpoint = settings.otel_exporter_otlp_endpoint
    if not endpoint or not _OTEL_IMPORTED:
        # No collector configured (or SDK absent): logs stay structured, tracing is a no-op. This is
        # the default for unit tests and local dev — nothing to tear down, nothing to connect to.
        return
    try:
        _install_providers(settings, endpoint)
        FastAPIInstrumentor.instrument_app(app, server_request_hook=_server_request_hook)
        _instrument_global()
        _log.info("observability_configured", endpoint=endpoint, service=settings.service_name)
    except Exception:  # pragma: no cover - never let telemetry wiring break app startup
        _log.warning("observability_setup_failed", endpoint=endpoint, exc_info=True)


def get_meter(name: str = "crucibix.events") -> Any:
    """The OTel meter (no-op when no provider is installed), or ``None`` if the SDK is absent."""
    if not _OTEL_IMPORTED:
        return None
    return metrics.get_meter(name)


class ConsumerMetrics:
    """The hook for event-consumer metrics: a processed-count counter + a handler-latency histogram.

    Built from the global meter, so it is a no-op until an OTLP endpoint installs a MeterProvider —
    callers (the consumer-span helper) can always record unconditionally.
    """

    def __init__(self) -> None:
        meter = get_meter("crucibix.events")
        if meter is None:
            self._processed = self._duration = None
            return
        self._processed = meter.create_counter(
            "crucibix.events.processed",
            unit="1",
            description="Event-consumer messages processed, by type/tenant/outcome.",
        )
        self._duration = meter.create_histogram(
            "crucibix.events.duration",
            unit="ms",
            description="Event-consumer handler latency in milliseconds.",
        )

    def record(self, *, duration_ms: float, attributes: dict[str, str]) -> None:
        if self._processed is not None:
            self._processed.add(1, attributes)
        if self._duration is not None:
            self._duration.record(duration_ms, attributes)


_consumer_metrics: ConsumerMetrics | None = None


def consumer_metrics() -> ConsumerMetrics:
    """Process-wide :class:`ConsumerMetrics` singleton (lazy)."""
    global _consumer_metrics
    if _consumer_metrics is None:
        _consumer_metrics = ConsumerMetrics()
    return _consumer_metrics


__all__ = [
    "configure_logging",
    "configure_observability",
    "consumer_metrics",
    "ConsumerMetrics",
    "get_meter",
]
