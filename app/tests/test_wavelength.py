"""Golden detector coordinates shared with the live and analysis projections."""

import json
import math
import struct
from pathlib import Path

import pytest

from backend.db import Database
from backend.modules.acquisition import AcquisitionService
from backend.modules.acquisition.turns import wavelength_at
from backend.modules.analysis import AnalysisError, AnalysisService
from backend.modules.devices.replay import _endpoints
from backend.modules.dispersion.fitting import legacy_quadratic_fit
from backend.modules.methods import MethodService
from backend.modules.methods.geometry import MethodGeometry
from backend.modules.spectrum_viewer import _wave
from backend.modules.wavelength import ccd_left_step
from tests.test_s16_analysis import _seed


EXAMPLES = json.loads((Path(__file__).parent / "fixtures" / "wavelength.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", EXAMPLES, ids=lambda row: row["case"])
def test_detector_coordinates(case):
    coefficients, point, nm = case["coefficients"], case["point"], case["nm"]
    ccd, gaps = case.get("ccd", 0), case.get("gaps", [])
    geometry = {"ws_cof": coefficients, "points_per_ccd": 2048, "gap_points": gaps}
    step = ccd_left_step(ccd, 2048, gaps) + point
    wave = wavelength_at(geometry, ccd, point)
    assert _wave(step, coefficients) == wave
    if nm is None:
        assert wave is None
        with pytest.raises(ValueError):
            MethodGeometry._step_to_wave(step, coefficients)
        assert _endpoints(geometry, [ccd]) == ()
    else:
        if case.get("exact"):
            assert wave == nm
        assert wave == pytest.approx(nm, abs=1e-10)
        assert MethodService._step_to_wave(step, coefficients) == wave
        assert MethodService._wave_to_step(wave, coefficients) == pytest.approx(step, abs=1e-9)


def test_legacy_fit_through_acquisition_replay_and_analysis(tmp_path):
    waves = [250, 300, 350, 400, 430, 500]
    positions = [250, 500, 750, 1000, 1150, 1500]
    coefficients = legacy_quadratic_fit(waves, positions)
    descending = legacy_quadratic_fit(waves, [2750 - 5 * wave for wave in waves])
    assert MethodGeometry._step_to_wave(1250, descending) == pytest.approx(300, abs=1e-10)
    geometry = {"ws_cof": coefficients, "points_per_ccd": 2048, "ccd_indices": [0], "gap_points": []}
    assert _endpoints(geometry, [0]) == pytest.approx((200, 609.4), abs=1e-10)
    database = Database(tmp_path / "legacy-axis.sqlite3")
    version, samples = _seed(database, sample_names=("calibration",))
    with database.write() as db:
        source = {"source_format": "cmt", "source_layout": geometry}
        db.execute("UPDATE acquisition_tasks SET simulator_json=?", (json.dumps(source),))
    analysis = AnalysisService(database, methods=MethodService(database))
    request = {"method_version_id": version, "acquisition_sample_ids": samples,
               "calculation_profile": "legacy_2_0_2"}
    # The single-CCD synthetic recording is not compatible with the default
    # method. Replay the same fitted axis with matching detector geometry.
    with pytest.raises(AnalysisError) as rejected:
        analysis.create_run(request)
    assert rejected.value.code == 'analysis_legacy_geometry_mismatch'
    with database.write() as db:
        db.execute("UPDATE dispersion_calibrations SET coefficients_json=? WHERE name='default'",
                   (json.dumps(coefficients),))
        source['source_layout'] = MethodService(database).bind_geometry(db, {}).prepared_layout()
        db.execute("UPDATE acquisition_tasks SET simulator_json=?", (json.dumps(source),))
    run = analysis.create_run(request)
    spectrum = analysis.spectrum(run["id"], 0, AcquisitionService(database), reference_offset_points=2)
    assert spectrum["legacy_reference"]["offset_points"] == 2
    axis = spectrum["bands"][0]["wavelengths_nm"]
    for point, wave in zip(positions, waves):
        assert axis[point - 2] == wavelength_at(geometry, 0, point)
        assert axis[point - 2] == pytest.approx(wave, abs=1e-10)


def test_nonfinite_coefficients_do_not_reach_spectrum_json():
    for coefficients in ([0, float("inf"), -10], [float("nan"), 1, 1]):
        with pytest.raises(ValueError, match="dispersion coefficients are invalid"):
            MethodGeometry._step_to_wave(0, coefficients)
        assert _wave(0, coefficients) is None


def test_regular_calibration_preserves_historical_csv_and_hash_input_bits():
    case = next(case for case in EXAMPLES if case.get("ccd") == 4)
    coefficients = case["coefficients"]
    a, b, c = coefficients[:3]
    for ccd in range(5):
        left = ccd * 2048 + sum(case["gaps"][:ccd])
        for point in range(2048):
            step = left + point
            previous = (math.sqrt(b * b - 4.0 * a * (c - step)) - b) / (2.0 * a)
            assert struct.pack("<d", _wave(step, coefficients)) == struct.pack("<d", previous)
