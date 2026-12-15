import hashlib
import sqlite3
import struct

import pytest

from tools import simulation_results as results
from tools.simulation_results import _members
from tools.build_simulation_library import SCHEMA


def documents():
    # One source sample, two actual exposures and a zero-repeat placeholder.
    common = struct.pack("<dhh11s", 45000.25, 1, 1, b"\x02D1")
    pdt = b"p\n" + struct.pack("<i", 7) + common + struct.pack("<h5sfhh4f", 2, b"\x02Au", 267, 5, 3,
                                                                  300, 25, 200, 10)
    dat = b"d\n" + common + struct.pack("<5shf", b"\x02Au", 3, 1.25)
    return {k: (fmt, raw, [{"path": "lab/data/run." + fmt}]) for k, fmt, raw in (
        ("p", "pdt", pdt), ("d", "dat", dat), ("q", "sam", b"D1\t2\r\n"),
        ("empty", "sam", b"D1\t2\r\n\t0\r\n"))}


@pytest.fixture
def library(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA)
    db.execute("INSERT INTO method_profiles VALUES ('lab',7,'Au','sha','{}','{}')")
    db.commit()
    monkeypatch.setattr(results, "CATALOG_SHA", results.catalog_hash(db))
    monkeypatch.setattr(results, "_members", lambda *_: documents())
    yield db
    db.close()


def test_simulation_import_is_lossless_scoped_and_idempotent(library):
    assert results.import_results(library, None, "sha")["action"] == "imported"
    assert results.import_results(library, None, "sha")["action"] == "verified"
    query = library.execute
    assert query("SELECT repeat_index,peak,background FROM sim_values WHERE sha='p' ORDER BY column_index").fetchall() == [
        (1, 300, 25), (2, 200, 10)]
    assert query("SELECT result FROM sim_values WHERE sha='d'").fetchone() == (1.25,)
    assert query("SELECT * FROM sim_result_pairs").fetchall() == [("p", "d")]
    assert query("SELECT * FROM sim_queue_matches").fetchall() == [("p", "q")]
    assert query("SELECT sample_name,repeats FROM sim_queue_items WHERE line=2").fetchone() == ("", 0)
    assert query("SELECT * FROM sim_method_refs").fetchone() == ("p", "lab", 7)
    library.execute("UPDATE sim_values SET peak=0 WHERE sha='p'")
    library.commit()
    with pytest.raises(ValueError, match="sim_values"):
        results.import_results(library, None, "sha")


def test_wrong_package_and_failed_write_do_not_publish(library, tmp_path):
    bad = tmp_path / "test.zip"
    bad.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="Unexpected field"):
        # No archive is opened if the package digest does not match.
        _members(bad, hashlib.sha256(b"expected").hexdigest())
    library.set_authorizer(lambda op, name, *_: sqlite3.SQLITE_DENY
                           if op == sqlite3.SQLITE_INSERT and name == "sim_values" else sqlite3.SQLITE_OK)
    with pytest.raises(sqlite3.DatabaseError):
        results.import_results(library, None, "sha")
    library.set_authorizer(None)
    assert not library.execute("SELECT 1 FROM sqlite_master WHERE name GLOB 'sim_*'").fetchall()
    assert results.catalog_hash(library) == results.CATALOG_SHA
