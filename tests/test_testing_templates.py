"""Unit tests for the reusable test-TEMPLATE helpers (contract / perf / security tiers)."""

from __future__ import annotations

import copy
import time
import uuid

import pytest
import yaml
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from crucibix_platform import PlatformSettings, create_app, require_privilege
from crucibix_platform.auth.context import AuthContext
from crucibix_platform.testing import (
    PrivilegeCase,
    assert_openapi_conformance,
    assert_p95_latency,
    assert_privilege_enforced,
    assert_requires_auth,
    k6_template_path,
    percentile,
    zap_baseline_conf_path,
)
from crucibix_platform.testing.perf import READ_P95_BUDGET_MS, WRITE_P95_BUDGET_MS

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")


class _PrivVerifier:
    """Bearer token is a comma-separated privilege list; always a valid tenant caller."""

    def verify(self, token: str, *, correlation_id: str | None = None) -> AuthContext:
        return AuthContext(
            subject=uuid.uuid4(),
            email="u@acme.test",
            tenant_id=TENANT,
            privileges=frozenset(p for p in token.split(",") if p),
            correlation_id=correlation_id,
        )


def _app() -> TestClient:
    r = APIRouter()

    @r.get(
        "/things",
        operation_id="listThings",
        openapi_extra={"x-required-privilege": "things:read"},
        dependencies=[Depends(require_privilege("things:read"))],
    )
    async def list_things() -> dict[str, list]:
        return {"items": []}

    @r.post(
        "/things",
        operation_id="createThing",
        openapi_extra={"x-required-privilege": "things:write"},
        dependencies=[Depends(require_privilege("things:write"))],
    )
    async def create_thing() -> dict[str, bool]:
        return {"ok": True}

    app = create_app(PlatformSettings(service_name="tmpl"), routers=[r], token_verifier=_PrivVerifier())
    return TestClient(app)


def _authed_headers(privileges):
    return {"Authorization": "Bearer " + ",".join(sorted(privileges))}


# ── contract ──────────────────────────────────────────────────────────────────


def test_openapi_conformance_passes_for_matching_spec(tmp_path) -> None:
    client = _app()
    spec = client.app.openapi()  # type: ignore[attr-defined]
    spec_file = tmp_path / "openapi.yaml"
    spec_file.write_text(yaml.safe_dump(spec))
    assert_openapi_conformance(client.app, spec_file)  # type: ignore[attr-defined]


def test_openapi_conformance_is_prefix_aware(tmp_path) -> None:
    # Fleet convention: the committed spec documents paths WITHOUT the /v1 mount prefix.
    client = _app()
    spec = copy.deepcopy(client.app.openapi())  # type: ignore[attr-defined]
    spec["paths"] = {p.replace("/v1", "", 1): op for p, op in spec["paths"].items()}
    spec_file = tmp_path / "openapi.yaml"
    spec_file.write_text(yaml.safe_dump(spec))
    assert_openapi_conformance(client.app, spec_file, api_prefix="/v1")  # type: ignore[attr-defined]


def test_openapi_conformance_detects_path_drift(tmp_path) -> None:
    client = _app()
    spec = copy.deepcopy(client.app.openapi())  # type: ignore[attr-defined]
    spec["paths"]["/v1/ghost"] = {"get": {"operationId": "ghost"}}
    spec_file = tmp_path / "openapi.yaml"
    spec_file.write_text(yaml.safe_dump(spec))
    with pytest.raises(AssertionError, match="NOT served by the app"):
        assert_openapi_conformance(client.app, spec_file)  # type: ignore[attr-defined]


def test_openapi_conformance_flags_missing_privilege(tmp_path) -> None:
    client = _app()
    spec = copy.deepcopy(client.app.openapi())  # type: ignore[attr-defined]
    for op in spec["paths"]["/v1/things"].values():
        op.pop("x-required-privilege", None)
    spec_file = tmp_path / "openapi.yaml"
    spec_file.write_text(yaml.safe_dump(spec))
    with pytest.raises(AssertionError, match="x-required-privilege"):
        assert_openapi_conformance(client.app, spec_file)  # type: ignore[attr-defined]


# ── perf ──────────────────────────────────────────────────────────────────────


def test_percentile_nearest_rank() -> None:
    assert percentile([10, 20, 30, 40, 50], 95) == 50
    assert percentile([5.0], 95) == 5.0


def test_assert_p95_latency_passes_for_fast_call() -> None:
    p95 = assert_p95_latency(lambda: None, budget_ms=READ_P95_BUDGET_MS, n=20, warmup=2)
    assert p95 < READ_P95_BUDGET_MS


def test_assert_p95_latency_breaches_on_slow_call() -> None:
    with pytest.raises(AssertionError, match="budget breach"):
        assert_p95_latency(lambda: time.sleep(0.02), budget_ms=5, n=10, warmup=0, label="slow")


def test_budgets_are_the_nfr_numbers() -> None:
    assert (READ_P95_BUDGET_MS, WRITE_P95_BUDGET_MS) == (300.0, 600.0)


def test_template_files_are_shipped_and_locatable() -> None:
    k6 = k6_template_path()
    zap = zap_baseline_conf_path()
    assert k6.is_file() and "p(95)<300" in k6.read_text() and "p(95)<600" in k6.read_text()
    assert zap.is_file() and "zap-baseline" in zap.read_text()


# ── security (authz-abuse) ──────────────────────────────────────────────────────


def test_assert_privilege_enforced_passes() -> None:
    client = _app()
    cases = [
        PrivilegeCase("GET", "/v1/things", "things:read"),
        PrivilegeCase("POST", "/v1/things", "things:write", json={}, baseline=frozenset({"things:read"})),
    ]
    assert_privilege_enforced(client, cases, authed_headers=_authed_headers)


def test_assert_privilege_enforced_fails_when_not_gated() -> None:
    client = _app()
    # Wrong expected privilege → the operation does not report it → the helper flags the gap.
    bad = [PrivilegeCase("GET", "/v1/things", "things:admin")]
    with pytest.raises(AssertionError):
        assert_privilege_enforced(client, bad, authed_headers=_authed_headers)


def test_assert_requires_auth() -> None:
    client = _app()
    assert_requires_auth(client, [("GET", "/v1/things"), ("POST", "/v1/things")])
