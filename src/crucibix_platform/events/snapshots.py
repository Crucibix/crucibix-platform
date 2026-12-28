"""Ordering for full-snapshot events, such as ``billing.ModuleEntitlementChanged``.

A snapshot event carries a tenant's *whole* state, so a consumer replaces what it stored with what
arrived. Delivery is at-least-once and **unordered** (SQS standard queues), so two snapshots staged
moments apart can arrive the wrong way round: deduping on ``event_id`` does not help, both are new.
Without an age check the older one lands last and silently wins (prod, 2026-12-28: two module
revokes 40 ms apart left identity on the older entitlement set).

A consumer therefore stores the :class:`SnapshotVersion` of the snapshot it applied, next to it, and
applies an incoming snapshot only when :meth:`SnapshotVersion.supersedes` says it is newer.

How "newer" is decided
----------------------
* ``revision`` — a per-tenant counter the publisher raises by one for every snapshot it stages, in
  the same transaction and under the same row lock, so it follows commit order exactly. When both
  sides carry one, it alone decides: a higher revision wins, an equal or lower one is stale. Clock
  ties and skew between publisher replicas cannot reorder it.
* ``occurred_at`` — the envelope timestamp, used only when either side has no revision (a snapshot
  published before revisions existed, or stored before the consumer kept them). Later or equal
  wins, which is the old last-writer-wins behaviour for the one case it cannot tell apart.
* Nothing stored yet, or nothing to compare → apply.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from crucibix_platform.events.envelope import EventEnvelope

REVISION_FIELD = "revision"
"""The ``data`` key a snapshot event carries its per-tenant revision under."""


@dataclass(frozen=True, slots=True)
class SnapshotVersion:
    """How old a snapshot is: the publisher's per-tenant revision and/or when it occurred."""

    revision: int | None = None
    occurred_at: datetime | None = None

    @classmethod
    def of(cls, envelope: EventEnvelope) -> SnapshotVersion:
        """The version an incoming snapshot envelope carries (``data.revision`` + ``occurred_at``)."""
        return cls(revision=revision_of(envelope.data), occurred_at=envelope.occurred_at)

    def supersedes(self, stored: SnapshotVersion | None) -> bool:
        """Whether a snapshot of this version should replace the one stored at ``stored``.

        ``stored`` is ``None`` when nothing has been stored for the tenant yet.
        """
        if stored is None:
            return True
        if self.revision is not None and stored.revision is not None:
            return self.revision > stored.revision
        if self.occurred_at is not None and stored.occurred_at is not None:
            return _aware(self.occurred_at) >= _aware(stored.occurred_at)
        return True


def revision_of(data: dict[str, Any]) -> int | None:
    """The snapshot's revision from an event's ``data``, or ``None`` if it has none.

    A missing, non-integer or negative value is treated as absent rather than raising: the snapshot
    is still applied by ``occurred_at``, so a malformed counter can never wedge a tenant.
    """
    raw = data.get(REVISION_FIELD)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return raw


@dataclass(frozen=True, slots=True)
class EntitlementSnapshot:
    """A parsed ``billing.ModuleEntitlementChanged``: the tenant's whole entitled module set."""

    organization_id: uuid.UUID
    modules: frozenset[str]
    version: SnapshotVersion

    @classmethod
    def of(cls, envelope: EventEnvelope) -> EntitlementSnapshot:
        data = envelope.data
        return cls(
            organization_id=uuid.UUID(str(data["organizationId"])),
            modules=frozenset(
                str(m["module"] if isinstance(m, dict) else m) for m in data.get("entitledModules") or []
            ),
            version=SnapshotVersion.of(envelope),
        )


def _aware(value: datetime) -> datetime:
    # A naive timestamp (e.g. read back from a column without a time zone) is UTC by convention.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


__all__ = ["REVISION_FIELD", "EntitlementSnapshot", "SnapshotVersion", "revision_of"]
