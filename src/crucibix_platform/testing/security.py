"""Reusable SECURITY-test helpers (doc-04 security tier).

Covers the authorization-abuse invariants a security review checks, driven over the real FastAPI
surface, and complements the two other shipped security nets:

* **authz-abuse** (here): a role *without* a privilege is denied — :func:`assert_privilege_enforced`
  (403 + ``missingPrivilege``), and an unauthenticated caller is denied — :func:`assert_requires_auth`.
* **tenant-isolation** (:mod:`crucibix_platform.testing.tenant_isolation`): one tenant cannot observe
  or mutate another's rows.
* **DAST** (:func:`zap_baseline_conf_path`): a ZAP baseline config template for the CI ``dast`` job.

The authz helpers are parametrized by a small ``authed_headers(privileges) -> headers`` callback the
service already has (its test harness mints tokens), so wiring a whole surface is a few lines.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Re-export the tenant-isolation net so a service imports its whole security toolkit from one place.
from crucibix_platform.testing.tenant_isolation import (
    IsolationCase,
    assert_tenant_isolation,
    assert_tenant_tables_covered,
)

#: Mints request headers for a caller holding exactly ``privileges`` (the service's token factory).
AuthedHeaders = Callable[[Iterable[str]], Mapping[str, str]]


@dataclass(frozen=True)
class PrivilegeCase:
    """One protected operation and the single privilege it must require."""

    method: str
    path: str
    privilege: str
    #: Optional JSON body for write operations (enough to pass request validation before authz).
    json: dict[str, Any] | None = None
    #: Baseline privileges the probing caller *does* hold (never including ``privilege``), to prove
    #: it is this specific privilege — not merely "any auth" — that gates the operation.
    baseline: frozenset[str] = field(default_factory=frozenset)


def _request(client: Any, method: str, path: str, *, headers: Mapping[str, str], json: Any) -> Any:
    fn = getattr(client, method.lower(), None)
    if fn is not None:
        return fn(path, headers=dict(headers), **({"json": json} if json is not None else {}))
    return client.request(method.upper(), path, headers=dict(headers), json=json)


def assert_privilege_enforced(
    client: Any,
    cases: Sequence[PrivilegeCase],
    *,
    authed_headers: AuthedHeaders,
) -> None:
    """For each case: a caller with ``baseline`` privileges but WITHOUT ``privilege`` gets 403 and the
    problem body names the missing privilege. Raises :class:`AssertionError` on the first breach."""
    for case in cases:
        assert case.privilege not in case.baseline, (
            f"{case.method} {case.path}: baseline must NOT include the privilege under test"
        )
        headers = authed_headers(case.baseline)
        resp = _request(client, case.method, case.path, headers=headers, json=case.json)
        assert resp.status_code == 403, (
            f"authz-abuse: {case.method} {case.path} without '{case.privilege}' returned "
            f"{resp.status_code}, expected 403"
        )
        body = resp.json()
        assert body.get("missingPrivilege") == case.privilege, (
            f"authz-abuse: {case.method} {case.path} should report missingPrivilege="
            f"'{case.privilege}', got {body.get('missingPrivilege')!r}"
        )


def assert_requires_auth(
    client: Any,
    requests: Sequence[tuple[str, str]],
    *,
    denied_statuses: frozenset[int] = frozenset({401, 403}),
) -> None:
    """Each ``(method, path)`` with NO credentials must be denied (401/403), never served."""
    for method, path in requests:
        resp = _request(client, method, path, headers={}, json=None)
        assert resp.status_code in denied_statuses, (
            f"unauthenticated {method} {path} returned {resp.status_code}, "
            f"expected one of {sorted(denied_statuses)}"
        )


def zap_baseline_conf_path() -> Path:
    """Filesystem path to the packaged OWASP ZAP baseline config template (rule tuning for the CI
    ``dast`` job). Copy to ``tests/security/zap-baseline.conf`` and tune per service."""
    from importlib.resources import files

    return Path(str(files("crucibix_platform.testing") / "templates" / "zap-baseline.conf"))


__all__ = [
    "PrivilegeCase",
    "AuthedHeaders",
    "assert_privilege_enforced",
    "assert_requires_auth",
    "zap_baseline_conf_path",
    "IsolationCase",
    "assert_tenant_isolation",
    "assert_tenant_tables_covered",
]
