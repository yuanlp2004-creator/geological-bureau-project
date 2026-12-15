"""Viewer and export retain their own errors for a damaged stored matrix."""

import pytest

from backend.config import AppConfig
from backend.modules.postprocessing import PostProcessingError
from backend.modules.spectrum_viewer import SpectrumViewerError, SpectrumViewerService
from backend.runtime import Runtime
from tests.test_s10_spectrum_viewer import seed_database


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
