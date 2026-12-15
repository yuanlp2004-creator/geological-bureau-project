"""Read-only SpecDirect input, additive tables in the local simulator library only."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import io
import json
from pathlib import PurePosixPath
import struct
from zipfile import ZipFile

from backend.modules.devices.replay import CATALOG_SHA, catalog_hash
from backend.modules.result_migration import PARSER_VERSION, ResultMigrationService
from backend.modules.sample_queues import _resolve_sam


# Keep both original bytes and queryable observations. These tables are not
# migration runs, production queues or calibration data.
TABLES = {
    "sim_files": """sha TEXT PRIMARY KEY, format TEXT NOT NULL, archive_sha TEXT NOT NULL,
        origins_json TEXT NOT NULL, encoding TEXT NOT NULL, parser TEXT NOT NULL, raw BLOB NOT NULL""",
    "sim_results": """sha TEXT PRIMARY KEY REFERENCES sim_files, measured TEXT NOT NULL,
        method_id INTEGER, payload_json TEXT NOT NULL, matrix_sha TEXT NOT NULL, matrix BLOB NOT NULL""",
    "sim_values": """sha TEXT REFERENCES sim_results, line_index INTEGER, column_index INTEGER,
        sample_name TEXT, repeat_index INTEGER, element TEXT, wavelength_nm REAL,
        peak REAL, background REAL, result REAL, PRIMARY KEY(sha,line_index,column_index)""",
    "sim_queue_items": """sha TEXT REFERENCES sim_files, line INTEGER, original_name TEXT,
        sample_name TEXT, repeats INTEGER, normalized_standard INTEGER, PRIMARY KEY(sha,line)""",
    "sim_method_refs": """pdt TEXT REFERENCES sim_results, folder TEXT, method_id INTEGER,
        PRIMARY KEY(pdt,folder), FOREIGN KEY(folder,method_id) REFERENCES method_profiles(folder,method_id)""",
    "sim_result_pairs": """pdt TEXT PRIMARY KEY REFERENCES sim_results,
        dat TEXT UNIQUE NOT NULL REFERENCES sim_results""",
    "sim_queue_matches": """pdt TEXT REFERENCES sim_results, sam TEXT REFERENCES sim_files,
        PRIMARY KEY(pdt,sam)""",
    "sim_spectrum_matches": """pdt TEXT REFERENCES sim_results, source TEXT REFERENCES sources,
        PRIMARY KEY(pdt,source)""",
}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _members(package, expected_sha):
    raw = package.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("Unexpected field method archive")
    documents = {}
    with ZipFile(io.BytesIO(raw)) as archive:
        for entry in archive.infolist():
            fmt = PurePosixPath(entry.filename).suffix.lower()[1:]
            if fmt not in {"dat", "pdt", "sam"} or entry.is_dir():
                continue
            data = archive.read(entry)
            sha = hashlib.sha256(data).hexdigest()
            kind, _, origins = documents.setdefault(sha, (fmt, data, []))
            if kind != fmt:
                raise ValueError("Conflicting document types")
            origins.append(dict(path=entry.filename, zip_time=datetime(*entry.date_time).isoformat(),
                                bytes=entry.file_size, crc32=entry.CRC))
    if Counter(fmt for fmt, _, _ in documents.values()) != {"pdt": 74, "dat": 96, "sam": 15}:
        raise ValueError("Unexpected field result inventory")
    return documents


def _parse(documents, archive_sha):
    tables = {key: [] for key in TABLES}
    pdt, dat, queues = {}, {}, {}
    for sha, (fmt, raw, origins) in documents.items():
        if fmt == "sam":
            items, encoding = _resolve_sam(raw, None)
            queues[sha] = [(item["source_name"], item["repeats"]) for item in items]
            for item in items:
                tables["sim_queue_items"].append((sha, item["line"], item["source_name"], item["name"],
                                                   item["repeats"], int(item["normalized_standard"])))
        else:
            parsed = ResultMigrationService._parse(raw, fmt, {"sha256": sha})
            meta, blob = parsed["payload"], parsed["matrix_blob"]
            # Production method IDs are unrelated to instrument-local method IDs.
            meta.pop("method_target_id")
            meta.pop("method_match_status")
            (pdt if fmt == "pdt" else dat)[sha] = meta
            encoding = meta["encoding"]
            tables["sim_results"].append((sha, meta["measure_time"], meta["method_legacy_id"],
                                           _json(meta), meta["matrix_sha256"], blob))
            layout = struct.Struct("<ff" if fmt == "pdt" else "<f")
            if not raw.endswith(blob) or len(blob) != layout.size * meta["band_count"] * meta["line_count"]:
                raise ValueError("Matrix shape or source mismatch")
            for index, values in enumerate(layout.iter_unpack(blob)):
                i, j = divmod(index, meta["band_count"])
                line, sample = meta["lines"][i], meta["sample_rows"][j]
                cells = (*values, None) if fmt == "pdt" else (None, None, values[0])
                tables["sim_values"].append((sha, i, j, sample["name"], sample["repeat_index"],
                                              line["element"], line["wavelength_nm"], *cells))
        tables["sim_files"].append((sha, fmt, archive_sha, _json(origins), encoding,
                                    "s07-sam" if fmt == "sam" else PARSER_VERSION, raw))
    return tables, pdt, dat, queues


def _link(db, documents, tables, pdt, dat, queues):
    # A reused sample number alone is not evidence of a shared run.
    methods = set(db.execute("SELECT folder,method_id FROM method_profiles"))
    roots = {folder for folder, _ in methods}
    folders, stems = defaultdict(set), defaultdict(set)
    for sha, (_, _, origins) in documents.items():
        for origin in origins:
            path = PurePosixPath(origin["path"])
            folder = next((str(p) for p in path.parents if str(p) in roots), None)
            if folder:
                folders[sha].add(folder)
            stems[sha].add(str(path.with_suffix("")).casefold())
    spectra = defaultdict(set)
    for sha, paths, mid in db.execute(
            "SELECT sha,paths,json_extract(layout,'$.legacy_method_id') FROM sources WHERE format='cmt' AND records>0"):
        for path in json.loads(paths):
            stem = PurePosixPath(*PurePosixPath(path).parts[2:]).with_suffix("")
            spectra[mid, str(stem).casefold()].add(sha)
    for sha, meta in pdt.items():
        mid = meta["method_legacy_id"]
        for folder in folders[sha]:
            if (folder, mid) in methods:
                tables["sim_method_refs"].append((sha, folder, mid))
        for other, result in dat.items():
            if (folders[sha] & folders[other] and meta["measure_time_raw"] == result["measure_time_raw"]
                    and meta["sample_names"] == result["sample_names"]):
                tables["sim_result_pairs"].append((sha, other))
        queue = list(zip(meta["sample_names"], meta["sample_reps"]))
        for other, items in queues.items():
            if folders[sha] & folders[other] and items == queue:
                tables["sim_queue_matches"].append((sha, other))
        candidates = set().union(*(spectra[mid, stem] for stem in stems[sha]))
        # Both old formats store instrument wall time. S09 attaches a UTC marker without conversion.
        measured = datetime.fromisoformat(meta["measure_time"]).replace(tzinfo=None)
        for source in candidates:
            bands = db.execute("SELECT sample_name,measure_time FROM bands WHERE source=? ORDER BY ordinal",
                               (source,)).fetchall()
            if ([b[0] for b in bands] == [r["name"] for r in meta["sample_rows"]]
                    and max(datetime.fromisoformat(b[1]) for b in bands) <= measured):
                tables["sim_spectrum_matches"].append((sha, source))


def import_results(db, package, archive_sha):
    """Validate all input before the transaction. An existing import must match exactly."""
    docs = _members(package, archive_sha)
    tables, pdt, dat, queues = _parse(docs, archive_sha)
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1 or catalog_hash(db) != CATALOG_SHA:
            raise ValueError("Not the reviewed simulation database")
        _link(db, docs, tables, pdt, dat, queues)
        existing = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} & TABLES.keys()
        if existing and existing != TABLES.keys():
            raise ValueError("Incomplete prior result schema")
        for name, definition in TABLES.items():
            rows = tables[name]
            if not existing:
                db.execute(f"CREATE TABLE {name} ({definition})")
                if rows:
                    markers = ",".join("?" for _ in rows[0])
                    db.executemany(f"INSERT INTO {name} VALUES ({markers})", rows)
            # Every raw byte, matrix cell, queue item and association is read back.
            if Counter(db.execute(f"SELECT * FROM {name}")) != Counter(rows):
                raise ValueError(f"Simulation records differ: {name}")
        if db.execute("PRAGMA foreign_key_check").fetchone() or catalog_hash(db) != CATALOG_SHA:
            raise ValueError("Field library verification failed")
    return dict(action="verified" if existing else "imported", **{k: len(v) for k, v in tables.items()})
