from __future__ import annotations

import json
import struct
from contextlib import contextmanager
from pathlib import Path
from shutil import copy2

import pytest

from backend.db import Database, utc_now
from backend.modules.result_migration import ResultMigrationError, ResultMigrationService


def source_file(extension: str) -> Path:
    root = Path(__file__).resolve().parents[1] / ".." / "Spec Source" / "Bin" / "DATA"
    return next(path for path in root.resolve().glob(f"*.{extension}") if "20190421_1842" in path.name)


@pytest.mark.parametrize(("extension", "expected"), [("dat", (90, 3, 90)), ("pdt", (100, 10, 120))])
def test_s09_stage_commit_preserves_matrix_shape_and_metadata(
    tmp_path: Path, extension: str, expected: tuple[int, int, int]
) -> None:
    database = Database(tmp_path / "app.sqlite3")
    database.initialize()
    service = ResultMigrationService(database)
    staged = service.stage(str(source_file(extension)), None)  # type: ignore[arg-type]
    record = staged["staging"]["records"][0]
    assert staged["status"] == "staged"
    assert staged["report"]["checks"]["atomic_commit"] is None
    assert (record["sample_count"], record["line_count"], record["band_count"]) == expected
    assert record["endianness"] == "little"
    assert record["matrix_sha256"] == staged["parser"].get("matrix_sha256", record["matrix_sha256"])
    if extension == "pdt":
        assert record["method_legacy_id"] == 24
        assert record["method_match_status"] == "orphan"
        assert len(record["exposure_segments"]) == 10
        assert record["matrix_kind"] == "peak_back"
    else:
        assert record["method_legacy_id"] is None
        assert record["matrix_kind"] == "value"
    committed = service.commit(staged["id"], None)  # type: ignore[arg-type]
    assert committed["status"] == "committed"
    assert committed["report"]["checks"]["atomic_commit"] is True
    assert committed["report"]["imported"]["result_matrices"] == 1
    with database.read() as db:
        row = db.execute("SELECT format, length(matrix_blob), matrix_sha256 FROM result_matrices").fetchone()
        assert row is not None
        assert row["format"] == extension
        assert row["matrix_sha256"] == record["matrix_sha256"]
        assert db.execute("SELECT COUNT(*) FROM result_matrices").fetchone()[0] == 1
    repeated = service.stage(str(source_file(extension)), None)  # type: ignore[arg-type]
    assert repeated["already_committed"] is True


def test_s09_rejects_unknown_header_and_truncated_matrix(tmp_path: Path) -> None:
    database = Database(tmp_path / "app.sqlite3")
    database.initialize()
    service = ResultMigrationService(database)
    unknown = tmp_path / "bad.pdt"
    unknown.write_bytes(struct.pack("<H", 0x1234) + b"x")
    with pytest.raises(ResultMigrationError) as unknown_error:
        service.stage(str(unknown), None)  # type: ignore[arg-type]
    assert unknown_error.value.code == "result_header_unknown"
    truncated = tmp_path / "truncated.dat"
    raw = source_file("dat").read_bytes()
    truncated.write_bytes(raw[:-4])
    with pytest.raises(ResultMigrationError) as truncated_error:
        service.stage(str(truncated), None)  # type: ignore[arg-type]
    assert truncated_error.value.code == "result_file_truncated"


def test_s09_resolves_matching_legacy_method_without_reading_method_tables(tmp_path: Path) -> None:
    database = Database(tmp_path / "app.sqlite3")
    database.initialize()
    now = utc_now()
    with database.write() as db:
        db.execute(
            (
                "INSERT INTO legacy_migration_runs(id, fingerprint, status, source_files_json, "
                "reader_json, staging_json, report_json, created_at, updated_at) VALUES "
                "('legacy-run', 'legacy-fingerprint', 'committed', '{}', '{}', '{}', '{}', ?, ?)"
            ),
            (now, now),
        )
        db.execute(
            (
                "INSERT INTO legacy_import_entities(run_id, source_sha256, entity_type, "
                "legacy_key, target_id, payload_sha256, details_json, created_at) VALUES "
                "('legacy-run', 'legacy-fingerprint', 'method', '24', 77, 'payload', '{}', ?)"
            ),
            (now,),
        )
    staged = ResultMigrationService(database).stage(str(source_file("pdt")), None)  # type: ignore[arg-type]
    record = staged["staging"]["records"][0]
    assert record["method_legacy_id"] == 24
    assert record["method_target_id"] == 77
    assert record["method_match_status"] == "matched"


@pytest.fixture
def result_import(tmp_path):
    database = Database(tmp_path / "result.sqlite3")
    database.initialize()
    service = ResultMigrationService(database)
    path = copy2(source_file("dat"), tmp_path / "result.dat")
    return service, path, service.stage(str(path), None)["id"]


@pytest.mark.parametrize("action", ["commit", "stage", "failed_commit"])
def test_concurrent_result_import_preserves_the_winning_transaction(result_import, monkeypatch, action):
    service, path, run_id = result_import
    winner = ResultMigrationService(Database(service.database.path))
    write = service.database.write
    calls = []

    @contextmanager
    def race():
        # Pause either just before the normal write, or just before recording
        # a failure. Use a second connection with an independent writer lock.
        if action == "failed_commit" and not calls:
            calls.append("rollback")
            with write() as db:
                yield db
                raise RuntimeError("injected failure before commit")
        else:
            calls.append(winner.commit(run_id, None))
            with write() as db:
                yield db

    monkeypatch.setattr(service.database, "write", race)
    if action == "failed_commit":
        with pytest.raises(ResultMigrationError, match="rolled back"):
            service.commit(run_id, None)
    else:
        result = service.commit(run_id, None) if action == "commit" else service.stage(str(path), None)
        assert result["already_committed"] and result["id"] == run_id
    assert not calls[-1]["already_committed"]
    assert service.get(run_id) == calls[-1]
    with service.database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM result_matrices").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='result_migration.commit'").fetchone()[0] == 1
        assert len(service.output_sources(db, "dat")) == 1


def test_retry_result_commit_clears_failure_and_reuse_obeys_header(result_import):
    service, path, run_id = result_import
    wrong = copy2(path, path.with_suffix(".pdt"))
    with service.database.write() as db:
        db.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON audit_events "
                   "WHEN NEW.action='result_migration.commit' BEGIN SELECT RAISE(ABORT, 'fail'); END")
    with pytest.raises(ResultMigrationError):
        service.commit(run_id, None)
    assert service.get(run_id)["error"]["code"] == "result_commit_failed"
    with service.database.write() as db:
        db.execute("DROP TRIGGER fail_audit")
    assert service.commit(run_id, None)["error"] is None
    with pytest.raises(ResultMigrationError) as invalid:
        service.stage(str(wrong), None)
    assert invalid.value.code == "result_header_unknown"
    assert service.stage(str(path), None)["already_committed"]


@pytest.mark.parametrize("operation", [
    "DELETE FROM result_migration_staging_records",
    "UPDATE result_migration_staging_records SET record_index=1",
    "UPDATE result_migration_staging_records SET payload_json='{}'",
    "UPDATE result_migration_staging_records SET matrix_blob=zeroblob(length(matrix_blob))",
    "UPDATE result_migration_staging_records SET matrix_sha256='wrong'",
])
def test_damaged_result_staging_cannot_be_published(result_import, operation):
    service, path, run_id = result_import
    with service.database.write() as db:
        db.execute(operation)
    with pytest.raises(ResultMigrationError) as failure:
        service.commit(run_id, None)
    assert failure.value.code == "result_staging_invalid"
    with service.database.read() as db:
        assert not db.execute("SELECT 1 FROM result_matrices").fetchone()
    retry = service.stage(str(path), None)
    assert service.commit(retry["id"], None)["status"] == "committed"


def test_result_commit_binds_both_staging_copies_to_the_source(result_import):
    service, _, run_id = result_import
    with service.database.write() as db:
        public = json.loads(db.execute("SELECT staging_json FROM result_migration_runs").fetchone()[0])
        payload = public["records"][0]
        payload["lines"][0]["element"] = "Xx"
        db.execute("UPDATE result_migration_runs SET staging_json=?", (json.dumps(public),))
        db.execute("UPDATE result_migration_staging_records SET payload_json=?", (json.dumps(payload),))
    with pytest.raises(ResultMigrationError) as failure:
        service.commit(run_id, None)
    assert failure.value.code == "result_staging_invalid"
    with service.database.read() as db:
        assert not db.execute("SELECT 1 FROM result_matrices").fetchone()


def test_result_commit_rechecks_source_when_writer_becomes_available(result_import, monkeypatch):
    service, path, run_id = result_import
    write = service.database.write

    @contextmanager
    def while_waiting_for_lock():
        if path.stat().st_size > 1:
            path.write_bytes(b"x")
        with write() as db:
            yield db

    monkeypatch.setattr(service.database, "write", while_waiting_for_lock)
    with pytest.raises(ResultMigrationError) as failure:
        service.commit(run_id, None)
    assert failure.value.code == "result_source_changed_since_stage"
    with service.database.read() as db:
        assert not db.execute("SELECT 1 FROM result_matrices").fetchone()
