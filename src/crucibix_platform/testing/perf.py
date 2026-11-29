"""Reusable PERF-test helpers (doc-04 perf tier) enforcing the NFR latency budgets:
**p95 read < 300 ms / write < 600 ms**.

Two complementary layers:

1. :func:`assert_p95_latency` — an in-process p95 budget assertion that drives any callable (typically
   a closure over a FastAPI ``TestClient``). It needs no k6, no Docker and no database beyond what the
   service's own harness provides, so it runs in the **normal** local/CI gate and guards the real NFR
   number — not just a vague "didn't blow up" ceiling.
2. :data:`K6_SMOKE_TEMPLATE` / :func:`k6_template_path` — a ready k6 script (thresholds pre-wired to
   the same budgets) a service drops into ``tests/perf/<name>.js`` for the CI ``perf`` job, which runs
   it against the booted service. Fill in the two ``EDIT`` arrays with the service's read/write paths.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

# The doc-04 NFR budgets, in milliseconds. Imported by services so the number lives in one place.
READ_P95_BUDGET_MS = 300.0
WRITE_P95_BUDGET_MS = 600.0


def percentile(values: list[float], pct: float) -> float:
    """The ``pct`` (0–100) percentile via nearest-rank — deterministic, no numpy."""
    if not values:
        raise ValueError("percentile() of empty sample")
    ordered = sorted(values)
    rank = max(1, min(len(ordered), round(pct / 100.0 * len(ordered) + 0.5)))
    return ordered[rank - 1]


def measure_latencies(call: Callable[[], object], *, n: int, warmup: int = 0) -> list[float]:
    """Call ``call()`` ``warmup`` + ``n`` times; return the last ``n`` wall-clock durations in ms."""
    for _ in range(warmup):
        call()
    samples: list[float] = []
    for _ in range(n):
        start = time.perf_counter()
        call()
        samples.append((time.perf_counter() - start) * 1000.0)
    return samples


def assert_p95_latency(
    call: Callable[[], object],
    *,
    budget_ms: float,
    n: int = 50,
    warmup: int = 5,
    label: str = "operation",
) -> float:
    """Assert the p95 wall-clock latency of ``call`` is within ``budget_ms``. Returns the measured p95.

    Example (a read, budget 300 ms)::

        assert_p95_latency(
            lambda: client.get("/v1/orders", headers=h).raise_for_status(),
            budget_ms=READ_P95_BUDGET_MS, label="list orders",
        )
    """
    samples = measure_latencies(call, n=n, warmup=warmup)
    p95 = percentile(samples, 95)
    assert p95 <= budget_ms, (
        f"p95 latency budget breach [{label}]: p95={p95:.1f}ms > {budget_ms:.0f}ms "
        f"(n={n}, max={max(samples):.1f}ms)"
    )
    return p95


def k6_template_path() -> Path:
    """Filesystem path to the packaged k6 smoke-test template (for copy-into-service / docs)."""
    from importlib.resources import files

    return Path(str(files("crucibix_platform.testing") / "templates" / "k6_service_smoke.js"))


__all__ = [
    "READ_P95_BUDGET_MS",
    "WRITE_P95_BUDGET_MS",
    "percentile",
    "measure_latencies",
    "assert_p95_latency",
    "k6_template_path",
]
