from __future__ import annotations

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from threading import Event

import pytest

from backend.db import Database
from backend.modules.maintenance import MaintenanceError, MaintenanceService


@pytest.mark.parametrize("failure", ["registration", "commit", "after_commit"])
def test_backup_publication_matches_both_records_after_errors(tmp_path, monkeypatch, failure):
    database = Database(tmp_path / "db.sqlite3")
    database.initialize()
    service = MaintenanceService(database)
    target = tmp_path / "backups" / "copy.sqlite3"
    write = database.write

    @contextmanager
    def interrupt():
        with write() as db:
            yield db
            assert target.is_file()
            if failure == "commit":
                raise sqlite3.IntegrityError("commit failed")
        raise sqlite3.OperationalError("after commit")

    def fail_registration(*args, **kwargs):
        raise sqlite3.IntegrityError("registration failed")

    with monkeypatch.context() as patch:
        if failure == "registration":
            patch.setattr(service, "_record_operation", fail_registration)
        else:
            patch.setattr(database, "write", interrupt)
        if failure == "after_commit":
            result = service.backup("backups", target.name)
        else:
            with pytest.raises(MaintenanceError, match="在线备份失败"):
                service.backup("backups", target.name)
    if failure != "after_commit":
        assert not list(target.parent.iterdir())
        assert not service.status()["operations"] and not service.list_backups()
        result = service.backup("backups", target.name)
    assert [row["id"] for row in service.list_backups()] == [result["id"]]
    assert [op["operation"] for op in service.status()["operations"]] == ["backup"]
    assert service.restore_rehearsal(result["id"])["status"] == "verified"


@pytest.mark.parametrize("directory", ["tmp", "logs"])
def test_cleanup_cannot_delete_a_registered_backup(tmp_path, monkeypatch, directory):
    database = Database(tmp_path / "db.sqlite3")
    database.initialize()
    service = MaintenanceService(database, tmp_path / "logs" / "runtime.jsonl")
    now = service._now()
    monkeypatch.setattr(service, "_now", lambda: now)
    backup = service.backup(directory, "runtime.jsonl.1", retention_days=30)
    stale = tmp_path / directory / "runtime.jsonl.2"
    stale.write_bytes(b"stale")
    now += timedelta(days=8)
    cleanup = service.cleanup_logs if directory == "logs" else service.cleanup_temp
    assert cleanup(7)["removed"] == [str(stale)]
    assert service.restore_rehearsal(backup["id"])["status"] == "verified"
    assert not service.retention()["removed"]
    now += timedelta(days=23)
    assert not cleanup(7)["removed"]
    assert service.retention()["removed"] == [backup["backup_path"]]


def test_wal_checkpoint_reports_incomplete_until_reader_releases_snapshot(tmp_path, monkeypatch):
    database = Database(tmp_path / "db.sqlite3")
    database.initialize()
    service = MaintenanceService(database)
    connect = database.connect

    def short_timeout():
        db = connect()
        db.execute("PRAGMA busy_timeout=10")
        return db

    monkeypatch.setattr(database, "connect", short_timeout)
    with database.read() as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM app_settings").fetchone()
        with database.write() as db:
            db.execute("INSERT INTO app_settings VALUES ('probe', '1', 'now')")
        for mode in ("PASSIVE", "TRUNCATE"):
            result = service.checkpoint(mode)
            assert result["status"] == "blocked"
            busy, pages, written = result["result"]
            assert result["busy"] == bool(busy) == (mode == "TRUNCATE")
            assert result["remaining_pages"] == pages - written > 0
            operation = next(op for op in service.status()["operations"] if op["id"] == result["operation_id"])
            assert operation["status"] == "blocked" and operation["details"]["remaining_pages"] == pages - written
    result = service.checkpoint("TRUNCATE")
    assert result["status"] == "completed" and not result["busy"] and result["remaining_pages"] == 0


@pytest.mark.parametrize("action", ["checkpoint", "optimize"])
@pytest.mark.parametrize("deny", [False, True])
def test_maintenance_closes_handles_even_on_error(tmp_path, monkeypatch, action, deny):
    database = Database(tmp_path / "db.sqlite3")
    database.initialize()
    service = MaintenanceService(database)
    connect = database.connect
    handles = []

    def retain_connection():
        db = connect()
        handles.append(db)
        if deny:
            db.set_authorizer(lambda *args: sqlite3.SQLITE_DENY)
        return db

    monkeypatch.setattr(database, "connect", retain_connection)
    if deny:
        with pytest.raises(sqlite3.DatabaseError):
            getattr(service, action)()
    else:
        getattr(service, action)()
    assert handles
    for connection in handles:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
    database.path.rename(tmp_path / "released.sqlite3")


def test_retention_removes_only_the_expired_backup_that_owns_the_file(tmp_path, monkeypatch):
    database = Database(tmp_path / "data" / "test.sqlite3")
    database.initialize()
    service = MaintenanceService(database)
    now = service._now()
    monkeypatch.setattr(service, "_now", lambda: now)
    directory = str(tmp_path / "backups")
    first = service.backup(directory, "repeat.sqlite3", 1)
    other = service.backup(directory, "replaced.sqlite3", 1)
    replaced = Path(other["backup_path"])
    # Same path and length, different contents.
    data = bytearray(replaced.read_bytes())
    data[63] ^= 1
    replaced.write_bytes(data)
    now += timedelta(days=2)
    cleaned = service.retention()
    assert cleaned["removed"] == [first["backup_path"]]
    assert cleaned["skipped"] == [{"id": other["id"], "reason": "backup_file_changed"}]
    assert not service.retention()["removed"]
    second = service.backup(directory, "repeat.sqlite3", 30)
    assert service.restore_rehearsal(second["id"])["status"] == "verified"
    assert not service.retention()["removed"]
    assert service.verify_backup(second["id"])["verification"]["integrity"] == "ok"
    assert replaced.read_bytes() == data and database.path.is_file()
    now += timedelta(days=31)
    assert service.retention()["removed"] == [second["backup_path"]]
    assert not service.retention()["removed"]


def test_reclaim_does_not_confuse_a_concurrent_save_with_a_changed_snapshot(tmp_path, monkeypatch):
    database = Database(tmp_path / "reclaim.sqlite3")
    database.initialize()
    service = MaintenanceService(database)
    snapshot = service._snapshot
    started = Event()

    def save_method():
        started.set()
        with database.write() as connection:
            connection.execute(
                "INSERT INTO methods(name,description,work_type,status,created_at,updated_at) "
                "VALUES ('concurrent', '', 'spectral', 'active', '2026-01-01', '2026-01-01')"
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = None

        def while_reclaiming(connection):
            nonlocal writer
            result = snapshot(connection)
            if writer is None:
                protected = database._write_lock.locked()
                writer = pool.submit(save_method)
                assert started.wait(5)
                if not protected:
                    writer.result(timeout=5)
            return result

        monkeypatch.setattr(service, "_snapshot", while_reclaiming)
        assert service.reclaim()["snapshot"]["entity_counts"]["methods"] == 0
        writer.result(timeout=5)
    with database.read() as connection:
        assert snapshot(connection)["entity_counts"]["methods"] == 1
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_s20_backup_verify_restore_and_reclaim(tmp_path: Path, monkeypatch) -> None:
    database = Database(tmp_path / "data" / "geospectrum.sqlite3")
    database.initialize()
    with database.write() as connection:
        connection.execute(
            (
                "INSERT INTO methods(name, description, work_type, status, created_at, "
                "updated_at) VALUES (?, '', 'spectral', 'active', ?, ?)"
            ),
            ("S20 fixture", "2026-01-01", "2026-01-01"),
        )
    service = MaintenanceService(database, tmp_path / "logs" / "runtime.jsonl")
    backup = service.backup(str(tmp_path / "backups"))
    assert backup["verification"]["integrity"] == "ok"
    assert service.verify_backup(backup["id"])["verification"]["integrity"] == "ok"
    assert service.restore_rehearsal(backup["id"])["status"] == "verified"
    assert_routine_maintenance_reads(database, service, backup["id"], monkeypatch)
    assert service.reclaim()["snapshot"]["entity_counts"]["methods"] == 1
    topics = service.help_topics()
    assert len(topics) >= 18
    covered_routes = {route for topic in topics for route in topic["related_routes"]}
    assert {
        "/workspace",
        "/methods",
        "/migration",
        "/spectrum-migration",
        "/result-migration",
        "/spectra",
        "/postprocessing",
        "/samples",
        "/acquisition",
        "/dispersion",
        "/sample-acquisition",
        "/evaporation-acquisition",
        "/evaporation-curves",
        "/prepared-import",
        "/hardware-acquisition",
        "/mercury-calibration",
        "/analysis",
        "/reports",
        "/maintenance",
        "/help",
        "/about",
        "/users",
    } <= covered_routes
    assert "/audit" not in covered_routes


def assert_routine_maintenance_reads(database, service, backup_id, monkeypatch):
    connect = database.connect

    def connect_without_full_checks():
        connection = connect()
        connection.set_authorizer(
            lambda action, name, *_: sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_PRAGMA and name in {"integrity_check", "foreign_key_check"}
            else sqlite3.SQLITE_OK
        )
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(database, "connect", connect_without_full_checks)
        status = service.status()
        assert status["database_path"] == str(database.path)
        assert status["database_bytes"] > 0 and status["wal_bytes"] >= 0
        assert status["integrity"] == "unchecked" and status["foreign_key_errors"] is None
        assert {operation["operation"] for operation in status["operations"]} == {"backup", "restore_rehearsal"}
        assert [backup["id"] for backup in status["backups"]] == [backup_id]

        def unexpected_status():
            raise AssertionError("listing backups must not load maintenance status")

        patch.setattr(service, "status", unexpected_status)
        assert service.list_backups() == status["backups"]


def test_relative_backup_directory_is_independent_of_working_directory(tmp_path: Path, monkeypatch) -> None:
    database = Database(tmp_path / "user-data" / "geospectrum.sqlite3")
    database.initialize()
    launch_dir = tmp_path / "launch"
    launch_dir.mkdir()
    monkeypatch.chdir(launch_dir)
    service = MaintenanceService(database, database.path.parent / "logs" / "runtime.jsonl")
    backup = service.backup("backups")
    assert Path(backup["backup_path"]).parent == database.path.parent / "backups"
    assert Path(backup["backup_path"]).is_absolute()
    assert not (launch_dir / "backups").exists()
    monkeypatch.chdir(tmp_path)
    assert service.verify_backup(backup["id"])["verification"]["integrity"] == "ok"
    assert service.restore_rehearsal(backup["id"])["status"] == "verified"


def test_backup_hash_rejects_byte_change_even_with_valid_sqlite_content(tmp_path, monkeypatch):
    database = Database(tmp_path / "geospectrum.sqlite3")
    database.initialize()
    service = MaintenanceService(database)
    sha256 = service._sha256

    def hash_backup(path):
        assert path != database.path
        return sha256(path)

    monkeypatch.setattr(service, "_sha256", hash_backup)
    backup = service.backup(str(tmp_path / "backups"))
    assert service.list_backups()[0]["source_sha256"] == ""
    path = Path(backup["backup_path"])
    payload = bytearray(path.read_bytes())
    payload[63] ^= 1  # SQLite user_version header byte, outside the logical checks.
    path.write_bytes(payload)
    assert service._verify_path(path)["integrity"] == "ok"
    for operation in (service.verify_backup, service.restore_rehearsal):
        with pytest.raises(MaintenanceError) as failure:
            operation(backup["id"])
        assert failure.value.code == "MAINTENANCE_BACKUP_VERIFY"
        assert failure.value.details == {"expected_sha256": backup["backup_sha256"], "actual_sha256": sha256(path)}


def test_s20_log_temp_cleanup_and_error_code_topics(tmp_path: Path) -> None:
    database = Database(tmp_path / "data" / "geospectrum.sqlite3")
    database.initialize()
    runtime_log = tmp_path / "logs" / "runtime.jsonl"
    runtime_log.parent.mkdir(parents=True)
    old_log = runtime_log.with_name("runtime.jsonl.20240101")
    recent_log = runtime_log.with_name("runtime.jsonl.20260816")
    old_log.write_text("old", encoding="utf-8")
    recent_log.write_text("recent", encoding="utf-8")
    temp_root = database.path.parent / "tmp"
    temp_root.mkdir()
    old_temp = temp_root / "old.tmp"
    recent_temp = temp_root / "recent.tmp"
    old_temp.write_text("old", encoding="utf-8")
    recent_temp.write_text("recent", encoding="utf-8")
    os.utime(old_log, (1, 1))
    os.utime(old_temp, (1, 1))

    service = MaintenanceService(database, runtime_log)
    assert service.cleanup_logs(30)["removed"] == [str(old_log)]
    assert service.cleanup_temp(7)["removed"] == [str(old_temp)]
    assert recent_log.exists()
    assert recent_temp.exists()
    assert service.help_topic_for_error("ANALYSIS_CURVE_NOT_FOUND")["topic"]["slug"] == "analysis"
    assert service.help_topic_for_error("MAINTENANCE_PERMISSION")["topic"]["slug"] == "maintenance"
    assert service.help_topic_for_error("unknown_stable_code")["topic"]["slug"] == "errors"
    assert service.help_topics("REPORT_FINAL_RESULTS_MISSING")[0]["slug"] == "reports"


def test_manual_refreshes_existing_database_without_changing_method_records(tmp_path: Path) -> None:
    database = Database(tmp_path / "geospectrum.sqlite3")
    database.initialize()
    with database.write() as connection:
        connection.execute("UPDATE help_topics SET body='旧版简短说明' WHERE slug='methods'")
        # An existing installation contains the longer articles from the prior
        # manual. A refresh must merge them without leaving duplicate entries.
        connection.execute(
            "INSERT INTO help_topics(slug,title,section,keywords_json,body,related_routes_json,updated_at,enabled) "
            "VALUES ('quality','旧独立质控主题','核心流程','[]','旧重复说明','[]','2026-01-01',1) "
            "ON CONFLICT(slug) DO UPDATE SET enabled=1"
        )
        connection.execute(
            "INSERT INTO methods(name, description, work_type, status, created_at, updated_at) "
            "VALUES ('用户现有方法', '保留操作条件', 'spectral', 'active', '2026-01-01', '2026-01-01')"
        )
        before = [tuple(row) for row in connection.execute("SELECT * FROM methods ORDER BY id")]
        migrations = [tuple(row) for row in connection.execute("SELECT * FROM schema_migrations ORDER BY version")]
    # Updating the executable must also update the manual in an already used database.
    database.initialize()
    service = MaintenanceService(database)
    assert "上方的“保存”" in service.help_topic("methods")["body"]
    assert service.help_topics()[0]["slug"] == "quickstart"
    assert service.help_topics("斜杠作用于队尾")[0]["slug"] == "samples"
    assert service.help_topics("不存在的中文主题词") == []
    assert service.help_topics("估计值")[0]["slug"] == "concentration"
    assert service.help_topics("全时数据")[0]["slug"] == "full-time-output"
    assert service.help_topics("备份方法库")[0]["slug"] == "methods"
    assert service.help_topics("SAMPLE_WORK_FILE_MISMATCH")[0]["slug"] == "files"
    assert service.help_topics("data_location_invalid")[0]["slug"] == "devices"
    assert service.help_topics("analysis_capture_saturated")[0]["slug"] == "concentration"
    assert not any(topic["slug"] == "quality" for topic in service.help_topics())
    assert service.help_topic("quality")["slug"] == "quality"
    assert service.help_topic("quality")["body"] == service.help_topic("analysis")["body"]
    assert service.help_topic_for_error("MERCURY_NOT_READY")["topic"]["body"] == service.help_topic("devices")["body"]
    assert service.help_topic_for_error("REPORT_FINAL_RESULTS_MISSING")["topic"]["slug"] == "reports"
    with database.read() as connection:
        assert [tuple(row) for row in connection.execute("SELECT * FROM methods ORDER BY id")] == before
        assert [tuple(row) for row in connection.execute("SELECT * FROM schema_migrations ORDER BY version")] == migrations
