"""Build a separate, local, read-only replay database from the 2026-12-12 field archive."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import zlib
from zipfile import ZipFile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from backend.modules.devices.replay import CATALOG_SHA, LIBRARY, catalog_hash, unpack
from tools.simulation_results import import_results
from backend.modules.legacy_migration.sources import _source_snapshot
from backend.modules.legacy_migration.reader import LegacyAccessReader
from backend.modules.spectrum_migration.parsing import SpectrumParser
from backend.modules.spectrum_migration.reader import SpectrumAccessReader

ROOT = APP.parent / "SpecFile"
ARCHIVE = "真实数据/2026-12-12-现场谱图"
METHODS_SHA = "e05c45ab4b167fc009d298580880c327b7955bad7cf9c1a8603fa4b82efbd685"
SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    sha TEXT PRIMARY KEY, format TEXT NOT NULL, paths TEXT NOT NULL, size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL, layout TEXT NOT NULL, ignition TEXT NOT NULL, records INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bands (
    source TEXT NOT NULL REFERENCES sources(sha), ordinal INTEGER NOT NULL, band_id INTEGER NOT NULL,
    sample_no INTEGER, sample_name TEXT NOT NULL, band_name TEXT NOT NULL, long_name TEXT,
    measure_time TEXT, real_ref_step REAL, bad TEXT NOT NULL, burn_sha TEXT, dark_sha TEXT,
    burn BLOB, dark BLOB, PRIMARY KEY(source,ordinal)
);
CREATE TABLE IF NOT EXISTS method_profiles (
    folder TEXT, method_id INTEGER, name TEXT NOT NULL, sha TEXT NOT NULL,
    layout TEXT NOT NULL, ignition TEXT NOT NULL, PRIMARY KEY(folder,method_id)
);
CREATE TABLE IF NOT EXISTS matches (
    source TEXT REFERENCES sources(sha), folder TEXT, method_id INTEGER,
    FOREIGN KEY(folder,method_id) REFERENCES method_profiles(folder,method_id),
    PRIMARY KEY(source,folder)
);
PRAGMA user_version=1;
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def inventory():
    entries = {}
    with (ROOT / "文件来源清单.csv").open(encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            path = Path(row["SpecFile路径"])
            if path.is_relative_to(ARCHIVE):
                sha = row["SHA256"].lower()
                entry = entries.setdefault(sha, (int(row["大小（字节）"]), []))
                if entry[0] != int(row["大小（字节）"]) or path.suffix.lower() not in (".wdt", ".cmt"):
                    raise ValueError(path)
                entry[1].append(path.as_posix())
    if len(entries) != 332 or sum(len(paths) for size, paths in entries.values()) != 379:
        raise ValueError("Unexpected archive inventory")
    return entries


def pack(raw):
    if raw is None:
        return None
    # Byte shuffle the little-endian ADC samples for lossless compression.
    return zlib.compress(raw[::2] + raw[1::2], level=2)


def extract(item):
    sha, (size, paths) = item
    path = ROOT / paths[0]
    before = _source_snapshot(path)
    if before["sha256"] != sha or before["size"] != size:
        raise ValueError(f"Source no longer matches inventory: {sha}")
    fmt = path.suffix[1:].lower()
    access, _ = SpectrumAccessReader().read(path, before)
    try:
        parsed = SpectrumParser._normalize(access, fmt)
    finally:
        bundle = Path(access["_streaming_bundle"]).resolve()
        if bundle.parent == Path(tempfile.gettempdir()).resolve() and bundle.name.startswith("geospectrum-s08-"):
            shutil.rmtree(bundle)
    if before != _source_snapshot(path):
        raise ValueError(f"Changed during read: {sha}")
    rows = [(sha, r["record_index"], r["band_id"], r["sample_no"], r["sample_name"], r["band_name"],
             r["long_name"], r["measure_time"], r["real_ref_step"], encode(r["bad_frame_indices"]),
             r["burn_sha256"], r["dark_sha256"], pack(r["burn_adcs_blob"]), pack(r["dark_adcs_blob"]))
            for r in parsed["_records"]]
    return (sha, fmt, encode(paths), size, before["mtime_ns"], encode(parsed["layout"]),
            encode(parsed["ignition"]), len(rows)), rows


def populate(db, entries):
    db.executescript("PRAGMA foreign_keys=ON;" + SCHEMA)
    done = {r[0] for r in db.execute("SELECT sha FROM sources")}
    todo = [(k, v) for k, v in sorted(entries.items()) if k not in done]
    # Bound the number of outstanding blobs. Only the main thread writes SQLite.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for offset in range(0, len(todo), 8):
            batch = todo[offset:offset + 8]
            futures = [pool.submit(extract, item) for item in batch]
            for (sha, _), future in zip(batch, futures):
                try:
                    source, bands = future.result()
                except Exception as exc:
                    print("FAILED", sha, type(exc).__name__, str(exc)[:250], flush=True)
                    continue
                with db:
                    db.execute("INSERT INTO sources VALUES (?,?,?,?,?,?,?,?)", source)
                    db.executemany("INSERT INTO bands VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", bands)
                done.add(sha)
            print(f"{len(done)} / {len(entries)}", flush=True)
    if done != set(entries):
        raise ValueError("Incomplete staging database, cannot publish")


def link_methods(db, package):
    """A method number is local to a given instrument and may have been reused."""
    if hashlib.sha256(package.read_bytes()).hexdigest() != METHODS_SHA:
        raise ValueError("Unexpected field method archive")
    profiles = {}
    with ZipFile(package) as archive, tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "DIRECT.MTD"
        for info in archive.infolist():
            if not info.filename.lower().endswith("/direct.mtd"):
                continue
            folder = Path(info.filename).parent.as_posix()
            path.write_bytes(archive.read(info))
            snapshot = _source_snapshot(path)
            data, _ = LegacyAccessReader()._read_access(path, snapshot)
            def by_id(table):
                return {SpectrumParser._number(row["MtdId"], integer=True): row for row in data["tables"][table]}
            burns, layouts = by_id("MTD_BURN"), by_id("MTD_WSTC")
            for mid, row in by_id("MTD_PRIM").items():
                layout = SpectrumParser._layout(layouts[mid])
                ignition, _ = SpectrumParser._ignition({"LAYOUT": [burns[mid]]})
                profiles[folder, mid] = (row["MtdName"], snapshot["sha256"], layout, ignition)
    with db:
        db.execute("DELETE FROM matches")
        db.execute("DELETE FROM method_profiles")
        for (folder, mid), (name, sha, layout, ignition) in profiles.items():
            db.execute("INSERT INTO method_profiles VALUES (?,?,?,?,?,?)",
                       (folder, mid, name, sha, encode(layout), encode(ignition)))
        for sha, paths, layout, ignition in db.execute("SELECT sha, paths, layout, ignition FROM sources WHERE format='cmt'"):
            layout = json.loads(layout)
            mid = layout["legacy_method_id"]
            for path in json.loads(paths):
                # Use the closest installation, never a similarly named sibling.
                folders = [p.as_posix() for p in Path(path).relative_to(ARCHIVE).parents]
                folder = next((p for p in folders if any(key[0] == p for key in profiles)), None)
                profile = profiles.get((folder, mid))
                if not profile:
                    continue
                keys = ("frame_count", "ccds_per_frame", "points_per_ccd", "point_width", "blob_evidence")
                if profile[3] == json.loads(ignition) and all(layout[k] == profile[2][k] for k in keys):
                    db.execute("INSERT OR IGNORE INTO matches VALUES (?,?,?)", (sha, folder, mid))


def verify(db, entries):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchall():
        raise ValueError("SQLite integrity check failed")
    if catalog_hash(db) != CATALOG_SHA or db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("Field library contents do not match the reviewed catalog")
    sources = db.execute("SELECT sha, layout, ignition, records FROM sources").fetchall()
    if set(entries) != {row[0] for row in sources}:
        raise ValueError("Source coverage mismatch")
    total = frames = marked = empty = 0
    for sha, layout, ignition, count in sources:
        size, paths = entries[sha]
        for path in paths:
            snapshot = _source_snapshot(ROOT / path)
            if snapshot["sha256"] != sha or snapshot["size"] != size:
                raise ValueError(f"Source mismatch: {sha}")
        geometry, cfg = json.loads(layout), json.loads(ignition)
        if (geometry["ccd_indices"] != list(range(6)) or geometry["points_per_ccd"] != 2048
                or geometry["frame_count"] != 3 or geometry["ccds_per_frame"] != 2):
            raise ValueError(f"Unexpected layout: {sha}")
        n = 0
        for burn, dark, bh, dh, bad in db.execute(
                "SELECT burn,dark,burn_sha,dark_sha,bad FROM bands WHERE source=?", (sha,)):
            unpack(burn, cfg["burn_count"], bh)
            unpack(dark, cfg["dark_count"], dh)
            frames += cfg["burn_count"] + cfg["dark_count"]
            marked += bool(json.loads(bad))
            n += 1
        if n != count:
            raise ValueError(f"Missing bands: {sha}")
        empty += n == 0
        total += n
    print(encode(dict(sources=len(sources), empty=empty, bands=total, marked=marked, frames=frames,
                      catalog_sha256=CATALOG_SHA, integrity="ok")))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", action="store_true")
    parser.add_argument("--methods", type=Path)
    parser.add_argument("--results", type=Path, help="Append or verify the field PDT, DAT and SAM archive")
    args = parser.parse_args()
    if args.stage and args.results:
        parser.error("Publish or verify the library before adding results")
    target = Path(os.environ["LOCALAPPDATA"]) / "cn.geospectrum.desktop" / LIBRARY
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_suffix(".partial")
    entries = inventory()
    if target.exists():
        mode = "rw" if args.results else "ro"
        db = sqlite3.connect(target.as_uri() + "?mode=" + mode, uri=True)
        try:
            verify(db, entries)
            if args.results:
                print(encode(import_results(db, args.results, METHODS_SHA)))
        finally:
            db.close()
        return
    if args.results and not args.methods:
        parser.error("Supply --methods for a new library")
    db = sqlite3.connect(staging)
    try:
        populate(db, entries)
        if args.methods:
            link_methods(db, args.methods)
        if args.stage:
            return
        verify(db, entries)
        if args.results:
            print(encode(import_results(db, args.results, METHODS_SHA)))
    finally:
        db.close()
    staging.rename(target)
    print(target)


if __name__ == "__main__":
    main()
