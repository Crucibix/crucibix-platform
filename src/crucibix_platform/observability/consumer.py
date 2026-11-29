"""Observability for event consumers.

HTTP spans/metrics come from the FastAPI instrumentation; the async backbone needs the mirror. This
wraps an :class:`~crucibix_platform.events.envelope.EventEnvelope` handler in a CONSUMER span carrying
``tenant``, ``correlation`` and ``event id`` — bound onto both the logs and the span — and records
the consumer metrics (processed-count + handler latency + outcome).

A service wires every handler in one line::

    from crucibix_platform.observability import observe_handlers
    return SqsConsumer(..., handlers=observe_handlers(_handlers(container)))

or decorate a single handler with :func:`observe_handler`. Guarded: with no OTel SDK / no collector it
degrades to a plain log-context bind + no-op metrics, so unit tests need nothing extra.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext

from crucibix_platform.events.consumer import Handler
from crucibix_platform.events.envelope import EventEnvelope
from crucibix_platform.observability.context import (
    EVENT_ID_SPAN_ATTR,
    EVENT_TYPE_SPAN_ATTR,
    bind_observability_context,
    clear_observability_context,
    set_span_attributes,
)
from crucibix_platform.observability.otel import consumer_metrics

try:
    from opentelemetry import trace
    from opentelemetry.trace import SpanKind

    _OTEL_IMPORTED = True
except Exception:  # pragma: no cover - defensive
    _OTEL_IMPORTED = False


@contextmanager
def consumer_span(
    event_type: str,
    *,
    tenant_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
    event_id: uuid.UUID | None = None,
) -> Iterator[None]:
    """Run a block as a traced, context-bound, metered consumer step for ``event_type``."""
    span_cm = (
        trace.get_tracer("crucibix.events").start_as_current_span(
            f"consume {event_type}", kind=SpanKind.CONSUMER
        )
        if _OTEL_IMPORTED
        else nullcontext()
    )
    start = time.perf_counter()
    outcome = "ok"
    with span_cm:
        bind_observability_context(tenant_id=tenant_id, correlation_id=correlation_id)
        set_span_attributes(**{EVENT_TYPE_SPAN_ATTR: event_type, EVENT_ID_SPAN_ATTR: event_id})
        try:
            yield
        except Exception:
            outcome = "error"
            raise
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            consumer_metrics().record(
                duration_ms=duration_ms,
                attributes={
                    "event.type": event_type,
                    "tenant_id": str(tenant_id) if tenant_id else "none",
                    "outcome": outcome,
                },
            )
            clear_observability_context()


def observe_handler(handler: Handler) -> Handler:
    """Wrap one envelope handler so each invocation is traced + context-bound + metered."""

    def _wrapped(env: EventEnvelope) -> None:
        with consumer_span(
            env.type,
            tenant_id=env.tenant_id,
            correlation_id=env.correlation_id,
            event_id=env.event_id,
        ):
            handler(env)

    return _wrapped


def observe_handlers(handlers: dict[str, Handler]) -> dict[str, Handler]:
    """Wrap a whole ``{event_type: handler}`` map (the one-line wiring for a service consumer)."""
    return {event_type: observe_handler(handler) for event_type, handler in handlers.items()}


__all__ = ["consumer_span", "observe_handler", "observe_handlers"]
