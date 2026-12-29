from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
import struct
import sys
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from backend.runtime import Runtime
from backend.config import AppConfig
from backend.db import Database, utc_now
from backend.modules.postprocessing import PostProcessingError, PostProcessingService


def _fixture(tmp_path: Path) -> tuple[Database, PostProcessingService]:
    database = Database(tmp_path / "app.sqlite3")
    database.initialize()
    with database.write() as db:
        now = utc_now()
        db.execute(
            (
                "INSERT INTO ccd_layouts(name,frame_count,ccds_per_frame,points_per_ccd,point_wid"
                "th,gap_points_json,ccd_indices_json,wavelength_min,wavelength_max,allow_drift_um"
                ",created_at) VALUES ('tiny',1,1,3,1,'[]','[0,1]',1,2,1,?)"
            ),
            (now,),
        )
        db.execute(
            (
                "INSERT INTO spectrum_migration_runs(id,fingerprint,format,status,source_json,rea"
                "der_json,staging_json,report_json,created_at,updated_at) VALUES "
                "('s18-run','s18-source','edt','committed','{}','{}','{}','{}',?,?)"
            ),
            (now, now),
        )
        values = [
            value for frame in range(3) for value in (frame + 1, frame + 2, frame + 3, frame + 4, frame + 5, frame + 6)
        ]
        blob = struct.pack("<18H", *values)
        db.execute(
            (
                "INSERT INTO spectrum_bands(import_run_id,source_sha256,record_index,format,sampl"
                "e_name,band_name,measure_time,frame_count,ccds_per_frame,points_per_ccd,ccd_coun"
                "t,ccd_indices_json,layout_json,ignition_json,bad_frame_indices_json,mean_blob,bu"
                "rn_adcs_blob,dark_adcs_blob,sampled_values_json,details_json) VALUES "
                "('s18-run','source-sha',0,'edt','S18 sample','band','2026-08-14T08:00:00+08:00',"
                "3,1,3,2,'[0,1]','{\"ccd_indices\":[0,1]}','{\"burn_count\":3,\"dark_count\":0}','[]',N"
                "ULL,?,NULL,'{}','{}')"
            ),
            (blob,),
        )
    return database, Runtime(AppConfig(data_dir=database.path.parent), database=database).postprocessing_service()


def _seed_method_curve(database: Database, *, legacy_modified_at: str | None = None, unit: str = "", value_scale: float = 1) -> tuple[int, int, int]:
    with database.write() as db:
        now = utc_now()
        method_id = int(
            db.execute(
                (
                    "INSERT INTO methods(name,description,work_type,status,created_at,updated_at) "
                    "VALUES ('S18 exact','', 'analysis','active',?,?)"
                ),
                (now, now),
            ).lastrowid
        )
        method_payload = {
            "conditions": {},
            "lines": [
                {
                    "id": "L1",
                    "line_type": "analysis",
                    "element": "Cu",
                    "wavelength_nm": 324.754,
                    "enabled": True,
                    "internal_standard_mode": "none",
                    "standard_points": [],
                }
            ],
        }
        if legacy_modified_at:
            method_payload['legacy_migration'] = {'modified_at': legacy_modified_at}
        if unit:
            method_payload['lines'][0]['unit'] = unit
        method_version_id = int(
            db.execute(
                "INSERT INTO method_versions(method_id,version,state,payload_json,created_at) VALUES (?,1,'published',?,?)",
                (method_id, json.dumps(method_payload), now),
            ).lastrowid
        )
        run_id = int(
            db.execute(
                (
                    "INSERT INTO analysis_runs(name,status,method_id,method_version_id,method_version"
                    ",calculation_profile,intervention_timeout_seconds,input_snapshot_json,input_sha2"
                    "56,result_sha256,created_at,updated_at,completed_at) VALUES "
                    "('curve','completed',?,?,1,'legacy_2_0_2',300,'{}','input','result',?,?,?)"
                ),
                (method_id, method_version_id, now, now, now),
            ).lastrowid
        )
        qc_id = int(
            db.execute(
                (
                    "INSERT INTO analysis_qc_snapshots(run_id,sequence,groups_json,publishable,result"
                    "_sha256,created_at) VALUES (?,1,'[]',1,'qc',?)"
                ),
                (run_id, now),
            ).lastrowid
        )
        adjustment_id = int(
            db.execute(
                (
                    "INSERT INTO analysis_curve_adjustment_sets(run_id,line_id,qc_snapshot_id,sequenc"
                    "e,fit_mode,coordinate_type,points_json,workspace_sha256,created_at) VALUES "
                    "(?,'L1',?,1,'linear','normal','[]','workspace',?)"
                ),
                (run_id, qc_id, now),
            ).lastrowid
        )
        fit = {
            "kind": "polynomial",
            "coefficients": [0.0, 2.0 / value_scale, 0.0, 0.0],
            "x": [1.0, 2.0, 3.0, 4.0],
            "y": [value / value_scale for value in [2.0, 4.0, 6.0, 8.0]],
        }
        curve_id = int(
            db.execute(
                (
                    "INSERT INTO analysis_curve_snapshots(run_id,line_id,qc_snapshot_id,adjustment_se"
                    "t_id,sequence,fit_mode,coordinate_type,points_json,fit_json,diagnostics_json,cha"
                    "rt_json,publishable,result_sha256,created_at) VALUES "
                    "(?,'L1',?,?,1,'linear','normal','[]',?,'{}','[]',1,'curve-sha',?)"
                ),
                (run_id, qc_id, adjustment_id, json.dumps(fit), now),
            ).lastrowid
        )
    return method_id, method_version_id, curve_id


def test_interval_boundaries_keep_exact_adc_and_source_metadata(tmp_path: Path) -> None:
    database, service = _fixture(tmp_path)
    result = service.interval("raw:1", ccd=1, start_frame=2, end_frame=3)
    assert result["frames"][0]["adc"] == [5, 6, 7]
    assert result["mean"]["values"] == [5.5, 6.5, 7.5]
    assert result["source_sha256"] == "source-sha"
    assert result["measure_time"] == "2026-08-14T08:00:00+08:00"
    with pytest.raises(PostProcessingError, match="曝光区间"):
        service.interval("raw:1", start_frame=0, end_frame=2)
    with database.read() as db:
        assert tuple(db.execute("SELECT source_sha256, measure_time FROM spectrum_bands WHERE id=1").fetchone()) == (
            "source-sha",
            "2026-08-14T08:00:00+08:00",
        )


def test_cmt_full_interval_is_listed_and_exported_without_resampling(tmp_path: Path) -> None:
    database, service = _fixture(tmp_path)
    with database.write() as db:
        source = db.execute("SELECT * FROM spectrum_bands WHERE id=1").fetchone()
        columns = [key for key in source.keys() if key != "id"]
        values = [source[key] for key in columns]
        values[columns.index("format")] = "cmt"
        values[columns.index("source_sha256")] = "cmt-source-sha"
        values[columns.index("record_index")] = 1
        placeholders = ",".join("?" for _ in columns)
        db.execute(f"INSERT INTO spectrum_bands({','.join(columns)}) VALUES ({placeholders})", values)
    records = service.edt_records()
    assert any(record["id"] == "raw:2" and record["format"] == "cmt" for record in records)
    interval = service.interval("raw:2", ccd=0, start_frame=1, end_frame=2)
    assert interval["frames"][0]["adc"] == [1, 2, 3]
    assert interval["mean"]["values"] == [1.5, 2.5, 3.5]
    assert interval["source_sha256"] == "cmt-source-sha"


def test_conversion_is_idempotent_and_preserves_source(tmp_path: Path) -> None:
    database, service = _fixture(tmp_path)
    payload = {
        "record_ids": ["raw:1"],
        "start_frame": 1,
        "end_frame": 2,
        "target_ccd_layout_id": 2,
        "target_ccd_indices": [0, 1],
    }
    first = service.convert_edt(payload)
    second = service.convert_edt(payload)
    assert first["id"] == second["id"]
    assert first["sample_ids"] == second["sample_ids"]
    with database.read() as db:
        source = db.execute(
            "SELECT source_sha256, measure_time, burn_adcs_blob FROM spectrum_bands WHERE id=1"
        ).fetchone()
        assert source["source_sha256"] == "source-sha"
        assert source["measure_time"] == "2026-08-14T08:00:00+08:00"
        bands = db.execute(
            (
                "SELECT ccd_index, burn_frames_blob, mean_blob, burn_frame_count FROM "
                "acquisition_sample_bands WHERE sample_id=? ORDER BY ccd_index"
            ),
            (first["sample_ids"][0],),
        ).fetchall()
        assert bytes(bands[0]["burn_frames_blob"]) == struct.pack("<6H", 1, 2, 3, 2, 3, 4)
        assert bytes(bands[1]["burn_frames_blob"]) == struct.pack("<6H", 4, 5, 6, 5, 6, 7)
        assert [band["burn_frame_count"] for band in bands] == [2, 2]


def test_conversion_maps_non_leading_ccd_by_source_index(tmp_path: Path) -> None:
    database, service = _fixture(tmp_path)
    result = service.convert_edt(
        {
            "record_ids": ["raw:1"],
            "start_frame": 1,
            "end_frame": 2,
            "target_ccd_layout_id": 2,
            "target_ccd_indices": [1],
        }
    )
    with database.read() as db:
        band = db.execute(
            "SELECT burn_frames_blob FROM acquisition_sample_bands WHERE sample_id=? AND ccd_index=1",
            (result["sample_ids"][0],),
        ).fetchone()
    assert bytes(band["burn_frames_blob"]) == struct.pack("<6H", 4, 5, 6, 5, 6, 7)


def test_conversion_audit_failure_rolls_back_all_created_records(tmp_path: Path) -> None:
    database, service = _fixture(tmp_path)
    payload = {
        "record_ids": ["raw:1"],
        "start_frame": 1,
        "end_frame": 2,
        "target_ccd_layout_id": 2,
        "target_ccd_indices": [0, 1],
    }
    with database.write() as db:
        db.execute(
            (
                "CREATE TRIGGER reject_conversion_audit BEFORE INSERT ON audit_events WHEN "
                "NEW.action='postprocessing.edt.convert' BEGIN SELECT RAISE(ABORT, 'injected "
                "conversion audit failure'); END"
            )
        )
    with database.read() as db:
        before = list(db.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="injected conversion audit failure"):
        service.convert_edt(payload)
    with database.read() as db:
        assert list(db.iterdump()) == before
    with database.write() as db:
        db.execute("DROP TRIGGER reject_conversion_audit")
    assert service.convert_edt(payload)["status"] == "converted"
    with database.read() as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_conversion_second_band_failure_rolls_back_without_nested_writes(tmp_path, monkeypatch):
    from contextlib import contextmanager

    database, service = _fixture(tmp_path)
    with database.write() as db:
        db.execute(
            (
                "CREATE TRIGGER reject_second_band BEFORE INSERT ON acquisition_sample_bands "
                "WHEN NEW.ccd_index=1 BEGIN SELECT RAISE(ABORT, 'second band failed'); END"
            )
        )
    with database.read() as db:
        before = list(db.iterdump())
    real_write = database.write
    writes = []
    active = False

    @contextmanager
    def guarded_write():
        nonlocal active
        assert not active, "nested Database.write would deadlock"
        active = True
        writes.append("write")
        try:
            with real_write() as connection:
                yield connection
        finally:
            active = False

    monkeypatch.setattr(database, "write", guarded_write)
    payload = {"record_ids": ["raw:1"], "target_ccd_layout_id": 2, "target_ccd_indices": [0, 1]}
    with pytest.raises(sqlite3.IntegrityError, match="second band failed"):
        service.convert_edt(payload)
    assert writes == ["write"]
    with database.read() as db:
        assert list(db.iterdump()) == before
    with real_write() as db:
        db.execute("DROP TRIGGER reject_second_band")
    result = service.convert_edt(payload)
    assert writes == ["write", "write"]
    assert service.convert_edt(payload)["id"] == result["id"]
    with database.read() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_export_replace_failure_keeps_existing_file_and_cleans_temporary(tmp_path: Path, monkeypatch) -> None:
    from backend import file_exports

    database, service = _fixture(tmp_path)
    output = tmp_path / "exports"
    output.mkdir()
    target = output / "matrix.csv"
    target.write_bytes(b"preserved existing export")
    payload = {
        "record_ids": ["raw:1"],
        "kind": "processed_intensity",
        "format": "csv",
        "output_directory": str(output),
        "filename": "matrix",
        "same_name_strategy": "overwrite",
    }
    with database.read() as db:
        before = list(db.iterdump())

    def reject_replace(*args):
        raise PermissionError("injected replace failure")

    with monkeypatch.context() as patch:
        patch.setattr(file_exports, "_replace_with_backup", reject_replace)
        with pytest.raises(PermissionError, match="injected replace failure"):
            service.export(payload)
    assert target.read_bytes() == b"preserved existing export"
    assert list(output.iterdir()) == [target]
    with database.read() as db:
        assert list(db.iterdump()) == before
    service.export(payload)
    assert target.read_bytes().startswith(b"\xef\xbb\xbf")


@pytest.mark.parametrize("kind", ["raw_intensity", "processed_intensity"])
def test_legacy_intensity_export_uses_physical_ccd_indices(tmp_path, kind):
    database, service = _fixture(tmp_path)
    with database.write() as db:
        db.execute("""UPDATE spectrum_bands SET ccd_indices_json='[0,2]',layout_json='{"ccd_indices":[0,2]}'""")
        db.execute("UPDATE ccd_layouts SET ccd_indices_json='[0,2]' WHERE id=2")
    converted = service.convert_edt({
        "record_ids": ["raw:1"], "start_frame": 1, "end_frame": 3,
        "target_ccd_layout_id": 2, "target_ccd_indices": [0, 2],
    })
    sample = f"sample:{converted['sample_ids'][0]}"
    result = service.export({"record_ids": ["raw:1", sample], "kind": kind, "format": "csv", "output_directory": str(tmp_path)})
    with Path(result["path"]).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == ["source_id", "source_sha256", "measure_time", "ccd", "frame_index", "point_index", "value"]
        exported = list(reader)
    rows = [row for row in exported if row["source_id"] == "raw:1"]
    linked = [row for row in exported if row["source_id"] == sample]
    assert len(rows) == len(linked) == (18 if kind == "raw_intensity" else 6)
    assert [(row["ccd"], row["point_index"], row["value"]) for row in rows] == [
        (row["ccd"], row["point_index"], row["value"]) for row in linked
    ]
    assert {row["ccd"] for row in rows} == {"0", "2"}
    assert rows[3]["ccd"] == "2" and rows[3]["point_index"] == "0"
    if kind == "raw_intensity":
        assert result["report"]["frame_index_base"] == {"raw:1": 1, sample: 0}
        assert all(int(raw["frame_index"]) == int(new["frame_index"]) + 1 for raw, new in zip(rows, linked))
        assert rows[3]["frame_index"] == "1" and rows[3]["value"] == "4"
        assert rows[-1]["frame_index"] == "3" and rows[-1]["value"] == "8"
    else:
        assert rows[3]["frame_index"] == "mean" and float(rows[3]["value"]) == 5


def test_export_formats_have_stable_columns_and_atomic_same_name(tmp_path: Path) -> None:
    _, service = _fixture(tmp_path)
    csv_export = service.export(
        {
            "record_ids": ["raw:1"],
            "kind": "processed_intensity",
            "format": "csv",
            "output_directory": str(tmp_path),
            "filename": "matrix",
            "same_name_strategy": "suffix",
        }
    )
    txt_export = service.export(
        {
            "record_ids": ["raw:1"],
            "kind": "processed_intensity",
            "format": "txt",
            "output_directory": str(tmp_path),
            "filename": "matrix",
            "same_name_strategy": "suffix",
        }
    )
    excel_export = service.export(
        {
            "record_ids": ["raw:1"],
            "kind": "processed_intensity",
            "format": "excel",
            "output_directory": str(tmp_path),
            "filename": "matrix",
            "same_name_strategy": "suffix",
        }
    )
    assert Path(csv_export["path"]).read_bytes().startswith(b"\xef\xbb\xbf")
    assert Path(txt_export["path"]).read_bytes().startswith(b"\xef\xbb\xbf")
    assert Path(excel_export["path"]).read_bytes().startswith(b"<?xml")
    with Path(csv_export["path"]).open(encoding="utf-8-sig", newline="") as stream:
        assert next(csv.reader(stream)) == [
            "source_id",
            "source_sha256",
            "measure_time",
            "ccd",
            "frame_index",
            "point_index",
            "value",
        ]
    assert Path(csv_export["path"]).name == "matrix.csv"
    assert Path(txt_export["path"]).name == "matrix.txt"
    assert Path(excel_export["path"]).name == "matrix.xls"


@pytest.mark.parametrize("strategy", ["error", "suffix", "overwrite"])
def test_export_again_applies_same_name_strategy_to_modified_output(tmp_path: Path, strategy: str) -> None:
    _, service = _fixture(tmp_path)
    payload = dict(record_ids=["raw:1"], kind="raw_intensity", format="csv",
                   output_directory=str(tmp_path / "exports"), filename="matrix", same_name_strategy=strategy)
    first = service.export(payload)
    original = Path(first["path"])
    content = original.read_bytes()
    original.write_bytes(b"edited by operator")

    if strategy == "error":
        with pytest.raises(PostProcessingError) as error:
            service.export(payload)
        assert error.value.code == "postprocessing_export_exists"
        assert service.exports() == [first]
    else:
        second = service.export(payload)
        assert second["id"] != first["id"]
        assert second["input_sha256"] != first["input_sha256"]
        assert second["content_sha256"] == first["content_sha256"]
        assert Path(second["path"]).read_bytes() == content
        assert Path(second["path"]).name == ("matrix (2).csv" if strategy == "suffix" else "matrix.csv")
        assert {row["id"] for row in service.exports()} == {first["id"], second["id"]}
    assert original.read_bytes() == (content if strategy == "overwrite" else b"edited by operator")


def test_export_after_deletion_creates_a_new_record(tmp_path: Path) -> None:
    _, service = _fixture(tmp_path)
    payload = dict(record_ids=["raw:1"], kind="raw_intensity", format="csv",
                   output_directory=str(tmp_path / "exports"), same_name_strategy="error")
    first = service.export(payload)
    Path(first["path"]).unlink()
    second = service.export(payload)
    assert second["path"] == first["path"]
    assert second["id"] != first["id"]
    assert Path(second["path"]).is_file()
    assert len(service.exports()) == 2


def test_export_explicit_key_replays_receipt_without_writing_or_hashing_again(tmp_path: Path, monkeypatch) -> None:
    from backend.modules.postprocessing import exporting
    from backend.schemas.postprocessing import PostProcessingExportRequest

    _, service = _fixture(tmp_path)
    payload = PostProcessingExportRequest(record_ids=["raw:1"], kind="raw_intensity", format="csv",
        output_directory=str(tmp_path / "exports"), idempotency_key="retry-1").model_dump()
    original_sha = exporting._sha
    content_hashes = []

    def counted_sha(value):
        if isinstance(value, bytes):
            content_hashes.append(value)
        return original_sha(value)

    monkeypatch.setattr(exporting, "_sha", counted_sha)
    first = service.export(payload)
    output = Path(first["path"])
    output.write_bytes(b"edited after export")
    assert service.export(payload) == first
    assert output.read_bytes() == b"edited after export"
    output.unlink()
    assert service.export(payload) == first
    assert len(content_hashes) == 1
    assert not list(output.parent.iterdir())
    assert service.exports() == [first]
    with pytest.raises(PostProcessingError) as error:
        service.export(payload | {"filename": "another-name"})
    assert error.value.code == "postprocessing_export_key_conflict"


def test_recalculation_blocks_exact_method_mismatch_without_mutating_result(tmp_path: Path) -> None:
    database, service = _fixture(tmp_path)
    _, method_version_id, curve_id = _seed_method_curve(database)
    with database.write() as db:
        now = utc_now()
        db.execute(
            (
                "INSERT INTO result_migration_runs(id,fingerprint,format,status,source_json,parse"
                "r_json,staging_json,report_json,created_at,updated_at) VALUES "
                "('r18','rf','pdt','committed','{}','{}','{}','{}',?,?)"
            ),
            (now, now),
        )
        db.execute(
            (
                "INSERT INTO result_matrices(import_run_id,source_sha256,record_index,format,payl"
                "oad_json,matrix_blob,matrix_sha256) VALUES ('r18','result-sha',0,'pdt',?,?,?)"
            ),
            (json.dumps({"method_target_id": 999, "lines": []}), b"x", "x"),
        )
    result = service.recalculate(
        {
            "source_record_ids": ["result:1"],
            "method_version_id": method_version_id,
            "calculation_profile": "legacy_2_0_2",
            "curve_snapshot_ids": [curve_id],
        }
    )
    assert result["status"] == "blocked"
    assert result["result"]["blocked"][0]["code"] == "method_version_mismatch"
    with database.read() as db:
        assert db.execute("SELECT source_sha256 FROM result_matrices WHERE id=1").fetchone()[0] == "result-sha"


@pytest.mark.parametrize("unit,value_scale", [("ug/g", 1), ("mg/g", 1000), ("%", 10000)])
def test_recalculation_uses_exact_curve_and_preserves_pdt_source(tmp_path: Path, unit, value_scale) -> None:
    database, service = _fixture(tmp_path)
    method_id, method_version_id, curve_id = _seed_method_curve(database, unit=unit, value_scale=value_scale)
    with database.write() as db:
        now = utc_now()
        db.execute(
            (
                "INSERT INTO result_migration_runs(id,fingerprint,format,status,source_json,parse"
                "r_json,staging_json,report_json,created_at,updated_at) VALUES "
                "('pdt-run','pdt-fp','pdt','committed','{}','{}','{}','{}',?,?)"
            ),
            (now, now),
        )
        matrix = struct.pack("<8f", 5.0, 0.0, 5.0, 0.0, 10.0, 1.0, 20.0, 2.0)
        payload = {
            "method_target_id": method_id,
            "method_match_status": "matched",
            "measure_time": "2026-08-14T08:00:00+08:00",
            "line_count": 2,
            "band_count": 2,
            "lines": [{"index": 0, "element": "基线", "wavelength_nm": 253.65, "back": 0, "digits": 2},
                      {"index": 1, "element": "Cu", "wavelength_nm": 324.754, "back": 1, "digits": 2}],
            "sample_rows": [
                {"expanded_index": 0, "repeat_index": 1, "name": "N1"},
                {"expanded_index": 1, "repeat_index": 1, "name": "N2"},
            ],
        }
        db.execute(
            (
                "INSERT INTO result_matrices(import_run_id,source_sha256,record_index,format,payl"
                "oad_json,matrix_blob,matrix_sha256) VALUES "
                "('pdt-run','pdt-source',0,'pdt',?,?,?)"
            ),
            (json.dumps(payload), matrix, hashlib.sha256(matrix).hexdigest()),
        )
    result = service.recalculate(
        {
            "source_record_ids": ["result:1"],
            "method_version_id": method_version_id,
            "calculation_profile": "legacy_2_0_2",
            "curve_snapshot_ids": [curve_id],
        }
    )
    assert result["status"] == "completed"
    lines = result["result"]["sources"][0]["lines"]
    assert [line["quantitative_signal"] for line in lines] == [9.0, 18.0]
    assert [line["calculated_value"] for line in lines] == pytest.approx([18.0 / value_scale, 36.0 / value_scale], rel=1e-6)
    assert all(line["unit"] == unit for line in lines)
    assert {line["curve_snapshot_id"] for line in lines} == {curve_id}
    with database.read() as db:
        source = db.execute("SELECT source_sha256, matrix_blob FROM result_matrices WHERE id=1").fetchone()
        assert source["source_sha256"] == "pdt-source" and bytes(source["matrix_blob"]) == matrix
    exported = service.export({"record_ids": [f"recalc:{result['id']}"], "kind": "result_matrix", "format": "csv",
                               "output_directory": str(tmp_path / 'exports'), "filename": "units", "same_name_strategy": "suffix"})
    with Path(exported["path"]).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["unit"] for row in rows] == [unit, unit]
    assert float(rows[0]["calculated_value"]) == pytest.approx(18 / value_scale, rel=1e-6)


def seed_recalculation_curve_review(database: Database, data_dir: Path) -> dict:
    from tests.test_s17_quality_curves import seed_legacy_standard_curve

    run_id, version_id = seed_legacy_standard_curve(database)
    runtime = Runtime(AppConfig(data_dir=data_dir), database=database)
    analysis = runtime.analysis_service()
    analysis.build_quality(run_id)
    run = analysis.fit_standard_curve(run_id, "L1", {})
    snapshot = run["curves"]["lines"][0]["snapshots"][-1]
    matrix = struct.pack("<8f", 5., 0., 5., 0., 3.5, 1., 10., 1.)
    with database.write() as db:
        now = utc_now()
        db.execute("INSERT INTO result_migration_runs(id,fingerprint,format,status,source_json,parser_json,"
                   "staging_json,report_json,created_at,updated_at) VALUES "
                   "('curve-review-pdt','curve-review-pdt','pdt','committed','{}','{}','{}','{}',?,?)", (now, now))
        payload = {
            "method_target_id": run["method_id"], "method_match_status": "matched",
            "line_count": 2, "band_count": 2,
            "lines": [{"index": 0, "element": "基线", "wavelength_nm": 253.65, "back": 0, "digits": 2},
                      {"index": 1, "element": "B", "wavelength_nm": 249.7733, "back": 1, "digits": 2}],
            "sample_rows": [{"expanded_index": 0, "name": "PDT-1"}, {"expanded_index": 1, "name": "PDT-2"}],
        }
        source_id = db.execute("INSERT INTO result_matrices(import_run_id,source_sha256,record_index,format,payload_json,"
                               "matrix_blob,matrix_sha256) VALUES ('curve-review-pdt','pdt-source',0,'pdt',?,?,?)",
                               (json.dumps(payload), matrix, hashlib.sha256(matrix).hexdigest())).lastrowid
    return {"run_id": run_id, "method_id": run["method_id"], "version_id": version_id, "curve_id": snapshot["id"],
            "curve_sha": snapshot["result_sha256"], "source_id": f"result:{source_id}"}


def test_recalculation_refits_a_local_variant_and_keeps_source_curve(tmp_path: Path) -> None:
    database, service = _fixture(tmp_path)
    fixture = seed_recalculation_curve_review(database, tmp_path)
    curve_id = fixture["curve_id"]
    base = service.recalculation_curve(curve_id)["snapshot"]
    draft = {"fit_mode": "linear", "coordinate_type": "logarithmic",
             "points": [{"point_index": 0, "active": True, "adjusted_intensity": .7}]}
    variant = service.recalculation_curve(curve_id, draft)["snapshot"]
    assert variant["result_sha256"] != base["result_sha256"]
    assert variant["points"][0]["original_intensity"] == base["points"][0]["original_intensity"]
    request = {"source_record_ids": [fixture["source_id"]], "method_version_id": fixture["version_id"],
               "calculation_profile": "legacy_2_0_2", "curve_snapshot_ids": [curve_id]}
    baseline = service.recalculate(request)
    amended = service.recalculate(request | {"curve_drafts": {curve_id: draft}})
    assert amended["status"] == baseline["status"] == "completed"
    assert amended["id"] != baseline["id"]
    assert service.recalculate(request | {"curve_drafts": {curve_id: draft}})["id"] == amended["id"]
    assert amended["result"]["curve_variants"][str(curve_id)]["fit"] == variant["fit"]
    amended_rows = amended["result"]["sources"][0]["lines"]
    assert amended_rows[0]["calculated_value"] != baseline["result"]["sources"][0]["lines"][0]["calculated_value"]
    assert amended_rows[0]["curve_variant_sha256"] == variant["result_sha256"]
    assert service.recalculation_curve(curve_id)["snapshot"] == base
    with pytest.raises(PostProcessingError, match="未知或重复"):
        service.recalculation_curve(curve_id, draft | {"points": draft["points"] * 2})


@pytest.mark.parametrize("fail_step", [False, True])
def test_recalculation_uses_one_injected_analysis_and_preserves_failures(tmp_path, fail_step):
    from backend.modules.analysis import AnalysisError

    database, original = _fixture(tmp_path)
    _, version_id, curve_id = _seed_method_curve(database)
    converted = original.convert_edt(
        {"record_ids": ["raw:1"], "target_ccd_layout_id": 2, "target_ccd_indices": [0], "method_version_id": version_id}
    )
    sample_id = converted["sample_ids"][0]
    calls = []

    class ControlledAnalysis:
        def frozen_intensity(self, db, run_id, method_version_id, profile, sources):
            assert db.in_transaction and run_id == 98765 and method_version_id == version_id
            assert sources == [f"sample:{sample_id}"]
            return {
                "reference": {"intensity_run_id": run_id, "intensity_qc_id": None, "intensity_sha256": "0" * 64},
                "rows": {sources[0]: {"line_results": [{"line_id": "L1", "excluded": False, "intermediates": {}}]}},
            }

        def curve_evaluators(self, ids, version, profile):
            calls.append("curves")
            return {
                "L1": {
                    "fit": {"kind": "polynomial", "coefficients": [0, 2, 0, 0]},
                    "coordinate_type": "normal",
                    "curve_snapshot_id": curve_id,
                }
            }

        def create_run(self, payload, actor):
            calls.append("create")
            assert payload["method_version_id"] == version_id
            assert payload["acquisition_sample_ids"] == [sample_id]
            return {"id": 98765}

        def start(self, run_id, actor):
            calls.append("start")
            assert run_id == 98765
            return {"id": run_id, "status": "running"}

        def step(self, run_id, actor):
            calls.append("step")
            if fail_step:
                raise AnalysisError("controlled_failure", "controlled failure", details={"phase": "step"})
            return {
                "id": run_id,
                "status": "completed",
                "samples": [{"position": 0, "sample_name": "N1"}],
                "line_results": [
                    {
                        "line_type": "analysis",
                        "line_id": "L1",
                        "quantitative_signal": 9.0,
                        "sample_position": 0,
                        "element": "Cu",
                        "wavelength_nm": 324.754,
                    }
                ],
            }

    service = PostProcessingService(
        database,
        analysis=ControlledAnalysis(),
        methods=original.methods,
        acquisitions=original.conversion.work.acquisitions,
    )
    result = service.recalculate(
        {
            "source_record_ids": [f"sample:{sample_id}"],
            "method_version_id": version_id,
            "curve_snapshot_ids": [curve_id],
        }
    )
    assert calls == ["curves", "create", "start", "step"]
    if fail_step:
        assert result["status"] == "blocked"
        assert result["result"]["blocked"][0]["code"] == "controlled_failure"
        assert result["result"]["blocked"][0]["details"] == {"phase": "step"}
    else:
        assert result["status"] == "completed"
        assert result["result"]["sources"][0]["lines"][0]["calculated_value"] == 18.0


def test_recalculation_audit_failure_retains_already_committed_analysis(tmp_path, monkeypatch):
    from tests.test_s16_analysis import _seed

    database = Database(tmp_path / "commits.sqlite3")
    version_id, sample_ids = _seed(database)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).postprocessing_service()
    evaluators = {
        line_id: {
            "fit": {"kind": "polynomial", "coefficients": [0, 2, 0, 0]},
            "coordinate_type": "normal",
            "curve_snapshot_id": 7,
        }
        for line_id in ("A-none", "A-background", "A-gaussian")
    }
    monkeypatch.setattr(service.recalculation.analysis, "curve_evaluators", lambda *_: evaluators)
    with database.write() as db:
        db.execute(
            (
                "CREATE TRIGGER reject_recalculation_audit BEFORE INSERT ON audit_events WHEN "
                "NEW.action='postprocessing.recalculate' BEGIN SELECT RAISE(ABORT, "
                "'recalculation audit failed'); END"
            )
        )
    payload = {
        "source_record_ids": [f"sample:{sample_ids[0]}"],
        "method_version_id": version_id,
        "calculation_profile": "modern_v1",
        "curve_snapshot_ids": [7],
    }
    with pytest.raises(sqlite3.IntegrityError, match="recalculation audit failed"):
        service.recalculate(payload)
    with database.read() as db:
        runs = db.execute("SELECT id,status FROM analysis_runs").fetchall()
        assert len(runs) == 1 and runs[0]["status"] == "completed"
        assert db.execute("SELECT COUNT(*) FROM analysis_line_results").fetchone()[0] > 0
        assert db.execute("SELECT COUNT(*) FROM postprocessing_recalculation_runs").fetchone()[0] == 0
        assert (
            db.execute("SELECT COUNT(*) FROM audit_events WHERE action='postprocessing.recalculate'").fetchone()[0] == 0
        )
    with database.write() as db:
        db.execute("DROP TRIGGER reject_recalculation_audit")
    assert service.recalculate(payload)["status"] == "completed"
    with database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM analysis_runs WHERE status='completed'").fetchone()[0] == 2


# 已提交分析记录保持不可变，阻断批次记录 retained_analysis_run_ids。
def test_recalculation_reuse_and_existing_immutable_cleanup_failure(tmp_path, monkeypatch):
    from tests.test_s16_analysis import _seed

    database = Database(tmp_path / "reuse.sqlite3")
    version_id, sample_ids = _seed(database)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).postprocessing_service()
    evaluators = {
        line_id: {
            "fit": {"kind": "polynomial", "coefficients": [0, 2, 0, 0]},
            "coordinate_type": "normal",
            "curve_snapshot_id": 7,
        }
        for line_id in ("A-none", "A-background", "A-gaussian")
    }
    monkeypatch.setattr(service.recalculation.analysis, "curve_evaluators", lambda *_: evaluators)
    payload = {
        "source_record_ids": [f"sample:{sample_ids[0]}"],
        "method_version_id": version_id,
        "calculation_profile": "modern_v1",
        "curve_snapshot_ids": [7],
    }
    first = service.recalculate(payload)
    assert first["status"] == "completed"
    assert service.recalculate(payload)["id"] == first["id"]
    reuse = service.recalculate(payload | {"source_record_ids": [f"recalc:{first['id']}"]})
    assert reuse["result"]["sources"][0]["lines"] == first["result"]["sources"][0]["lines"]
    with database.read() as db:
        before_runs = [tuple(row) for row in db.execute("SELECT id,status FROM analysis_runs ORDER BY id")]
        before_batch = tuple(
            db.execute(
                "SELECT result_json,result_sha256 FROM postprocessing_recalculation_runs WHERE id=?", (first["id"],)
            ).fetchone()
        )
    assert len(before_runs) == 1
    blocked = service.recalculate(payload | {"source_record_ids": [f"recalc:{first['id']}"], "curve_snapshot_ids": [8]})
    assert blocked["status"] == "blocked"
    assert blocked["result"]["sources"] == []
    assert [item["code"] for item in blocked["result"]["blocked"]] == ["recalculation_version_mismatch"]
    mixed = service.recalculate(
        payload | {"source_record_ids": [f"sample:{sample_ids[1]}", f"recalc:{first['id']}"], "curve_snapshot_ids": [8]}
    )
    assert mixed["status"] == "blocked"
    assert mixed["result"]["retained_analysis_run_ids"]
    assert mixed["result"]["sources"] == []
    with database.read() as db:
        after_runs = [tuple(row) for row in db.execute("SELECT id,status FROM analysis_runs ORDER BY id")]
        assert after_runs[:1] == before_runs
        assert len(after_runs) == 2 and after_runs[1][1] == "completed"
        assert db.execute("SELECT COUNT(*) FROM postprocessing_recalculation_runs").fetchone()[0] == 4
        assert (
            tuple(
                db.execute(
                    "SELECT result_json,result_sha256 FROM postprocessing_recalculation_runs WHERE id=?", (first["id"],)
                ).fetchone()
            )
            == before_batch
        )


# 第二次去重返回赢家并审计额外保留的不可变分析结果。
def test_recalculation_second_duplicate_existing_cleanup_failure(tmp_path, monkeypatch):
    from tests.test_s16_analysis import _seed

    database = Database(tmp_path / "duplicate.sqlite3")
    version_id, sample_ids = _seed(database)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service, competitor = runtime.postprocessing_service(), runtime.postprocessing_service()
    evaluators = {
        line_id: {
            "fit": {"kind": "polynomial", "coefficients": [0, 2, 0, 0]},
            "coordinate_type": "normal",
            "curve_snapshot_id": 7,
        }
        for line_id in ("A-none", "A-background", "A-gaussian")
    }
    for candidate in (service, competitor):
        monkeypatch.setattr(candidate.recalculation.analysis, "curve_evaluators", lambda *_: evaluators)
    payload = {
        "source_record_ids": [f"sample:{sample_ids[0]}"],
        "method_version_id": version_id,
        "calculation_profile": "modern_v1",
        "curve_snapshot_ids": [7],
    }
    original_create = service.recalculation.analysis.create_run
    interleaved = {}

    def create_then_compete(*args):
        """插入一个完整竞争请求，不改变生产事务或使用不确定线程等待。"""
        run = original_create(*args)
        interleaved["loser_id"] = run["id"]
        interleaved["winner"] = competitor.recalculate(payload)
        return run

    monkeypatch.setattr(service.recalculation.analysis, "create_run", create_then_compete)
    duplicate = service.recalculate(payload)
    assert duplicate["id"] == interleaved["winner"]["id"]
    # 重试命中入口缓存。
    result = service.recalculate(payload)
    assert result["id"] == interleaved["winner"]["id"]
    assert result["result"] == interleaved["winner"]["result"]
    with database.read() as db:
        runs = db.execute("SELECT id,status FROM analysis_runs").fetchall()
        assert len(runs) == 2 and all(run["status"] == "completed" for run in runs)
        assert interleaved["loser_id"] in {run["id"] for run in runs}
        assert db.execute("SELECT COUNT(*) FROM postprocessing_recalculation_runs").fetchone()[0] == 1
