"""CMT staging and first-open integrity, without a Jet installation or an instrument."""
from __future__ import annotations

import base64
import copy
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from backend.db import Database
from backend.modules.legacy_migration import LegacyMigrationError
from backend.modules.spectrum_migration import SpectrumMigrationService
from backend.modules.spectrum_migration.parsing import SpectrumParser
from backend.modules.spectrum_migration.reader import _read_tables
from tests.test_s08_spectrum_migration import payload


def pack(folder: Path):
    tables = payload("cmt")["tables"]
    second = copy.deepcopy(tables["CCD_BAND"][0])
    del second["BandId"]
    second["SampName"] = "二号"
    tables["CCD_BAND"].append(second)
    data = bytearray()
    rows = []
    # The real reader can encounter ADC data before LAYOUT.
    for name in ("CCD_BAND", "LAYOUT", "MTD_BURN"):
        for index, values in enumerate(tables[name]):
            for value in values.values():
                if isinstance(value, dict) and value.get("kind") == "blob":
                    value.update(kind="blob_slice", offset=len(data))
                    data.extend(base64.b64decode(value.pop("base64")))
            rows.append({"table": name, "row_index": index, "values": values})
    (folder / "blobs.bin").write_bytes(data)
    counts = {name: len(items) for name, items in tables.items()}
    return {"format_version": 3, "table_counts": counts, "rows_file": "rows.jsonl"}, rows


def load(folder, manifest, rows):
    (folder / "rows.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return {
        "tables": _read_tables(folder, manifest), "_blob_pack": str((folder / "blobs.bin").resolve()),
        "_streaming_bundle": str(folder),
    }


@pytest.fixture
def migration(tmp_path):
    database = Database(tmp_path / "isolated.db")
    database.initialize()
    source = tmp_path / "测[1].CMT"
    source.write_bytes(b"original")
    return SpectrumMigrationService(database), source


@pytest.mark.parametrize("error", ["offset", "negative", "overflow", "truncated", "extra", "order", "rows", "escape"])
def test_invalid_pack_is_rejected_before_import(tmp_path, error):
    manifest, rows = pack(tmp_path)
    burn = rows[1]["values"]["BurnAdcs"]
    data = tmp_path / "blobs.bin"
    if error == "offset":
        burn["offset"] -= 1
    elif error == "negative":
        burn["byte_length"] = -1
    elif error == "overflow":
        burn["byte_length"] = 2**80
    elif error == "truncated":
        data.write_bytes(data.read_bytes()[:-1])
    elif error == "extra":
        data.write_bytes(data.read_bytes() + b"\0")
    elif error == "order":
        rows[1]["row_index"] = 0
    elif error == "rows":
        manifest["table_counts"]["CCD_BAND"] += 1
    else:
        manifest["rows_file"] = "../outside.jsonl"
    with pytest.raises(LegacyMigrationError) as exc:
        load(tmp_path, manifest, rows)
    assert exc.value.code == "legacy_reader_output_invalid"


def test_packed_and_separate_stage_have_identical_data_and_audit(migration, tmp_path, monkeypatch):
    first, source = migration
    access = load(tmp_path, *pack(tmp_path))
    other = Database(tmp_path / "separate.db")
    other.initialize()
    separate = SpectrumMigrationService(other)
    for service in [first, separate]:
        monkeypatch.setattr(service.reader, "read", lambda *_: (access, {}))
    run = first.open_file(str(source), None)
    original = first.get(run["id"])
    staged = separate.stage(str(source), None)
    committed = separate.commit(staged["id"], None)
    assert original["staging"] == committed["staging"]
    assert original["report"] == committed["report"]
    records = original["staging"]["records"]
    assert [r["band_id"] for r in records] == [7, 2]
    assert records[1]["sample_name"] == "二号"
    assert records[1]["bad_frame_indices"] == [{"phase": "burn", "index": 1, "legacy_value": 2}]
    with first.database.read() as direct, other.read() as explicit:
        for db in [direct, explicit]:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert [r[0] for r in db.execute("SELECT action FROM audit_events WHERE action LIKE 'spectrum_migration.%' "
                                            "ORDER BY id")] == ["spectrum_migration.stage", "spectrum_migration.commit"]
        assert not direct.execute("SELECT 1 FROM spectrum_migration_staging_records").fetchone()
        assert explicit.execute("SELECT COUNT(*) FROM spectrum_migration_staging_records").fetchone()[0] == 2
        def bands(db):
            return [{k: row[k] for k in row.keys() if k != "import_run_id"}
                    for row in db.execute("SELECT * FROM spectrum_bands ORDER BY record_index")]
        assert bands(direct) == bands(explicit)


@pytest.mark.parametrize("error", ["last_blob", "changed_same_size_mtime", "last_insert"])
def test_cmt_late_failure_rolls_back_bands_run_and_audit(migration, tmp_path, monkeypatch, error):
    service, source = migration
    access = load(tmp_path, *pack(tmp_path))
    if error == "last_blob":
        access["tables"]["CCD_BAND"][1]["DarkAdcs"]["sha256"] = "0" * 64
    elif error == "last_insert":
        with service.database.write() as db:
            db.execute("CREATE TRIGGER fail_late BEFORE INSERT ON spectrum_bands WHEN new.record_index=1 "
                       "BEGIN SELECT raise(ABORT, 'late failure'); END")

    def read(*_):
        if error == "changed_same_size_mtime":
            stat = source.stat()
            source.write_bytes(b"modified")
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        return access, {}

    monkeypatch.setattr(service.reader, "read", read)
    with pytest.raises(LegacyMigrationError) as exc:
        service.open_file(str(source), None)
    assert exc.value.code == {
        "last_blob": "spectrum_blob_hash_mismatch", "changed_same_size_mtime": "spectrum_source_changed",
        "last_insert": "spectrum_commit_failed",
    }[error]
    with service.database.read() as db:
        for table in ["spectrum_bands", "spectrum_migration_runs", "spectrum_migration_staging_records"]:
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert not db.execute("SELECT 1 FROM audit_events WHERE action LIKE 'spectrum_migration.%'").fetchone()


def test_simultaneous_first_opens_reuse_only_the_committed_run(migration, monkeypatch):
    service, source = migration
    barrier = Barrier(2)

    def read(*_):
        barrier.wait(timeout=10)
        return payload("cmt"), {}

    monkeypatch.setattr(service.reader, "read", read)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: service.open_file(str(source), None), range(2)))
    assert sorted(row["already_committed"] for row in results) == [False, True]
    assert results[0]["id"] == results[1]["id"]
    with service.database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM spectrum_bands").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='spectrum_migration.commit'").fetchone()[0] == 1


def test_direct_open_respects_pending_explicit_stage(migration, monkeypatch):
    service, source = migration
    monkeypatch.setattr(service.reader, "read", lambda *_: (payload("cmt"), {}))
    staged = service.stage(str(source), None)
    direct = service.open_file(str(source), None)
    assert direct["id"] == staged["id"] and direct["status"] == "committed"
    assert service.commit(staged["id"], None)["already_committed"]
    with service.database.read() as db:
        assert db.execute("SELECT burn_adcs_blob FROM spectrum_migration_staging_records").fetchone()[0] == (
            db.execute("SELECT burn_adcs_blob FROM spectrum_bands").fetchone()[0]
        )


def test_explicit_commit_rejects_missing_staged_row(migration, monkeypatch):
    service, source = migration
    monkeypatch.setattr(service.reader, "read", lambda *_: (payload("cmt"), {}))
    staged = service.stage(str(source), None)
    with service.database.write() as db:
        db.execute("DELETE FROM spectrum_migration_staging_records WHERE run_id=?", (staged["id"],))
    with pytest.raises(LegacyMigrationError) as exc:
        service.commit(staged["id"], None)
    assert exc.value.code == "spectrum_stage_incomplete"
    assert service.get(staged["id"])["status"] == "failed"


def test_layout_must_have_a_row_and_empty_band_table_is_still_valid():
    sample = payload("cmt")
    sample["tables"]["CCD_BAND"].clear()
    assert SpectrumParser._normalize(sample, "cmt")["issues"][0]["code"] == "spectrum_no_records"
    sample["tables"]["LAYOUT"].clear()
    with pytest.raises(LegacyMigrationError) as exc:
        SpectrumParser._normalize(sample, "cmt")
    assert exc.value.code == "spectrum_layout_invalid"


def test_large_open_is_visible_and_backed_up_before_checkpoint(migration, monkeypatch):
    import sqlite3
    from threading import Event
    from backend import db as storage

    service, source = migration
    with source.open("wb") as stream:
        stream.truncate(32 * 1024 * 1024)
    monkeypatch.setattr(service.reader, "read", lambda *_: (payload("cmt"), {}))
    entered, release, closed = Event(), Event(), Event()
    checkpoint = storage._checkpoint_and_close

    def held(connection):
        entered.set()
        release.wait(10)
        try:
            checkpoint(connection)
        finally:
            closed.set()

    monkeypatch.setattr(storage, "_checkpoint_and_close", held)
    try:
        run = service.open_file(str(source), None)
        assert entered.wait(3)
        assert service.open_file(str(source), None)["already_committed"]
        with service.database.read() as db, sqlite3.connect(":memory:") as backup:
            db.backup(backup)
            assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert backup.execute("SELECT status FROM spectrum_migration_runs").fetchone()[0] == "committed"
            original = db.execute("SELECT burn_adcs_blob FROM spectrum_bands").fetchone()[0]
            assert original and backup.execute("SELECT burn_adcs_blob FROM spectrum_bands").fetchone()[0] == original
    finally:
        release.set()
    assert closed.wait(5)
    assert service.get(run["id"])["status"] == "committed"
