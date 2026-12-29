"""GeoSpectrum method archives. Restoring never publishes a version or selects a method."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from ...audit import existing_actor_id, record_event
from ...db import Database, utc_now
from ...serialization import stable_json
from .catalog import OpticalCatalog
from .errors import MethodDomainError
from .legacy_values import legacy_payload
from .lines import MAX_LINE_COUNT
from .repository import ArchivedCalibrations
from .service import MethodService
from .values import NAME_MAX_GB18030_BYTES, method_name_key, validate_method_name


_FORMAT = "geospectrum-method-v1"
_MAX_BYTES = 64 * 1024**2


def _digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")).hexdigest()


def _check_size(size: int) -> None:
    if size > _MAX_BYTES:
        raise MethodDomainError("method_file_size", "方法文件超过 64 MiB，请分开导出方法")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _references(payload):
    conditions = payload["conditions"]
    yield conditions, "ccd_layout_id"
    yield conditions, "dispersion_calibration_id"
    # A saved but incomplete draft can have missing or invalid turn settings.
    turns = conditions.get("angle_exposures")
    for turn in turns if isinstance(turns, list) else []:
        if isinstance(turn, dict) and turn.get("dispersion_calibration_id") is not None:
            yield turn, "dispersion_calibration_id"


def _optical_key(row):
    # Numeric IDs and creation dates are local. Compare names and the actual geometry or coefficients.
    if row is None:
        return None
    return _digest({key: json.loads(row[key]) if key.endswith("_json") else row[key]
                    for key in row.keys() if key not in {"id", "created_at", "ccd_layout_id"}})


def _check_names(methods):
    names = {}
    for entry in methods:
        name = entry["name"]
        key = method_name_key(name)
        if key in names:
            raise MethodDomainError(
                "method_file_name_conflict", f"方法“{names[key]}”与“{name}”重名，请先在原库中改名",
                status_code=409, details={"names": [names[key], name]},
            )
        names[key] = name


def _entry(db, method, *, exporting=False):
    catalog = OpticalCatalog(db)
    versions = []
    for row in db.execute("SELECT version,state,payload_json FROM method_versions WHERE method_id=? ORDER BY version",
                          (method["id"],)):
        payload = legacy_payload(json.loads(row["payload_json"]), db, method["id"])
        # Preserve the calibrated values and embedded evidence, never a live link into another database.
        payload.pop("daily_calibration", None)
        if "legacy_migration" in payload:
            payload["legacy_migration"].pop("run_id", None)
        keys, layout_id = [], None
        for item, field in _references(payload):
            reference = item.get(field, "default")
            if field == "ccd_layout_id":
                layout = catalog.layout(reference)
                layout_id = layout["id"] if layout else None
                keys.append(_optical_key(layout))
            else:
                calibration = catalog.calibration(reference)
                keys.append(_optical_key(calibration) if calibration and calibration["ccd_layout_id"] == layout_id else None)
            if exporting and (keys[-1] is None or type(reference) not in (str, int)):
                label = "CCD 布局" if field == "ccd_layout_id" else "色散校准"
                raise MethodDomainError(
                    "method_file_optics", f"方法“{method['name']}”版本 {row['version']} 的{label}“{reference}”缺失或不匹配，无法导出",
                    status_code=409, details={"method_id": method["id"], "version": row["version"],
                                              "field": field, "reference": reference},
                )
        versions.append({"version": row["version"], "state": row["state"], "payload": payload, "optics": keys})
    return {**{key: method[key] for key in ("name", "description", "work_type", "status", "current_version")},
            "versions": versions}


def export_method_file(database: Database, method_id: int | None, actor: int) -> bytes:
    with database.read() as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT * FROM methods WHERE status!='deleted' AND (? IS NULL OR id=?) ORDER BY id",
                          (method_id, method_id))
        methods = []
        size = 0
        for row in rows:
            try:
                entry = _entry(db, row, exporting=True)
                if not entry["versions"]:
                    raise ValueError
                size += len(stable_json(entry).encode("utf-8"))
            except MethodDomainError:
                raise
            except (KeyError, TypeError, AttributeError, ValueError, ArithmeticError, RecursionError) as exc:
                raise MethodDomainError("method_file_source", f"方法“{row['name']}”版本数据无效，无法导出") from exc
            _check_size(size)
            methods.append(entry)
    if not methods:
        raise MethodDomainError("method_not_found", "没有可导出的方法", status_code=404)
    _check_names(methods)
    scope = "library" if method_id is None else "method"
    archive = {"format": _FORMAT, "scope": scope, "methods": methods}
    try:
        archive["sha256"] = _digest(archive)
    except ValueError as exc:
        raise MethodDomainError("method_file_source", "方法参数包含无效数值，无法导出") from exc
    data = stable_json(archive).encode("utf-8")
    _check_size(len(data))
    with database.write() as db:
        record_event(db, existing_actor_id(db, actor), "method.work_file.export", "method", method_id,
                     {"scope": scope, "count": len(methods), "sha256": archive["sha256"]})
    return data


def _read_archive(path: Path):
    with path.open("rb") as stream:
        _check_size(stream.seek(0, 2))
        stream.seek(0)
        data = stream.read(_MAX_BYTES + 1)
    _check_size(len(data))
    archive = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
    if (not isinstance(archive, dict) or archive.get("format") != _FORMAT
            or set(archive) != {"format", "scope", "methods", "sha256"}
            or archive["scope"] not in {"method", "library"}):
        raise ValueError
    digest = archive.pop("sha256")
    if digest != _digest(archive):
        raise MethodDomainError("method_file_checksum", "方法文件内容校验失败，请使用完整的原文件")
    methods = archive["methods"]
    if not isinstance(methods, list) or not methods or archive["scope"] == "method" and len(methods) != 1:
        raise ValueError
    _check_names(methods)
    return methods, digest


def _bind_optics(db, payload, keys):
    refs = list(_references(payload))
    if not isinstance(keys, list) or len(refs) != len(keys):
        raise ValueError
    catalog = OpticalCatalog(db)
    layout_id = None
    for (item, field), key in zip(refs, keys):
        ref = item.get(field, "default")
        if type(ref) not in (str, int):
            raise ValueError
        layout = field == "ccd_layout_id"
        row = catalog.layout(ref) if layout else catalog.calibration(ref)
        if row is None or _optical_key(row) != key or not layout and row["ccd_layout_id"] != layout_id:
            choices = catalog.layouts() if layout else db.execute(
                "SELECT * FROM dispersion_calibrations WHERE ccd_layout_id=? AND enabled=1", (layout_id,))
            row = next((option for option in choices if _optical_key(option) == key), None)
            if row is None:
                raise MethodDomainError("method_file_optics", "目标库缺少匹配的 CCD 布局或色散校准，未导入任何方法",
                                        status_code=409)
            item[field] = row["id"]
        if layout:
            layout_id = row["id"]


def _names(original, digest):
    # Earlier MTD imports could append a disambiguation string beyond today's 20-byte name limit.
    if len(original.encode("gb18030")) <= NAME_MAX_GB18030_BYTES:
        yield original
    for index in range(1, 10001):
        suffix = "~" + digest[:6] + (f"-{index}" if index > 1 else "")
        stem = original[:NAME_MAX_GB18030_BYTES]
        while len(stem.encode("gb18030")) + len(suffix) > NAME_MAX_GB18030_BYTES:
            stem = stem[:-1]
        yield stem + suffix
    raise MethodDomainError("method_file_name_conflict", "无法为重名方法分配副本名称")


def _restore(db, service, entry, actor, now, names):
    name, versions = entry["name"], entry["versions"]
    if (set(entry) != {"name", "description", "work_type", "status", "current_version", "versions"}
            or not isinstance(name, str) or not name or name.strip() != name or not isinstance(entry["description"], str)
            or not isinstance(entry["work_type"], str) or not entry["work_type"].strip()
            or entry["current_version"] is not None and type(entry["current_version"]) is not int
            or entry["status"] not in {"active", "paused"} or not isinstance(versions, list) or not versions):
        raise ValueError
    digest = _digest(entry)
    original = db.execute("SELECT * FROM methods WHERE name=? AND status!='deleted'", (name,)).fetchone()
    original_digest = _digest(_entry(db, original)) if original else None
    if original_digest == digest:
        return original["id"], False
    drafts = []
    published = None
    for index, version in enumerate(versions, 1):
        if (set(version) != {"version", "state", "payload", "optics"} or type(version["version"]) is not int
                or version["version"] != index or version["state"] not in {"draft", "published"}):
            raise ValueError
        if version["state"] == "published":
            published = index
        payload = version["payload"]
        provenance = payload.get("legacy_migration", {})
        if (not isinstance(payload["conditions"], dict) or not isinstance(payload.get("lines", []), list)
                or any(not isinstance(line, dict) for line in payload.get("lines", []))
                or len(payload.get("lines", [])) > MAX_LINE_COUNT or "daily_calibration" in payload
                or not isinstance(provenance, dict) or "run_id" in provenance
                or not isinstance(provenance.get("source_sha256", ""), str)):
            raise ValueError
        _bind_optics(db, payload, version["optics"])
        canonical, errors = service._validate_payload(payload, db)
        service._check_archived_calibrations(db, -1, canonical["conditions"])
        drafts.append((index, stable_json(canonical), stable_json(errors)))
    if entry["current_version"] != published:
        raise ValueError
    if original and _digest(entry) == original_digest:
        return original["id"], False

    # Reopening an imported archive reuses its unchanged drafts, including a prior conflict copy.
    for candidate in _names(name, digest):
        if method_name_key(candidate) not in names:
            break
        row = db.execute("SELECT * FROM methods WHERE name=?", (candidate,)).fetchone()
        if not row:
            continue
        if (row["current_version"] is None and row["name"] == candidate
                and all(row[k] == entry[k] for k in ("status", "description", "work_type"))):
            saved = db.execute("SELECT version,payload_json FROM method_versions WHERE method_id=? ORDER BY version",
                               (row["id"],))
            if [tuple(v) for v in saved] == [(i, data) for i, data, _ in drafts]:
                return row["id"], False
    method_id = db.execute(
        "INSERT INTO methods(name,description,work_type,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        (validate_method_name(candidate), entry["description"], entry["work_type"], entry["status"], now, now),
    ).lastrowid
    names.add(method_name_key(candidate))
    db.executemany(
        "INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at,created_by) "
        "VALUES (?,?,'draft',?,?,?,?)", [(method_id, i, data, errors, now, actor) for i, data, errors in drafts])
    return method_id, True


def open_method_file(database: Database, path: Path, actor: int | None, *,
                     archived_calibrations: ArchivedCalibrations | None = None) -> dict:
    try:
        methods, digest = _read_archive(path)
        service = MethodService(database, archived_calibrations=archived_calibrations)
        with database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            user = existing_actor_id(db, actor)
            now = utc_now()
            names = {method_name_key(row[0]) for row in db.execute("SELECT name FROM methods")}
            restored = [_restore(db, service, entry, user, now, names) for entry in methods]
            ids = [method_id for method_id, _ in restored]
            created = sum(new for _, new in restored)
            if len(set(ids)) != len(ids):
                raise ValueError
            result = {"method_ids": ids, "reused": not created, "created_count": created}
            record_event(db, user, "method.work_file.open", "method", ids[0] if len(ids) == 1 else None,
                         {**result, "sha256": digest})
        if created:
            result["warning"] = f"已恢复 {created} 个方法为草稿，重名时保留副本。请核对后保存。"
        return result
    except MethodDomainError:
        raise
    except OSError as exc:
        raise MethodDomainError("method_file_read", "无法读取方法文件，请检查路径和读取权限") from exc
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError, IndexError, RecursionError) as exc:
        raise MethodDomainError("method_file_invalid", "方法文件损坏、内容不完整或版本不受支持") from exc
