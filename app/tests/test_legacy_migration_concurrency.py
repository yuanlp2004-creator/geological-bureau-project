"""Force overlapping migration requests at transaction boundaries, without timing sleeps or Jet."""

from contextlib import contextmanager

import pytest

from backend.db import Database
from backend.modules.legacy_migration import LegacyMigrationError, LegacyMigrationService
from backend.modules.methods import DEFAULT_CONDITIONS


@pytest.fixture
def migration(tmp_path, monkeypatch):
    database = Database(tmp_path / "migration.sqlite3")
    database.initialize()
    service = LegacyMigrationService(database)
    sources = [tmp_path / f"DIRECT.{ext}" for ext in ("MTD", "CFG", "OPT")]
    for source in sources:
        source.write_bytes(b"[test]\nsource=1\n")

    # Replace only the external format reader and its normalization. All transaction,
    # publication, ledger and report operations use the real database implementation.
    def normalized(*_args):
        return {
            "checks": {}, "issues": [], "counts": {"methods": 1, "spectral_lines": 0},
            "configuration": {"cfg": {}, "opt": {}},
            "dispersions": [{
                "name": "test", "legacy_id": 1, "frame_count": 2, "ccds_per_frame": 3,
                "points_per_ccd": 2048, "point_width": 14, "gap_points": [0] * 5,
                "ccd_indices": [0, 1, 2, 4, 5], "coefficients": [0, 10, -2000], "blob_evidence": {},
            }],
            "methods": [{
                "name": "test", "legacy_id": 1, "description": "", "modified_at": None, "lines": [],
                "conditions": {**DEFAULT_CONDITIONS, "legacy_dispersion_name": "test"},
                "evidence": {"primary": {"RealRefWave": DEFAULT_CONDITIONS["reference_wavelength_nm"]}},
            }],
        }

    monkeypatch.setattr(service.reader, "_read_access", lambda *_: ({}, {}))
    monkeypatch.setattr(service.normalization, "_normalize_access", normalized)
    return service, sources, service.stage(*sources, None)["id"]


def assert_single_commit(service, run_id):
    run = service.get(run_id)
    assert run["status"] == "committed" and run["error"] is None and run["committed_at"]
    assert run["report"]["phase"] == "committed"
    with service.database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM methods").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM method_versions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM legacy_import_entities WHERE run_id=?", (run_id,)).fetchone()[0] == 4
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='legacy_migration.commit'").fetchone()[0] == 1


@pytest.mark.parametrize("operation", ["stage", "commit"])
def test_late_request_returns_the_winning_commit(migration, monkeypatch, operation):
    service, sources, run_id = migration
    winner = LegacyMigrationService(service.database)
    receipts = []
    # The request has already seen 'staged'. Another caller commits before it gets the write lock.
    if operation == "stage":
        def read_access(*_args):
            receipts.append(winner.commit(run_id, None))
            return {}, {}

        monkeypatch.setattr(service.reader, "_read_access", read_access)
        result = service.stage(*sources, None)
    else:
        verify = service._assert_sources_current

        def verify_then_commit(files):
            verify(files)
            receipts.append(winner.commit(run_id, None))

        monkeypatch.setattr(service, "_assert_sources_current", verify_then_commit)
        result = service.commit(run_id, None)
    assert len(receipts) == 1 and receipts[0]["already_committed"] is False
    assert result == {**receipts[0], "already_committed": True}
    assert_single_commit(service, run_id)


def test_late_failure_report_cannot_overwrite_a_successful_retry(migration, monkeypatch):
    service, sources, run_id = migration
    writer = service.database.write
    winner = LegacyMigrationService(service.database)

    def fail(*_args):
        raise RuntimeError("injected rollback")

    @contextmanager
    def retry_after_rollback():
        try:
            with writer() as db:
                yield db
        except RuntimeError:
            # Another request acquires the lock between rollback and failure reporting.
            winner.commit(run_id, None)
            raise

    monkeypatch.setattr(service, "_after_entity_insert", fail)
    monkeypatch.setattr(service.database, "write", retry_after_rollback)
    with pytest.raises(LegacyMigrationError) as failure:
        service.commit(run_id, None)
    assert failure.value.code == "legacy_commit_failed"
    assert_single_commit(service, run_id)


def test_same_mtd_in_a_different_run_is_still_rejected(migration):
    service, sources, run_id = migration
    original = service.commit(run_id, None)
    sources[1].write_bytes(b"[test]\nsource=2\n")
    other = service.stage(*sources, None)
    assert other["id"] != run_id
    with pytest.raises(LegacyMigrationError) as caught:
        service.commit(other["id"], None)
    assert (caught.value.code, caught.value.status_code) == ("legacy_source_already_imported", 409)
    assert service.get(other["id"])["status"] == "failed"
    assert service.get(run_id) == original
    assert_single_commit(service, run_id)
