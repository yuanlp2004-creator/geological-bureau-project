"""Read one coherent, six-channel exposure from the optional local field library."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import struct
import unicodedata
import zlib

from .values import DeviceError

LIBRARY = Path("simulator/field-v1.sqlite3")
LINE = struct.Struct("<2048H")
FRAME = 6 * LINE.size
CATALOG_SHA = "a7c0a4184771d88756ade249e1c8a757837b75d5d1257e14aab28c622ec65edd"


def catalog_hash(db):
    """Pin selection metadata and uncompressed frame hashes, independent of SQLite page layout."""
    digest = hashlib.sha256()
    for sql in (
        "SELECT sha,format,paths,size,layout,ignition,records FROM sources ORDER BY sha",
        "SELECT * FROM method_profiles ORDER BY folder,method_id",
        "SELECT * FROM matches ORDER BY source,folder",
        "SELECT source,ordinal,band_id,sample_no,sample_name,band_name,long_name,measure_time,"
        "real_ref_step,bad,burn_sha,dark_sha FROM bands ORDER BY source,ordinal",
    ):
        for row in db.execute(sql):
            digest.update(json.dumps(tuple(row), separators=(",", ":"), allow_nan=False).encode())
            digest.update(b"\n")
    return digest.hexdigest()


def unpack(blob, count, digest):
    length = count * FRAME
    stream = zlib.decompressobj()
    shuffled = stream.decompress(blob, length + 1)
    if len(shuffled) != length or not stream.eof or stream.unused_data:
        raise ValueError("Invalid frame dimensions")
    raw = bytearray(length)
    raw[::2], raw[1::2] = shuffled[:length // 2], shuffled[length // 2:]
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Invalid field data checksum")
    return bytes(raw)


def _key(value):
    return unicodedata.normalize("NFKC", value or "").strip().casefold()


def _kind(name):
    if re.fullmatch(r"s\d+", name):
        return "standard"
    if re.match(r"d[\da-z]", name):
        return "control"
    return "normal"


@dataclass(frozen=True)
class Request:
    kind: str
    name: str = ""
    method: str = ""
    geometry: dict | None = None
    indices: tuple = ()
    pre: float | None = None
    burn: float | None = None
    dark: float | None = None
    burn_count: int = 0
    dark_count: int = 0
    specimen: int = 0


def _endpoints(geometry, indices):
    if not geometry or len(geometry.get("ws_cof", ())) < 3:
        return ()
    a, b, c = geometry["ws_cof"][:3]
    gaps = geometry.get("gap_points", ())
    result = []
    for index in indices:
        start = index * 2048 + sum(gaps[:index])
        for step in (start, start + 2047):
            disc = b*b - 4*a*(c - step)
            if disc < 0 or (not a and not b):
                return ()
            result.append((math.sqrt(disc) - b) / (2*a) if a else (step - c) / b)
    return tuple(result)


@dataclass(frozen=True)
class Source:
    sha: str
    role: str
    methods: frozenset
    labels: frozenset
    layout: dict
    ignition: dict
    bands: tuple


@lru_cache(maxsize=2)
def _catalog(path, stamp):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != 1 or catalog_hash(db) != CATALOG_SHA:
            raise ValueError("Unexpected field library")
        bands, methods = {}, {}
        for sha, name in db.execute("SELECT source,name FROM matches JOIN method_profiles USING(folder,method_id)"):
            methods.setdefault(sha, set()).add(_key(name))
        for sha, ordinal, sample, band, long_name in db.execute(
                "SELECT source,ordinal,sample_name,band_name,long_name FROM bands WHERE bad='[]' ORDER BY source,ordinal"):
            bands.setdefault(sha, []).append((ordinal, _key(sample), _key(band), _key(long_name)))
        result = []
        for sha, fmt, paths, layout, ignition in db.execute(
                "SELECT sha,format,paths,layout,ignition FROM sources WHERE records>0 ORDER BY sha"):
            labels = frozenset(_key(Path(p).stem) for p in json.loads(paths))
            role = "sample" if fmt == "cmt" else (
                "alignment" if any("hg" in label or "汞" in label for label in labels) else "dispersion")
            result.append(Source(sha, role, frozenset(methods.get(sha, ())), labels, json.loads(layout),
                                 json.loads(ignition), tuple(bands.get(sha, ()))))
        return tuple(result)


def _distance(target, source):
    if not target:
        return 0
    return round(sum(abs(a - b) for a, b in zip(target, source)) / len(target), 3) if source else math.inf


def choose(catalog, request, seed, slot):
    name, method = _key(request.name), _key(request.method)
    role = request.kind if request.kind in ("dispersion", "alignment") else "sample"
    if role == "dispersion" and (name.startswith("hg") or "汞" in name or any(
            name in s.labels and s.role == "alignment" for s in catalog)):
        role = "alignment"
    kind = "standard" if request.kind == "standard" else _kind(name)
    indices = request.indices or tuple(range(6))
    target = _endpoints(request.geometry, indices)
    candidates = []
    for source in catalog:
        if source.role != role:
            continue
        cfg = source.ignition
        diff = _distance(target, _endpoints(source.layout, indices)) if target else 0
        # Preserve the detector coverage before optimizing timing within a band.
        # The WDTs have no calibration. Never infer wavelengths from motor degrees.
        timing = sum(abs(math.log(value / cfg[key])) for value, key in (
            (request.burn, "burn_cyc"), (request.dark, "dark_cyc"),
            (request.burn_count, "burn_count"), (request.dark_count, "dark_count")) if value)
        if request.pre is not None:
            timing += abs(request.pre - cfg["pre_burn"]) / cfg["burn_cyc"]
        method_match = bool(method and method in source.methods)
        for ordinal, sample, band, long_name in source.bands:
            exact = bool(name and (name in (sample, band, long_name) or
                                   (role != "sample" and name in source.labels)))
            same_kind = role != "sample" or _kind(sample) == kind
            rank = (not exact, not method_match, diff, not same_kind, round(timing, 6))
            candidates.append((rank, source, ordinal))
    if not candidates:
        raise ValueError("No playable field sample")
    best = min(row[0] for row in candidates)
    pool = [(s, i) for score, s, i in candidates if score == best]
    # A repeat walks the real replicates. Stable across process restarts.
    offset = zlib.crc32(name.encode()) + request.specimen * 7 + seed + slot
    source, ordinal = pool[offset % len(pool)]
    return source, ordinal, {
        "sample_match": not best[0], "method_match": not best[1],
        "band_error_nm": best[2] if target and math.isfinite(best[2]) else None,
        "timing_match": best[4] == 0 if request.burn else None, "candidate_count": len(pool),
    }


@dataclass(frozen=True)
class Replay:
    source: Source
    ordinal: int
    match: dict
    request: Request
    burn: bytes
    dark: bytes

    def line(self, phase, index, channel):
        return LINE.unpack_from(self.dark if phase == "dark" else self.burn, index * FRAME + channel * LINE.size)


def select_replay(directory: Path, request: Request, seed: int, slot: int):
    path = (directory / LIBRARY).resolve()
    try:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None  # Portable installations retain the bundled model.
        catalog = _catalog(path, (stat.st_size, stat.st_mtime_ns))
        source, ordinal, match = choose(catalog, request, seed, slot)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            burn, dark, bh, dh = db.execute(
                "SELECT burn,dark,burn_sha,dark_sha FROM bands WHERE source=? AND ordinal=?",
                (source.sha, ordinal)).fetchone()
        return Replay(source, ordinal, match, request,
                      unpack(burn, source.ignition["burn_count"], bh),
                      unpack(dark, source.ignition["dark_count"], dh))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, zlib.error) as exc:
        raise DeviceError("simulation_library_invalid", "本机模拟谱图库校验失败，请检查模拟库文件") from exc
