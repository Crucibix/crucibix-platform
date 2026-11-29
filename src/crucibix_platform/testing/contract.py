"""Reusable CONTRACT-test helpers (doc-04 contract tier).

Three layers, from cheapest to heaviest — a service wires the ones it needs in a few lines:

1. :func:`assert_openapi_conformance` — *structural* drift guard (PyYAML only, runs in the normal
   gate): the committed ``openapi.yaml`` and the live FastAPI app expose the same paths + operationIds,
   every ``/v1`` operation declares ``x-required-privilege``, and operationIds are unique. This is the
   same shape the finance/messaging exemplars assert, lifted so every service gets it for free.
2. :func:`load_asgi_schema` — load a Schemathesis schema straight off the running ASGI app for an
   in-process property/fuzz suite (``@schema.parametrize()``). Schemathesis is imported lazily.
3. :func:`verify_pacts` — a Pact *provider* verification hook (``tests/contract``) the CI gate runs;
   pact is imported lazily and the call is skipped cleanly when a service has no recorded pacts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI


def _load_yaml(spec_path: str | Path) -> dict[str, Any]:
    import yaml  # lazy: PyYAML is only needed by the services that run contract tests

    data: dict[str, Any] = yaml.safe_load(Path(spec_path).read_text())
    return data


def _operation_ids(spec: dict[str, Any]) -> set[str]:
    return {
        op["operationId"]
        for path in spec.get("paths", {}).values()
        for op in path.values()
        if isinstance(op, dict) and "operationId" in op
    }


#: Infrastructure paths that live under the shared factory but are not part of a service's contract.
_HEALTH_PATHS = frozenset({"/healthz", "/readyz"})


def _strip_prefix(path: str, prefix: str) -> str:
    return path[len(prefix) :] if prefix and path.startswith(prefix) else path


def assert_openapi_conformance(
    app: FastAPI,
    spec_path: str | Path,
    *,
    api_prefix: str = "",
    require_privileges: bool = True,
    public_paths: frozenset[str] | set[str] | tuple[str, ...] = (),
    exact_paths: bool = True,
) -> None:
    """Assert the running app conforms to the committed OpenAPI document.

    * **Every committed path/operation is served** by the app (the contract is implemented). Paths are
      compared after stripping ``api_prefix`` from the live routes (the committed spec documents paths
      without the service's mount prefix, e.g. ``/orders`` live at ``/v1/orders``); health routes are
      ignored on both sides.
    * ``exact_paths`` (default) additionally forbids *undocumented* surface: the app serves nothing
      beyond the committed paths (+ health + ``public_paths``).
    * committed operationIds ⊆ live operationIds, and live operationIds are unique.
    * ``require_privileges``: every committed operation (minus ``public_paths``) declares
      ``x-required-privilege``.

    Raises :class:`AssertionError` (so pytest renders a failure) naming the exact drift.
    """
    committed = _load_yaml(spec_path)
    live = app.openapi()
    public = frozenset(public_paths)

    committed_paths = {p for p in committed.get("paths", {}) if p not in _HEALTH_PATHS}
    served = {
        _strip_prefix(p, api_prefix)
        for p in live.get("paths", {})
        if p not in _HEALTH_PATHS
    }

    unserved = committed_paths - served
    assert not unserved, f"committed paths NOT served by the app: {sorted(unserved)}"
    if exact_paths:
        undocumented = served - committed_paths - public
        assert not undocumented, f"undocumented paths served by the app: {sorted(undocumented)}"

    committed_ops = _operation_ids(committed)
    live_ops = _operation_ids(live)
    assert committed_ops <= live_ops, (
        f"committed operationIds not served by the app: {sorted(committed_ops - live_ops)}"
    )

    # Uniqueness in the live app (duplicate operationIds break client codegen + the gate).
    live_id_list = [
        op["operationId"]
        for path in live.get("paths", {}).values()
        for op in path.values()
        if isinstance(op, dict) and "operationId" in op
    ]
    dupes = sorted({i for i in live_id_list if live_id_list.count(i) > 1})
    assert not dupes, f"duplicate operationIds served by the app: {dupes}"

    if require_privileges:
        missing_priv = [
            op["operationId"]
            for path, ops in committed.get("paths", {}).items()
            if path not in _HEALTH_PATHS and path not in public
            for op in ops.values()
            if isinstance(op, dict) and "operationId" in op and "x-required-privilege" not in op
        ]
        assert not missing_priv, f"operations missing x-required-privilege: {sorted(missing_priv)}"


def load_asgi_schema(app: FastAPI, *, base_path: str = "/openapi.json") -> Any:
    """Load a Schemathesis schema from the running ASGI app (lazy import).

    Usage in a service ``tests/contract/test_fuzz.py``::

        schema = load_asgi_schema(build_app(...))

        @schema.parametrize()
        def test_api_conforms(case):
            case.call_and_validate()
    """
    import schemathesis  # lazy: heavy, only needed by the contract-fuzz suite

    loader = getattr(schemathesis, "openapi", schemathesis)
    return loader.from_asgi(base_path, app)


def verify_pacts(
    *,
    provider: str,
    provider_base_url: str,
    pact_dir: str | Path,
    publish: bool = False,
) -> bool:
    """Run Pact provider verification for every ``*.json`` pact under ``pact_dir``.

    Returns ``False`` (skip, stay green) when ``pact`` is unavailable or there are no recorded pacts —
    so a service can add this hook before any consumer has published a contract. Lazy import.
    """
    pact_path = Path(pact_dir)
    pacts = sorted(str(p) for p in pact_path.glob("*.json")) if pact_path.is_dir() else []
    if not pacts:
        return False
    try:
        from pact import Verifier  # type: ignore[import-not-found]
    except Exception:
        return False
    verifier = Verifier(provider=provider, provider_base_url=provider_base_url)
    success, _ = verifier.verify_pacts(*pacts, publish_verification_results=publish)
    assert success == 0, f"Pact provider verification failed for {provider}"
    return True


__all__ = ["assert_openapi_conformance", "load_asgi_schema", "verify_pacts"]
