"""Ordering of full-snapshot events (``crucibix_platform.events.snapshots``).

The case that matters is the prod one (2026-12-28): two snapshots staged 40 ms apart, delivered
newest first. The older one must not replace the newer.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from crucibix_platform.events.envelope import EventEnvelope
from crucibix_platform.events.snapshots import EntitlementSnapshot, SnapshotVersion, revision_of
from crucibix_platform.persistence.snapshot import SnapshotVersionMixin

T0 = datetime(2026, 12, 28, 16, 56, 5, 855000, tzinfo=UTC)
T1 = T0 + timedelta(milliseconds=40)


def test_nothing_stored_yet_applies() -> None:
    assert SnapshotVersion(revision=1, occurred_at=T0).supersedes(None) is True
    assert SnapshotVersion().supersedes(None) is True


def test_a_higher_revision_supersedes_and_a_lower_or_equal_one_does_not() -> None:
    stored = SnapshotVersion(revision=7, occurred_at=T1)
    assert SnapshotVersion(revision=8, occurred_at=T1).supersedes(stored) is True
    assert SnapshotVersion(revision=6, occurred_at=T0).supersedes(stored) is False
    assert SnapshotVersion(revision=7, occurred_at=T1).supersedes(stored) is False


def test_revision_decides_even_when_the_clock_disagrees() -> None:
    # A publisher replica with a slow clock: revision is commit order, the timestamp is not.
    stored = SnapshotVersion(revision=7, occurred_at=T1)
    assert SnapshotVersion(revision=8, occurred_at=T0).supersedes(stored) is True
    assert SnapshotVersion(revision=6, occurred_at=T1 + timedelta(seconds=5)).supersedes(stored) is False


def test_without_revisions_the_later_occurred_at_wins() -> None:
    newer = SnapshotVersion(occurred_at=T1)
    older = SnapshotVersion(occurred_at=T0)
    assert older.supersedes(newer) is False
    assert newer.supersedes(older) is True


def test_a_tie_without_revisions_is_last_writer_wins() -> None:
    assert SnapshotVersion(occurred_at=T0).supersedes(SnapshotVersion(occurred_at=T0)) is True


@pytest.mark.parametrize(
    ("incoming", "stored", "expected"),
    [
        # Stored before the consumer kept revisions; incoming from the new publisher.
        (SnapshotVersion(revision=1, occurred_at=T1), SnapshotVersion(occurred_at=T0), True),
        (SnapshotVersion(revision=1, occurred_at=T0), SnapshotVersion(occurred_at=T1), False),
        # An in-flight pre-revision snapshot arriving after a revisioned one.
        (SnapshotVersion(occurred_at=T0), SnapshotVersion(revision=3, occurred_at=T1), False),
        # A legacy row with no version at all is replaced by anything.
        (SnapshotVersion(occurred_at=T0), SnapshotVersion(), True),
    ],
)
def test_mixed_versions_fall_back_to_occurred_at(
    incoming: SnapshotVersion, stored: SnapshotVersion, expected: bool
) -> None:
    assert incoming.supersedes(stored) is expected


def test_naive_stored_timestamps_are_read_as_utc() -> None:
    stored = SnapshotVersion(occurred_at=T1.replace(tzinfo=None))
    assert SnapshotVersion(occurred_at=T0).supersedes(stored) is False


@pytest.mark.parametrize("raw", [None, "5", -1, True, 2.0])
def test_a_missing_or_malformed_revision_is_absent(raw: object) -> None:
    assert revision_of({} if raw is None else {"revision": raw}) is None


def _envelope(data: dict[str, object], occurred_at: datetime) -> EventEnvelope:
    return EventEnvelope(
        type="billing.ModuleEntitlementChanged", data=dict(data), tenant_id=None, occurred_at=occurred_at
    )


def test_entitlement_snapshot_parses_object_and_string_modules() -> None:
    org = uuid.uuid4()
    snap = EntitlementSnapshot.of(
        _envelope(
            {
                "organizationId": str(org),
                "entitledModules": [{"module": "crm", "tier": "standard"}, "hr"],
                "revision": 4,
            },
            T0,
        )
    )
    assert snap.organization_id == org
    assert snap.modules == frozenset({"crm", "hr"})
    assert snap.version == SnapshotVersion(revision=4, occurred_at=T0)


def test_the_prod_reordering_keeps_the_newer_snapshot() -> None:
    org = str(uuid.uuid4())
    older = EntitlementSnapshot.of(
        _envelope({"organizationId": org, "entitledModules": [{"module": "catalog"}], "revision": 1}, T0)
    )
    newer = EntitlementSnapshot.of(
        _envelope({"organizationId": org, "entitledModules": [], "revision": 2}, T1)
    )
    stored: SnapshotVersion | None = None
    applied: frozenset[str] | None = None
    for snap in (newer, older):  # delivered newest first
        if snap.version.supersedes(stored):
            stored, applied = snap.version, snap.modules
    assert applied == frozenset()
    assert stored == newer.version


# --- SnapshotVersionMixin: the stored side --------------------------------------------------------


class _Base(DeclarativeBase):
    pass


class _Row(_Base, SnapshotVersionMixin):
    __tablename__ = "snapshot_rows"
    key: Mapped[str] = mapped_column(String(8), primary_key=True)
    payload: Mapped[str] = mapped_column(String(32))


def _replace(session: Session, payload: str, version: SnapshotVersion | None) -> bool:
    row = session.scalar(select(_Row).where(_Row.key == "org").with_for_update())
    if row is None:
        row = _Row(key="org", payload=payload)
        session.add(row)
    elif not row.holds_older_than(version):
        return False
    row.payload = payload
    row.stamp_snapshot_version(version)
    return True


def test_the_mixin_round_trips_and_refuses_an_older_snapshot() -> None:
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as s:
        assert _replace(s, "newer", SnapshotVersion(revision=2, occurred_at=T1)) is True
        s.commit()
    with Session(engine) as s:
        assert _replace(s, "older", SnapshotVersion(revision=1, occurred_at=T0)) is False
        s.commit()
    with Session(engine) as s:
        row = s.get(_Row, "org")
        assert row is not None
        assert row.payload == "newer"
        assert row.snapshot_version.revision == 2


def test_an_unversioned_row_is_replaced_and_an_unversioned_write_always_lands() -> None:
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as s:
        assert _replace(s, "seed", None) is True
        assert _replace(s, "event", SnapshotVersion(revision=1, occurred_at=T0)) is True
        assert _replace(s, "reseed", None) is True
        row = s.get(_Row, "org")
        assert row is not None
        assert (row.payload, row.snapshot_revision, row.snapshot_occurred_at) == ("reseed", None, None)
