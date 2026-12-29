"""Viewer and export retain their own errors for a damaged stored matrix."""

import csv
import json
from pathlib import Path

import pytest

from backend.config import AppConfig
from backend.modules.postprocessing import PostProcessingError
from backend.modules.spectrum_viewer import SpectrumViewerError, SpectrumViewerService
from backend.runtime import Runtime
from backend.modules.result_migration import ResultMigrationError, ResultMigrationService
from tests.test_s10_spectrum_viewer import seed_database
from tests.test_pdt_recalculation import _segmented_source


def test_result_matrix_validation_and_atomic_export(tmp_path):
    database = seed_database(tmp_path / "matrix.sqlite3")
    with database.write() as db:
        db.execute("UPDATE result_matrices SET matrix_blob=x'00' WHERE id=1")
    viewer = SpectrumViewerService(database)
    with pytest.raises(SpectrumViewerError) as outside:
        viewer.get("result:1", line=2)
    assert outside.value.code == "spectrum_line_invalid"
    assert outside.value.status_code == 422
    assert outside.value.details == {"line_count": 2}
    with pytest.raises(SpectrumViewerError) as corrupt:
        viewer.get("result:1", line=0)
    assert corrupt.value.code == "result_matrix_shape_invalid"
    assert corrupt.value.status_code == 500

    export = Runtime(AppConfig(data_dir=tmp_path), database=database).postprocessing_service()
    with pytest.raises(PostProcessingError) as rejected:
        export.export({"record_ids": ["result:1"], "kind": "result_matrix", "format": "csv",
                       "output_directory": str(tmp_path / "output")})
    assert rejected.value.code == corrupt.value.code
    assert rejected.value.status_code == 422
    assert not (tmp_path / "output").exists()


def test_same_size_matrix_damage_blocks_viewer_export_and_dat_report(tmp_path):
    database = seed_database(tmp_path / "matrix.sqlite3")
    with database.write() as db:
        db.execute("UPDATE result_matrices SET matrix_blob=zeroblob(length(matrix_blob))")
    with database.read() as db, pytest.raises(ResultMigrationError) as report:
        ResultMigrationService.report_inputs(db, [1])
    assert report.value.code == "report_dat_integrity_failed"
    with pytest.raises(SpectrumViewerError) as viewer:
        SpectrumViewerService(database).get("result:1", line=1)
    assert viewer.value.code == "result_matrix_integrity_failed"
    export = Runtime(AppConfig(data_dir=tmp_path), database=database).postprocessing_service()
    with pytest.raises(PostProcessingError) as rejected:
        export.export({"record_ids": ["result:1"], "kind": "result_matrix", "format": "csv",
                       "output_directory": str(tmp_path / "output")})
    assert rejected.value.code == viewer.value.code
    assert not (tmp_path / "output").exists()


def test_minimal_historical_pdt_uses_the_stored_format_without_modifying_it(tmp_path):
    database, service, _, payload, _ = _segmented_source(tmp_path)
    assert "format" not in payload and "matrix_kind" not in payload
    viewer = SpectrumViewerService(database).get("result:1", line=3)
    assert viewer["matrix_kind"] == "peak_back"
    assert viewer["line"]["points"][0]["peak"] == 33
    receipt = service.export({"record_ids": ["result:1"], "kind": "result_matrix", "format": "csv",
                              "output_directory": str(tmp_path / "output")})
    with Path(receipt["path"]).open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert float(rows[3]["peak"]) == 33 and float(rows[3]["back"]) == 3
    with database.read() as db:
        assert json.loads(db.execute("SELECT payload_json FROM result_matrices").fetchone()[0]) == payload


@pytest.mark.parametrize("damage", [
    "type", "format", "segments", "interval", "repeat", "line-index", "wave", "back",
])
def test_pdt_metadata_damage_is_rejected_before_labelling_cells(tmp_path, damage):
    database, service, _, payload, _ = _segmented_source(tmp_path)
    if damage == "type":
        payload = []
    elif damage == "format":
        payload["matrix_kind"] = "value"
    elif damage == "segments":
        del payload["exposure_segments"]
    elif damage == "interval":
        payload["exposure_segments"][0] = {"left": 5}
    elif damage == "repeat":
        payload["sample_rows"][0]["repeat_index"] = ["x"]
    elif damage == "line-index":
        payload["lines"][1]["index"] = 2
    elif damage == "wave":
        payload["lines"][0]["wavelength_nm"] = 10 ** 500
    elif damage == "back":
        payload["lines"][0]["back"] = ["x"]
    with database.write() as db:
        db.execute("UPDATE result_matrices SET payload_json=?", (json.dumps(payload),))
    with database.read() as db, pytest.raises(ResultMigrationError) as intensity:
        ResultMigrationService.intensity_tables(db, [1])
    assert intensity.value.code == "intensity_pdt_integrity"
    with pytest.raises(SpectrumViewerError) as viewer:
        SpectrumViewerService(database).get("result:1", line=0)
    assert viewer.value.code == "result_matrix_shape_invalid"
    with pytest.raises(PostProcessingError) as exported:
        service.export({"record_ids": ["result:1"], "kind": "result_matrix", "format": "csv",
                        "output_directory": str(tmp_path / "output")})
    assert exported.value.code == viewer.value.code
    assert not (tmp_path / "output").exists()
