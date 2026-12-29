"""Failure between on-disk publication and SQLite commit must be reversible."""
from contextlib import ExitStack, contextmanager
import hashlib
from pathlib import Path
import sqlite3

import pytest

from backend.config import AppConfig
from backend import file_exports
from backend.modules.reports import ReportError
from backend.printing import SystemPrinters
from backend.runtime import Runtime
from tests.test_s18_postprocessing import _fixture
from tests.test_s19_reports import _seed


@pytest.mark.parametrize("origin", ["report", "postprocessing"])
@pytest.mark.parametrize("strategy", ["overwrite", "suffix"])
@pytest.mark.parametrize("failure", ["audit", "commit", "close"])
def test_publication_matches_committed_registration(tmp_path, monkeypatch, origin, strategy, failure):
    folder = tmp_path / "exports"
    folder.mkdir()
    original = folder / "review.csv"
    original.write_bytes(b"previous file")
    params = {"format": "csv", "output_directory": str(folder), "filename": "review", "same_name_strategy": strategy}
    if origin == "report":
        database, run = _seed(tmp_path)
        service = Runtime(AppConfig(data_dir=tmp_path), database=database).reports_service()
        report = service.confirm(service.create({"analysis_run_ids": [run]})["id"])
        def export():
            return service.export(report["id"], params)
    else:
        database, service = _fixture(tmp_path)
        def export():
            return service.export({**params, "kind": "raw_intensity", "record_ids": ["raw:1"], "idempotency_key": "retry"})

    write = database.write
    @contextmanager
    def fail_commit():
        with write() as db:
            yield db
            if failure == "commit":
                raise sqlite3.OperationalError("commit failure")
        raise sqlite3.OperationalError("close after commit")

    with monkeypatch.context() as patch:
        if failure in {"commit", "close"}:
            patch.setattr(database, "write", fail_commit)
        else:
            with write() as db:
                db.execute(f"CREATE TRIGGER fail_output BEFORE INSERT ON audit_events WHEN NEW.action='{origin}.export' "
                           "BEGIN SELECT RAISE(ABORT, 'audit failure'); END")
        if failure == "close":
            receipt = export()
        else:
            with pytest.raises(sqlite3.Error, match=failure):
                export()
    if failure == "close":
        with database.read() as db:
            row, = db.execute(f"SELECT id,actual_path,content_sha256 FROM {origin}_exports").fetchall()
        assert tuple(row) == (receipt["id"], receipt["path"], receipt["content_sha256"])
        assert hashlib.sha256(Path(receipt["path"]).read_bytes()).hexdigest() == receipt["content_sha256"]
        if origin == "postprocessing":
            assert export() == receipt
        assert len(list(folder.iterdir())) == (1 if strategy == "overwrite" else 2)
        return
    assert list(folder.iterdir()) == [original]
    assert original.read_bytes() == b"previous file"
    with write() as db:
        assert db.execute(f"SELECT COUNT(*) FROM {origin}_exports").fetchone()[0] == 0
        db.execute("DROP TRIGGER IF EXISTS fail_output")
    receipt = export()
    assert Path(receipt["path"]).read_bytes().startswith(b"\xef\xbb\xbf")
    assert len(list(folder.iterdir())) == (1 if strategy == "overwrite" else 2)


def test_overwrite_recovers_latest_file_even_if_it_changed_before_publication(tmp_path, monkeypatch):
    target = tmp_path / "review.csv"
    target.write_bytes(b"old")
    replace = file_exports._replace_with_backup

    def concurrent_update(temporary, destination, backup):
        destination.write_bytes(b"concurrent")
        replace(temporary, destination, backup)

    monkeypatch.setattr(file_exports, "_replace_with_backup", concurrent_update)
    with pytest.raises(sqlite3.Error), ExitStack() as files:
        file_exports.publish_export(tmp_path, target.name, b"published", ".csv", "overwrite", transaction=files)
        assert target.read_bytes() == b"published"
        raise sqlite3.OperationalError("commit failure")
    assert target.read_bytes() == b"concurrent"
    assert list(tmp_path.iterdir()) == [target]


def test_concurrent_edit_after_publication_is_preserved_along_with_backup(tmp_path):
    target = tmp_path / "review.csv"
    target.write_bytes(b"old")
    with pytest.raises(OSError, match="export-previous-"), ExitStack() as files:
        file_exports.publish_export(tmp_path, target.name, b"published", ".csv", "overwrite", transaction=files)
        target.write_bytes(b"concurrent")
        raise sqlite3.OperationalError("commit failure")
    original, = tmp_path.glob(".export-previous-*")
    assert original.read_bytes() == b"old"
    assert target.read_bytes() == b"concurrent"


def test_unverifiable_commit_keeps_both_versions(tmp_path):
    database, _ = _fixture(tmp_path)
    target = tmp_path / "review.csv"
    target.write_bytes(b"old")

    class Offline:
        @contextmanager
        def write(self):
            with database.write() as db:
                yield db
                raise sqlite3.OperationalError("commit failure")

        def read(self):
            raise sqlite3.OperationalError("disk unavailable")

    with pytest.raises(file_exports.ExportCommitUncertain, match="export-previous-"):
        with file_exports.export_transaction(Offline(), lambda db: False) as (files, _):
            file_exports.publish_export(tmp_path, target.name, b"published", ".csv", "overwrite", transaction=files)
    original, = tmp_path.glob(".export-previous-*")
    assert original.read_bytes() == b"old"
    assert target.read_bytes() == b"published"


def test_report_print_registration_failure_explains_already_queued(tmp_path, monkeypatch):
    database, run = _seed(tmp_path)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).reports_service()
    report = service.confirm(service.create({"analysis_run_ids": [run]})["id"])
    calls = []
    monkeypatch.setattr(SystemPrinters, "printers", lambda self: [{"name": "mock"}])
    monkeypatch.setattr(SystemPrinters, "dispatch_pdf", lambda self, *args: calls.append(args))
    with database.write() as db:
        db.execute("CREATE TRIGGER fail_print BEFORE INSERT ON audit_events WHEN NEW.action='report.print' "
                   "BEGIN SELECT RAISE(ABORT, 'audit failure'); END")
    with pytest.raises(ReportError) as failure:
        service.export(report["id"], {"format": "print", "printer_name": "mock"})
    assert failure.value.code == "report_print_record_failed"
    assert len(calls) == 1
    with database.read() as db:
        assert db.execute("SELECT count(*) FROM audit_events WHERE action='report.print.prepare'").fetchone()[0] == 1
