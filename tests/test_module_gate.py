"""Policy tests for the centralized module-entitlement gate (``crucibix_platform.auth.module_gate``).

The gate is the single reviewed place that turns a per-tenant entitlement lookup into allow/deny.
The behaviour that matters for the fleet-wide fail-OPEN → fail-CLOSED flip is the "unknown tenant"
case, so it is covered both ways (default closed, env-overridden open).
"""

from __future__ import annotations

import uuid

import pytest

from crucibix_platform.auth.module_gate import fail_open_on_unknown, module_active

MODULE = "operations"


@pytest.fixture(autouse=True)
def _clear_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    # Guarantee a clean, fail-closed default regardless of the ambient environment.
    monkeypatch.delenv("CRUCIBIX_MODULE_GATE_FAIL_OPEN", raising=False)


def test_unknown_tenant_fails_closed_by_default() -> None:
    # No snapshot ever received for this tenant → deny.
    assert module_active(None, MODULE, tenant_id=uuid.uuid4()) is False


def test_unknown_tenant_fails_open_when_env_flag_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CRUCIBIX_MODULE_GATE_FAIL_OPEN", "1")
    assert module_active(None, MODULE, tenant_id=uuid.uuid4()) is True


def test_module_present_in_entitled_set_is_allowed() -> None:
    assert module_active(frozenset({"operations", "crm"}), MODULE, tenant_id=uuid.uuid4()) is True


def test_module_absent_from_entitled_set_is_denied() -> None:
    # An explicit snapshot that excludes the module denies regardless of the fail-open flag.
    assert module_active(frozenset({"crm", "finance"}), MODULE, tenant_id=uuid.uuid4()) is False


def test_module_absent_is_denied_even_with_fail_open_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CRUCIBIX_MODULE_GATE_FAIL_OPEN", "1")
    assert module_active(frozenset({"crm"}), MODULE, tenant_id=uuid.uuid4()) is False


def test_pre_tenant_context_is_always_allowed() -> None:
    # Platform / pre-tenant routes are gated by privilege alone; the module read model is not read.
    assert module_active(None, MODULE, tenant_id=None) is True


def test_pre_tenant_context_allowed_even_with_an_excluding_set() -> None:
    assert module_active(frozenset({"crm"}), MODULE, tenant_id=None) is True


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", "on", " on "])
def test_fail_open_flag_truthy_values(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CRUCIBIX_MODULE_GATE_FAIL_OPEN", value)
    assert fail_open_on_unknown() is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "nope"])
def test_fail_open_flag_falsy_values(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CRUCIBIX_MODULE_GATE_FAIL_OPEN", value)
    assert fail_open_on_unknown() is False
