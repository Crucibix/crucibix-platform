"""Unit tests for the observability foundation: context binding, the ASGI tenant/correlation
middleware, the consumer-span helper, and the ``configure_observability`` no-op / wiring behaviour."""

from __future__ import annotations

import uuid

import pytest
import structlog
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from crucibix_platform import PlatformSettings, create_app, require_privilege
from crucibix_platform.auth.context import AuthContext
from crucibix_platform.events.envelope import EventEnvelope
from crucibix_platform.observability import otel as otel_mod
from crucibix_platform.observability.consumer import consumer_span, observe_handlers
from crucibix_platform.observability.context import (
    CORRELATION_LOG_KEY,
    SUBJECT_LOG_KEY,
    TENANT_LOG_KEY,
    TENANT_SPAN_ATTR,
    bind_observability_context,
    clear_observability_context,
    set_span_attributes,
)
from crucibix_platform.observability.middleware import TENANT_HEADER
from crucibix_platform.tenancy.context import current_correlation_id, set_request_context

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
SUBJECT = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture(autouse=True)
def _clean_context():
    clear_observability_context()
    yield
    clear_observability_context()


# ── context binding ──────────────────────────────────────────────────────────


def test_bind_merges_only_present_fields_into_structlog() -> None:
    bind_observability_context(tenant_id=TENANT, correlation_id="corr-1")
    ctx = structlog.contextvars.get_contextvars()
    assert ctx[TENANT_LOG_KEY] == str(TENANT)
    assert ctx[CORRELATION_LOG_KEY] == "corr-1"
    assert SUBJECT_LOG_KEY not in ctx  # None values are not bound

    # A later authoritative value wins; unspecified fields are untouched.
    bind_observability_context(tenant_id=uuid.UUID("33333333-3333-3333-3333-333333333333"))
    assert structlog.contextvars.get_contextvars()[TENANT_LOG_KEY].startswith("33333333")
    assert structlog.contextvars.get_contextvars()[CORRELATION_LOG_KEY] == "corr-1"


def test_clear_drops_all_context() -> None:
    bind_observability_context(tenant_id=TENANT, correlation_id="corr-1")
    clear_observability_context()
    assert structlog.contextvars.get_contextvars() == {}


class _FakeSpan:
    def __init__(self, recording: bool = True) -> None:
        self._recording = recording
        self.attributes: dict[str, object] = {}

    def is_recording(self) -> bool:
        return self._recording

    def set_attribute(self, key: str, value: object) -> None:
        self.attributes[key] = value


def test_set_span_attributes_stringifies_and_skips_none() -> None:
    span = _FakeSpan()
    set_span_attributes(span, **{TENANT_SPAN_ATTR: TENANT, "x": None})
    assert span.attributes == {TENANT_SPAN_ATTR: str(TENANT)}


def test_set_span_attributes_noop_when_not_recording() -> None:
    span = _FakeSpan(recording=False)
    set_span_attributes(span, **{TENANT_SPAN_ATTR: TENANT})
    assert span.attributes == {}


def test_set_request_context_mirrors_into_logs() -> None:
    set_request_context(tenant_id=TENANT, correlation_id="corr-xyz", subject=SUBJECT)
    ctx = structlog.contextvars.get_contextvars()
    assert ctx[TENANT_LOG_KEY] == str(TENANT)
    assert ctx[CORRELATION_LOG_KEY] == "corr-xyz"
    assert ctx[SUBJECT_LOG_KEY] == str(SUBJECT)


# ── ASGI middleware ─────────────────────────────────────────────────────────


class _Verifier:
    def verify(self, token: str, *, correlation_id: str | None = None) -> AuthContext:
        return AuthContext(
            subject=SUBJECT,
            email="u@acme.test",
            tenant_id=TENANT,
            privileges=frozenset({"investors:read"}),
            correlation_id=correlation_id,
        )


def _ctx_app() -> TestClient:
    r = APIRouter()

    @r.get("/ctx")
    async def ctx() -> dict[str, object]:
        return {"log": dict(structlog.contextvars.get_contextvars()), "corr": current_correlation_id()}

    @r.get("/secure-ctx", dependencies=[Depends(require_privilege("investors:read"))])
    async def secure_ctx() -> dict[str, object]:
        return {"log": dict(structlog.contextvars.get_contextvars())}

    app = create_app(
        PlatformSettings(service_name="obs-test"), routers=[r], token_verifier=_Verifier()
    )
    return TestClient(app)


def test_middleware_generates_and_echoes_correlation_id() -> None:
    client = _ctx_app()
    resp = client.get("/v1/ctx")  # no inbound correlation header
    assert resp.status_code == 200
    generated = resp.headers["x-correlation-id"]
    assert generated and resp.json()["corr"] == generated
    assert resp.json()["log"][CORRELATION_LOG_KEY] == generated


def test_middleware_honours_inbound_correlation_header() -> None:
    client = _ctx_app()
    resp = client.get("/v1/ctx", headers={"X-Correlation-Id": "given-123"})
    assert resp.headers["x-correlation-id"] == "given-123"
    assert resp.json()["log"][CORRELATION_LOG_KEY] == "given-123"


def test_middleware_binds_authenticated_tenant_onto_log_context() -> None:
    client = _ctx_app()
    resp = client.get("/v1/secure-ctx", headers={"Authorization": "Bearer x"})
    assert resp.status_code == 200
    log = resp.json()["log"]
    assert log[TENANT_LOG_KEY] == str(TENANT)  # bound by the auth dependency, visible in-request


def test_middleware_reads_tenant_hint_header() -> None:
    client = _ctx_app()
    hint = uuid.uuid4()
    resp = client.get("/v1/ctx", headers={TENANT_HEADER: str(hint)})
    assert resp.json()["log"][TENANT_LOG_KEY] == str(hint)


def test_middleware_ignores_malformed_tenant_hint() -> None:
    client = _ctx_app()
    resp = client.get("/v1/ctx", headers={TENANT_HEADER: "not-a-uuid"})
    assert TENANT_LOG_KEY not in resp.json()["log"]


# ── consumer span helper ──────────────────────────────────────────────────────


def test_consumer_span_binds_then_clears() -> None:
    with consumer_span("orders.Thing", tenant_id=TENANT, correlation_id="c-9", event_id=uuid.uuid4()):
        ctx = structlog.contextvars.get_contextvars()
        assert ctx[TENANT_LOG_KEY] == str(TENANT)
        assert ctx[CORRELATION_LOG_KEY] == "c-9"
    assert structlog.contextvars.get_contextvars() == {}  # cleared on exit


def test_consumer_span_clears_on_exception() -> None:
    with pytest.raises(ValueError):
        with consumer_span("orders.Thing", tenant_id=TENANT):
            raise ValueError("boom")
    assert structlog.contextvars.get_contextvars() == {}


def test_observe_handlers_wraps_each_handler() -> None:
    seen: dict[str, object] = {}

    def handler(env: EventEnvelope) -> None:
        seen.update(structlog.contextvars.get_contextvars())

    wrapped = observe_handlers({"orders.Placed": handler})
    env = EventEnvelope(type="orders.Placed", data={}, tenant_id=TENANT, correlation_id="corr-7")
    wrapped["orders.Placed"](env)

    assert seen[TENANT_LOG_KEY] == str(TENANT)
    assert seen[CORRELATION_LOG_KEY] == "corr-7"
    assert structlog.contextvars.get_contextvars() == {}  # context cleared after handling


def test_consumer_metrics_record_is_safe_without_a_provider() -> None:
    # No MeterProvider installed in unit tests → the hook exists and is a no-op (never raises).
    otel_mod.consumer_metrics().record(duration_ms=1.2, attributes={"event.type": "x"})


# ── configure_observability: no-op vs wiring ──────────────────────────────────


def test_configure_observability_is_noop_without_endpoint() -> None:
    app = FastAPI()
    otel_mod.configure_observability(app, PlatformSettings(service_name="s"))  # no endpoint
    assert getattr(app, "_is_instrumented_by_opentelemetry", False) is False


def test_configure_observability_wires_instrumentation_with_endpoint(monkeypatch) -> None:
    calls: list[str] = []

    class _FakeFastAPIInstrumentor:
        @staticmethod
        def instrument_app(app, **kwargs) -> None:
            calls.append("fastapi")

    class _FakeInstrumentor:
        label = "?"

        def instrument(self, **kwargs) -> None:
            calls.append(self.label)

    def _httpx() -> _FakeInstrumentor:
        i = _FakeInstrumentor()
        i.label = "httpx"
        return i

    def _sqla() -> _FakeInstrumentor:
        i = _FakeInstrumentor()
        i.label = "sqlalchemy"
        return i

    def _logging() -> _FakeInstrumentor:
        i = _FakeInstrumentor()
        i.label = "logging"
        return i

    monkeypatch.setattr(otel_mod, "_install_providers", lambda s, e: calls.append("providers"))
    monkeypatch.setattr(otel_mod, "FastAPIInstrumentor", _FakeFastAPIInstrumentor)
    monkeypatch.setattr(otel_mod, "HTTPXClientInstrumentor", _httpx)
    monkeypatch.setattr(otel_mod, "SQLAlchemyInstrumentor", _sqla)
    monkeypatch.setattr(otel_mod, "LoggingInstrumentor", _logging)
    # Re-arm the process-global "instrument once" guard so this test exercises the wiring.
    monkeypatch.setattr(otel_mod, "_global_instrumented", False)

    app = FastAPI()
    settings = PlatformSettings(service_name="s", otel_exporter_otlp_endpoint="http://localhost:4318")
    otel_mod.configure_observability(app, settings)

    assert "providers" in calls
    assert "fastapi" in calls
    assert {"httpx", "sqlalchemy", "logging"} <= set(calls)


def test_signal_endpoint_appends_path_once() -> None:
    assert otel_mod._signal_endpoint("http://c:4318", "traces") == "http://c:4318/v1/traces"
    assert otel_mod._signal_endpoint("http://c:4318/", "metrics") == "http://c:4318/v1/metrics"
    assert otel_mod._signal_endpoint("http://c:4318/v1/traces", "traces") == "http://c:4318/v1/traces"
