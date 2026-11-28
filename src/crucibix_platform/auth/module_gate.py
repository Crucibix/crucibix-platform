"""Centralized per-tenant module-entitlement gate policy.

Every business service gates each endpoint two ways: the caller must hold the operation's required
*privilege* **and** the endpoint's *module* must be active for the tenant. The "module-active"
decision reads a per-tenant read model that each service projects from
``billing.ModuleEntitlementChanged`` events.

This module is the **single, reviewed place** that turns that read-model lookup into an allow/deny,
instead of the same policy being copy-pasted into ~17 service ``deps.py`` files (where a one-line
drift could silently weaken the fleet). Services call :func:`module_active`; they own only the
lookup (``uow.module_gate.entitled_modules(tenant_id)``) and the privilege check.

Policy
------
* ``tenant_id is None`` — platform operator / pre-tenant route. **Allowed**; such requests are
  gated by privilege alone (there is no tenant to attribute a module entitlement to). The
  module read model is not even consulted.
* ``entitled`` is an explicit ``frozenset`` — the service has a current snapshot for the tenant.
  Allow iff ``module in entitled``; otherwise deny (403 ``missingModule`` at the call site).
* ``entitled is None`` — the service has **never received** a ``ModuleEntitlementChanged`` snapshot
  for this tenant yet ("unknown"). This is **fail-CLOSED** (deny) by default: an unprovisioned or
  not-yet-projected tenant must not transparently gain access to a gated module.

  It is overridable to **fail-OPEN** per-process via the environment flag
  ``CRUCIBIX_MODULE_GATE_FAIL_OPEN`` (``1``/``true``/``yes``/``on``). This exists as a **transition
  grace window**: flipping the fleet to fail-closed is only safe once every service's module-gate
  read model already holds each existing tenant's current entitlements. Until that backfill is
  confirmed, operators keep the flag set so the old fail-open behaviour is preserved; the actual
  cutover is unsetting it fleet-wide. See
  ``crucibix-docs/architecture/deferred-work-register.md`` for the rollout + the backfill
  prerequisite.

The flag is read from the process environment on each call (not cached) so it can be toggled per
deployment without threading service settings down into request handling, and so tests can exercise
both policies deterministically.
"""

from __future__ import annotations

import os
import uuid

_FAIL_OPEN_ENV = "CRUCIBIX_MODULE_GATE_FAIL_OPEN"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def fail_open_on_unknown() -> bool:
    """Whether an *unknown* tenant (no entitlement snapshot yet) should be allowed.

    ``True`` only when ``CRUCIBIX_MODULE_GATE_FAIL_OPEN`` is set to a truthy value. Default
    (unset / anything else) is ``False`` → fail-closed.
    """
    return os.getenv(_FAIL_OPEN_ENV, "").strip().lower() in _TRUTHY


def module_active(
    entitled: frozenset[str] | None,
    module: str,
    *,
    tenant_id: uuid.UUID | None,
) -> bool:
    """Decide whether ``module`` is active for the request's tenant.

    :param entitled: the tenant's currently-entitled module keys as projected from
        ``billing.ModuleEntitlementChanged``, or ``None`` if no snapshot has ever been received for
        the tenant. For a pre-tenant request (``tenant_id is None``) the caller may pass ``None``;
        it is not consulted.
    :param module: the module key this endpoint belongs to (e.g. ``"operations"``).
    :param tenant_id: the authenticated tenant, or ``None`` for platform/pre-tenant context.
    :returns: ``True`` to allow the module gate, ``False`` to deny (the caller raises 403).
    """
    if tenant_id is None:
        return True  # platform / pre-tenant context is gated by privilege alone
    if entitled is None:
        return fail_open_on_unknown()  # no snapshot yet → fail CLOSED unless the grace flag is set
    return module in entitled


__all__ = ["module_active", "fail_open_on_unknown"]
