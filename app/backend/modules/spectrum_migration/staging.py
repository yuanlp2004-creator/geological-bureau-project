"""Validate a private reader bundle, then persist it within a single write boundary."""
from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from ...db import Database, utc_now
from ...serialization import stable_json as _json
from ..legacy_migration import LegacyMigrationError
from .parsing import SpectrumParser
from .records import _run_dict

# The two tables share a band layout. Only an explicit stage needs its own
# durable copy of the ADC arrays while it waits for a later commit request.
BAND_COLUMNS = (
    "record_index, band_id, sample_no, sample_name, band_name, long_name, measure_time, real_ref_step, "
    "frame_count, ccds_per_frame, points_per_ccd, ccd_count, ccd_indices_json, layout_json, ignition_json, "
    "bad_frame_indices_json, mean_blob, burn_adcs_blob, dark_adcs_blob, mean_sha256, burn_sha256, "
    "dark_sha256, sampled_values_json, details_json"
)
_VALUES = ", ".join("?" for _ in BAND_COLUMNS.split(","))
_STAGE = f"INSERT INTO spectrum_migration_staging_records(run_id, {BAND_COLUMNS}) VALUES (?, {_VALUES})"
_SAVE = (
    f"INSERT INTO spectrum_bands(import_run_id, source_sha256, format, {BAND_COLUMNS}) "
    f"VALUES (?, ?, ?, {_VALUES})"
)


def copy_staged_bands(db, run_id: str, fingerprint: str, fmt: str, count: int) -> None:
    inserted = db.execute(
        f"INSERT INTO spectrum_bands(import_run_id, source_sha256, format, {BAND_COLUMNS}) "
        f"SELECT run_id, ?, ?, {BAND_COLUMNS} FROM spectrum_migration_staging_records "
        "WHERE run_id=? ORDER BY record_index",
        (fingerprint, fmt, run_id),
    )
    if inserted.rowcount != count:
        raise LegacyMigrationError("spectrum_stage_incomplete", "暂存记录数与迁移报告不一致，请重新暂存")


def finish_commit(db, run_id: str, fingerprint: str, actor: int, report: dict[str, Any], count: int) -> None:
    now = utc_now()
    committed = {
        **report, "phase": "committed", "already_committed": False, "imported": {"spectrum_bands": count},
        "checks": {**report["checks"], "source_unchanged": True, "atomic_commit": True, "idempotency_guarded": True},
    }
    db.execute(
        "UPDATE spectrum_migration_runs SET status='committed', report_json=?, "
        "error_code=NULL, error_message=NULL, updated_at=?, committed_at=? WHERE id=?",
        (_json(committed), now, now, run_id),
    )
    db.execute(
        "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
        "VALUES (?, 'spectrum_migration.commit', 'spectrum_migration', NULL, ?, ?)",
        (actor, _json({"run_id": run_id, "source_sha256": fingerprint, "record_count": count}), now),
    )


class SpectrumStaging:
    def __init__(self, database: Database):
        self.database = database
        self.parsing = SpectrumParser()

    def _stage_streaming(
        self,
        access: dict[str, Any],
        reader: dict[str, Any],
        source: dict[str, Any],
        fmt: str,
        actor_user_id: int,
        *,
        direct: bool,
        verify_source: Callable[[], None],
    ) -> dict[str, Any]:
        tables = self.parsing._tables(access)
        layout = self.parsing._layout(tables["LAYOUT"][0])
        ignition, present = self.parsing._ignition(tables)
        common = (
            layout["frame_count"], layout["ccds_per_frame"], layout["points_per_ccd"], layout["ccd_count"],
            _json(layout["ccd_indices"]), _json(layout), _json(ignition),
        )
        fingerprint = source["sha256"]
        count = len(tables["CCD_BAND"])
        public_records: list[dict[str, Any]] = []
        checks = self.parsing._checks(fmt)
        if access.get("_streaming_bundle"):
            checks["streaming_blobs"] = True
        summary = {
            "format": fmt, "record_count": count, "table_counts": {name: len(rows) for name, rows in tables.items()},
            "checks": checks, "issues": self.parsing._issues(fmt, present, count),
        }
        report = {**summary, "phase": "staged", "atomic_scope": "single_source_file", "already_committed": False}

        def bands(prefix, packed):
            for item in self.parsing._iter_records(tables, fmt, layout, ignition, packed=packed):
                public_records.append({key: value for key, value in item.items() if not key.endswith("_blob")})
                yield (
                    *prefix, item["record_index"], item["band_id"], item["sample_no"], item["sample_name"],
                    item["band_name"], item["long_name"], item["measure_time"], item["real_ref_step"], *common,
                    _json(item["bad_frame_indices"]), item["mean_blob"], item["burn_adcs_blob"], item["dark_adcs_blob"],
                    item["mean_sha256"], item["burn_sha256"], item["dark_sha256"], _json(item["sampled_values"]),
                    _json(item["details"]),
                )

        try:
            large_open = direct and source["size"] >= 32 * 1024 * 1024
            with self.database.write(background_checkpoint=large_open) as db:
                # Recheck under the write lock. A concurrent open may have
                # finished while this request was reading its private copy.
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT * FROM spectrum_migration_runs WHERE fingerprint=?", (fingerprint,)
                ).fetchone()
                if existing is not None and existing["status"] == "committed":
                    verify_source()
                    return {**_run_dict(existing, include_staging=not direct), "already_committed": True}
                run_id = existing["id"] if existing else str(uuid.uuid4())
                now = utc_now()
                db.execute(
                    "INSERT INTO spectrum_migration_runs(id, fingerprint, format, status, source_json, reader_json, "
                    "staging_json, report_json, created_by, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'staged', ?, ?, '{}', ?, ?, ?, ?) "
                    "ON CONFLICT(fingerprint) DO UPDATE SET format=excluded.format, status='staged', "
                    "source_json=excluded.source_json, reader_json=excluded.reader_json, report_json=excluded.report_json, "
                    "error_code=NULL, error_message=NULL, created_by=excluded.created_by, updated_at=excluded.updated_at, "
                    "committed_at=NULL",
                    (run_id, fingerprint, fmt, _json(source), _json(reader), _json(report), actor_user_id, now, now),
                )
                db.execute("DELETE FROM spectrum_migration_staging_records WHERE run_id=?", (run_id,))
                # For direct opens the private binary bundle is staging. Every
                # band is checked before insertion and none is visible until
                # the final source check and both audit entries have succeeded.
                # A user may already have staged this file via the migration
                # dialog. Preserve its durable staging contract in that case.
                durable = not direct or existing is not None
                pack = access.get("_blob_pack")
                with (Path(pack).open("rb", buffering=1024 * 1024) if pack else nullcontext()) as stream:
                    if durable:
                        inserted = db.executemany(_STAGE, bands((run_id,), stream))
                    else:
                        inserted = db.executemany(_SAVE, bands((run_id, fingerprint, fmt), stream))
                if inserted.rowcount != count:
                    raise LegacyMigrationError("spectrum_stage_incomplete", "实际写入的谱带数与文件记录数不一致")
                if direct and durable:
                    copy_staged_bands(db, run_id, fingerprint, fmt, count)
                verify_source()
                staging = {
                    **summary, "layout": layout, "ignition": ignition, "records": public_records,
                    "source_unchanged": True, "parser_version": "s08-spectrum-2",
                }
                db.execute("UPDATE spectrum_migration_runs SET staging_json=? WHERE id=?", (_json(staging), run_id))
                audit = {"run_id": run_id, "source_sha256": fingerprint, "format": fmt, "record_count": count}
                if checks.get("streaming_blobs"):
                    audit["streaming_blobs"] = True
                db.execute(
                    "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
                    "VALUES (?, 'spectrum_migration.stage', 'spectrum_migration', NULL, ?, ?)",
                    (actor_user_id, _json(audit), now),
                )
                if direct:
                    finish_commit(db, run_id, fingerprint, actor_user_id, report, count)
                row = db.execute("SELECT * FROM spectrum_migration_runs WHERE id=?", (run_id,)).fetchone()
                return {**_run_dict(row, include_staging=not direct), "already_committed": False}
        except LegacyMigrationError:
            raise
        except Exception as exc:
            if direct:
                raise LegacyMigrationError(
                    "spectrum_commit_failed", "谱文件提交失败，已完整回滚", details={"reason": str(exc)}
                ) from exc
            raise LegacyMigrationError(
                "spectrum_stage_failed", "谱文件分块暂存失败", details={"reason": str(exc)}
            ) from exc
