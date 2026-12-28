"""Storing which version of a full snapshot a read-model row holds.

A row that a full-snapshot event replaces (e.g. a tenant's entitled modules, projected from
``billing.ModuleEntitlementChanged``) mixes in :class:`SnapshotVersionMixin`. The consumer then
replaces the row only when the incoming snapshot supersedes it::

    row = session.scalar(select(Model).where(Model.organization_id == org).with_for_update())
    if row is not None and not row.holds_older_than(version):
        return False  # stale: a newer snapshot is already stored
    ...replace the payload...
    row.stamp_snapshot_version(version)

Lock the row (``with_for_update``) before comparing, so two consumer workers handling two snapshots
for the same tenant at once cannot both pass the check and let the older one commit last. A tenant
with no row yet has nothing to lock; two concurrent first inserts collide on the primary key and the
loser is redelivered, when it finds the row and compares.

The columns are nullable: rows written before versions were kept, and writes that carry no version
(seeds, tests), hold ``None`` and are replaced by any snapshot.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime
from sqlalchemy.orm import Mapped, mapped_column

from crucibix_platform.events.snapshots import SnapshotVersion


class SnapshotVersionMixin:
    """``snapshot_revision`` + ``snapshot_occurred_at``: the version of the snapshot a row holds."""

    snapshot_revision: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    snapshot_occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def snapshot_version(self) -> SnapshotVersion:
        return SnapshotVersion(revision=self.snapshot_revision, occurred_at=self.snapshot_occurred_at)

    def holds_older_than(self, version: SnapshotVersion | None) -> bool:
        """Whether a snapshot at ``version`` should replace this row (``None``: always)."""
        return version is None or version.supersedes(self.snapshot_version)

    def stamp_snapshot_version(self, version: SnapshotVersion | None) -> None:
        self.snapshot_revision = version.revision if version is not None else None
        self.snapshot_occurred_at = version.occurred_at if version is not None else None


__all__ = ["SnapshotVersionMixin"]
