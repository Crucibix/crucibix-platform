"""Bind tenant + correlation (+ subject / event) context onto BOTH the structured logs and the
current trace span, in one place.

This is the mechanism behind the NFR *"100% of endpoints + event consumers traced/metered with
tenant + correlation context"*. Rather than making every log call and every span remember to attach
the tenant, anything that establishes request/consumer context calls :func:`bind_observability_context`
once and:

* the fields are merged into structlog's context-vars, so **every** subsequent log line in that
  task/request automatically carries them (the logging config already runs
  ``structlog.contextvars.merge_contextvars``); and
* the same fields are set as attributes on the **current span**, so the trace is searchable by
  tenant / correlation id.

OpenTelemetry is imported defensively: if the SDK is absent, or no span is active, the span side is a
silent no-op — so unit tests and local runs (no collector) need nothing. structlog is a hard platform
dependency, so the log side always works.
"""

from __future__ import annotations

import uuid
from typing import Any

import structlog

try:  # OpenTelemetry is a shipped dependency, but stay import-safe if it is ever stripped.
    from opentelemetry import trace as _trace
except Exception:  # pragma: no cover - defensive
    _trace = None  # type: ignore[assignment]

# ── Attribute / field names ─────────────────────────────────────────────────────────────────────
# Span attribute keys (dotted, OTel convention) and the structlog field names. The log field names
# match what the fleet already logs (``tenant_id`` / ``correlation_id``) so dashboards don't churn.
TENANT_SPAN_ATTR = "crucibix.tenant_id"
CORRELATION_SPAN_ATTR = "crucibix.correlation_id"
SUBJECT_SPAN_ATTR = "crucibix.subject"
EVENT_ID_SPAN_ATTR = "crucibix.event.id"
EVENT_TYPE_SPAN_ATTR = "crucibix.event.type"

TENANT_LOG_KEY = "tenant_id"
CORRELATION_LOG_KEY = "correlation_id"
SUBJECT_LOG_KEY = "subject"


def _current_span() -> Any | None:
    """The active span, or ``None`` when OTel is absent / no span is recording."""
    if _trace is None:
        return None
    span = _trace.get_current_span()
    # The no-op span returned when nothing is recording has ``is_recording() is False``.
    if span is None or not span.is_recording():
        return None
    return span


def set_span_attributes(span: Any | None = None, /, **attrs: Any) -> None:
    """Set ``attrs`` (skipping ``None`` values) on ``span`` or the current span, if one is recording."""
    target = span if span is not None else _current_span()
    if target is None or not target.is_recording():
        return
    for key, value in attrs.items():
        if value is not None:
            target.set_attribute(key, str(value))


def bind_log_context(**fields: Any) -> None:
    """Merge non-``None`` ``fields`` into structlog's context-vars (carried on every later log line)."""
    present = {k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in fields.items() if v is not None}
    if present:
        structlog.contextvars.bind_contextvars(**present)


def bind_observability_context(
    *,
    tenant_id: uuid.UUID | str | None = None,
    correlation_id: str | None = None,
    subject: uuid.UUID | str | None = None,
) -> None:
    """Bind tenant / correlation / subject onto the structured logs **and** the current span.

    Safe to call repeatedly (e.g. a header hint first, then the authoritative value from the verified
    token): each call only updates the fields it is given, later authoritative values win.
    """
    bind_log_context(
        **{
            TENANT_LOG_KEY: tenant_id,
            CORRELATION_LOG_KEY: correlation_id,
            SUBJECT_LOG_KEY: subject,
        }
    )
    set_span_attributes(
        **{
            TENANT_SPAN_ATTR: tenant_id,
            CORRELATION_SPAN_ATTR: correlation_id,
            SUBJECT_SPAN_ATTR: subject,
        }
    )


def clear_observability_context() -> None:
    """Drop all structlog context-vars (call at the end of a request / event to prevent bleed)."""
    structlog.contextvars.clear_contextvars()


__all__ = [
    "TENANT_SPAN_ATTR",
    "CORRELATION_SPAN_ATTR",
    "SUBJECT_SPAN_ATTR",
    "EVENT_ID_SPAN_ATTR",
    "EVENT_TYPE_SPAN_ATTR",
    "TENANT_LOG_KEY",
    "CORRELATION_LOG_KEY",
    "SUBJECT_LOG_KEY",
    "bind_observability_context",
    "bind_log_context",
    "set_span_attributes",
    "clear_observability_context",
]
