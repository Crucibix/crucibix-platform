# Production-hardening recipe (W1 observability + W2 test-matrix) — per service

The reusable foundation for Waves **W1 (observability)** and **W2 (test-matrix)** lives in
`crucibix-platform`. This is the checklist a fan-out session follows to harden **one** service. It is
small by design: the shared factory does the HTTP work for free, so most of the work is the
consumer one-liner and the four test tiers.

Pilot reference (everything below proven end-to-end): **`crucibix-orders`**.

---

## 0. Bump the platform dependency

The observability bootstrap + middleware + test templates ship in `crucibix-platform`. A service picks
them up by resolving `crucibix-platform @ main` (CI) / the local editable checkout. No version bump
needed beyond `main`; just re-sync the service venv against the merged platform.

## 1. Observability — HTTP (zero per-service lines)

Every service builds its app through `crucibix_platform.create_app`, which now:

* configures structlog JSON logging,
* calls `configure_observability(app, settings)` — a **no-op unless** `otel_exporter_otlp_endpoint`
  is set, otherwise a real TracerProvider + MeterProvider (OTLP/HTTP) with a `service.name` resource,
  and auto-instrumentation of **FastAPI + httpx + SQLAlchemy + logging**, and
* installs `TenantContextMiddleware`, which binds **tenant + correlation** onto every log line and
  span and echoes `X-Correlation-Id`.

So an HTTP service that already uses `create_app` is done — nothing to add. The authoritative tenant
comes from the verified token: `set_request_context` (called by the `current_auth` dependency) mirrors
tenant/correlation/subject onto the logs **and** the current span.

**The one line to turn on export** (per env, not code) — set in the service's config/compose:

```
CRUCIBIX_OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318
```

Unset (unit tests, bare local) ⇒ fully inert, no collector needed.

## 2. Observability — event consumers (one line)

Wrap the handler map where the consumer is built:

```python
from crucibix_platform.observability import observe_handlers

return SqsConsumer(
    queue_url=queue_url,
    handlers=observe_handlers(_handlers(container)),   # ← the one line
    region=settings.aws_region,
    endpoint_url=settings.aws_endpoint_url,
)
```

Each event is now a CONSUMER span carrying `tenant`, `correlation` and `event id`, bound onto the logs,
and metered (`crucibix.events.processed` + `crucibix.events.duration`). Guarded: no collector ⇒ log
bind + no-op metrics, so unit tests need nothing. (Single handler? use `observe_handler(fn)`.)

## 3. Test tiers (W2) — `crucibix_platform.testing`

Add the tiers the service lacks. All helpers are parametrized so each is a few lines.

### 3a. Contract (`tests/contract/`)
```python
from crucibix_platform.testing import assert_openapi_conformance

def test_openapi_in_sync():
    assert_openapi_conformance(build_app(...), ROOT / "openapi.yaml")
```
Guards path/operationId drift + that every `/v1` op declares `x-required-privilege`. The CI `contract`
job additionally runs **Schemathesis** against the booted service and `pytest tests/contract` (Pact).
In-process fuzz is optional via `load_asgi_schema(app)` + `@schema.parametrize()`; a Pact provider hook
is `verify_pacts(...)` (skips green with no pacts).

### 3b. Perf (`tests/perf/`)
```python
from crucibix_platform.testing import assert_p95_latency, READ_P95_BUDGET_MS, WRITE_P95_BUDGET_MS

def test_list_is_within_read_budget(harness):
    h = harness.auth(harness.admin(org))
    assert_p95_latency(lambda: harness.client.get("/v1/orders", headers=h),
                       budget_ms=READ_P95_BUDGET_MS, label="list orders")
```
Enforces the NFR **p95 read < 300 ms / write < 600 ms** in the normal gate (no k6/Docker). For the CI
`perf` job, drop the shipped k6 template into `tests/perf/<svc>_smoke.js` (locate it via
`crucibix_platform.testing.k6_template_path()`): fill its two path arrays; thresholds are pre-wired.

### 3c. Security / authz-abuse (`tests/security/`)
```python
from crucibix_platform.testing import PrivilegeCase, assert_privilege_enforced, assert_requires_auth

CASES = [
    PrivilegeCase("GET",  "/v1/orders",    "orders.orders:read"),
    PrivilegeCase("POST", "/v1/customers", "orders.customers:write", json={"name": "x"},
                  baseline=frozenset({"orders.customers:read"})),
]
def test_privileges_enforced(harness):
    assert_privilege_enforced(harness.client, CASES,
                              authed_headers=lambda p: harness.auth(harness.token_for(tenant_id=org, privileges=set(p))))
def test_requires_auth(harness):
    assert_requires_auth(harness.client, [("GET", "/v1/orders")])
```
A role **without** the privilege gets 403 + `missingPrivilege`. For the CI `dast` job, copy the ZAP
baseline config from `crucibix_platform.testing.zap_baseline_conf_path()` to
`tests/security/zap-baseline.conf` and tune.

### 3d. Tenant-isolation (confirm it exists)
Every service must prove one tenant cannot observe/mutate another's rows. Many already do (HTTP-level
or the formal contract). If absent, use `IsolationCase` + `assert_tenant_isolation` +
`assert_tenant_tables_covered` (see `crucibix_platform/testing/tenant_isolation.py`).

### 3e. BDD (`tests/features/`)
Only the three services missing it (operations, investors, media) add a `tests/features` dir.

## 4. Local collector (infra)

`crucibix-infra/local` ships an `otel-collector` (profile `observability`) on `:4318`. Point a service
at it with `CRUCIBIX_OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318` to exercise traces/metrics
locally. Leave it unset for the default inert path.

## 5. Gate (merge-when-green-locally)

```bash
uv run --quiet ruff check src tests
uv run --quiet mypy src
uv run --quiet python -m pytest -q
```

Open a PR per repo. The reusable `python-service.yml` runs the contract/perf/dast gates report-only
(skip-if-absent) until a service opts into `strict-*`.
