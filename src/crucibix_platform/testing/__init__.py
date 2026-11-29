"""Test-support helpers that services import from their own test suites.

Nothing in this subpackage is imported by the runtime package, so pulling it in never drags
test-only machinery into a service image. The headline export is the **tenant-isolation
invariant** (``tenant_isolation``): the reusable net that replaces the DB-level guarantee
Postgres RLS used to give (see ``crucibix-docs/architecture/auth-migration-spike.md`` risk #4).
"""

from __future__ import annotations

from crucibix_platform.testing.contract import (
    assert_openapi_conformance,
    load_asgi_schema,
    verify_pacts,
)
from crucibix_platform.testing.perf import (
    READ_P95_BUDGET_MS,
    WRITE_P95_BUDGET_MS,
    assert_p95_latency,
    k6_template_path,
    measure_latencies,
    percentile,
)
from crucibix_platform.testing.security import (
    PrivilegeCase,
    assert_privilege_enforced,
    assert_requires_auth,
    zap_baseline_conf_path,
)
from crucibix_platform.testing.tenant_isolation import (
    IsolationCase,
    TenantIsolationViolation,
    assert_tenant_isolation,
    assert_tenant_tables_covered,
    tenant_owned_tables,
)

__all__ = [
    # tenant-isolation net
    "IsolationCase",
    "TenantIsolationViolation",
    "assert_tenant_isolation",
    "assert_tenant_tables_covered",
    "tenant_owned_tables",
    # contract tier
    "assert_openapi_conformance",
    "load_asgi_schema",
    "verify_pacts",
    # perf tier
    "READ_P95_BUDGET_MS",
    "WRITE_P95_BUDGET_MS",
    "assert_p95_latency",
    "measure_latencies",
    "percentile",
    "k6_template_path",
    # security tier
    "PrivilegeCase",
    "assert_privilege_enforced",
    "assert_requires_auth",
    "zap_baseline_conf_path",
]
