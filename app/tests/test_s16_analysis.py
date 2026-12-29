from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import struct
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from backend.runtime import Runtime
from backend.config import AppConfig
from backend.modules.analysis.inputs import calculation_profile
from backend.db import Database, utc_now
from backend.modules.analysis import AnalysisError, AnalysisService, legacy_gaussian
from backend.modules.analysis.algorithms import _search_peak
from backend.modules.methods import MethodService
from backend.modules.spectrum_viewer import SpectrumViewerError, SpectrumViewerService
from backend.schemas import MethodCondition


def operator_calibration(client, run_url, headers=None, sample_position=0):
    url = f'{run_url}/spectra/{sample_position}/calibration'
    reference = client.get(url, headers=headers, params={'scope': 'reference', 'measurement_passes': 1})
    assert reference.is_success, reference.text
    assert reference.json()['measurement_ready']
    for passes in (1, 2, 4, 8, 16, 32, 64):
        lines = client.get(url, headers=headers, params={'scope': 'all', 'measurement_passes': passes})
        assert lines.is_success, lines.text
        if lines.json()['measurement_ready']:
            return {'sample_position': sample_position, 'reference_source_key': reference.json()['source_key'],
                    'lines_source_key': lines.json()['source_key'], 'passes': passes}
    raise AssertionError(f'Calibration failed to converge: {lines.json()["positions"]}')


def _seed(
    database: Database, *, flat_gaussian: bool = False, complete_conditions: bool = False,
    copper_standards: list[dict] | None = None, internal_peak: float = 600.0,
    copper_peak: float | tuple[float, ...] = 800.0,
    sample_names: tuple[str, ...] = ("S16-A", "S16-B"), with_neighbor_peaks: bool = False,
    missing_internal_line: bool = False, calculation_profile: str = "modern_v1",
    copper_only: bool = False,
    detector_overrides: dict[int, dict[int, float]] | None = None,
) -> tuple[int, list[int]]:
    database.initialize()
    with database.write() as db:
        layout = db.execute("SELECT * FROM ccd_layouts WHERE name='default'").fetchone()
        calibration = db.execute("SELECT * FROM dispersion_calibrations WHERE name='default'").fetchone()
        profile = db.execute("SELECT id FROM device_profiles ORDER BY id LIMIT 1").fetchone()[0]
        coefficients = json.loads(calibration["coefficients_json"])
        method_service = MethodService(database)

        def wave(point: int) -> float:
            return method_service._step_to_wave(float(point), coefficients)

        peak_points = {
            "reference-baseline": 500,
            "AL": 600,
            "IS": 700,
            "A-none": 900,
            "A-background": 1100,
            "A-gaussian": 1300,
        }
        lines = [
            {
                "id": "reference-baseline",
                "order": 0,
                "line_type": "baseline",
                "element": "基线",
                "wavelength_nm": wave(500),
                "actual_wavelength_nm": wave(500),
                "enabled": True,
                "scan_width_points": 21,
                "background_offset_points": 0,
                "peak_mode": "max_single_point",
                "peak_width_points": 1,
                "internal_standard_mode": "none",
            },
            {
                "id": "AL",
                "order": 1,
                "line_type": "positioning",
                "element": "Mn",
                "wavelength_nm": wave(600),
                "actual_wavelength_nm": wave(600),
                "enabled": True,
                "scan_width_points": 9,
                "background_offset_points": 0,
                "peak_mode": "max_single_point",
                "peak_width_points": 1,
                "lower_peak": 100,
                "minimum_peak_ratio": 1.1,
                "internal_standard_mode": "none",
            },
            {
                "id": "IS",
                "order": 2,
                "line_type": "internal_standard",
                "element": "Fe",
                "wavelength_nm": wave(700),
                "actual_wavelength_nm": wave(700),
                "enabled": True,
                "scan_width_points": 9,
                "background_offset_points": 20,
                "peak_mode": "max_single_point",
                "peak_width_points": 1,
                "lower_peak": 100,
                "minimum_peak_ratio": 1.1,
                "internal_standard_mode": "none",
            },
            {
                "id": "A-none",
                "order": 3,
                "line_type": "analysis",
                "element": "Cu",
                "wavelength_nm": wave(900),
                "actual_wavelength_nm": wave(900),
                "enabled": True,
                "scan_width_points": 9,
                "background_offset_points": 20,
                "peak_mode": "max_single_point",
                "peak_width_points": 1,
                "lower_peak": 100,
                "minimum_peak_ratio": 1.1,
                "internal_standard_mode": "none",
                "alignment_line_id": "AL",
                "standard_points": copper_standards or [],
            },
            {
                "id": "A-background",
                "order": 4,
                "line_type": "analysis",
                "element": "Zn",
                "wavelength_nm": wave(1100),
                "actual_wavelength_nm": wave(1100),
                "enabled": True,
                "scan_width_points": 9,
                "background_offset_points": 20,
                "peak_mode": "max_single_point",
                "peak_width_points": 1,
                "lower_peak": 100,
                "minimum_peak_ratio": 1.1,
                "internal_standard_mode": "background",
                "background_line_id": "reference-baseline",
                "standard_points": [],
            },
            {
                "id": "A-gaussian",
                "order": 5,
                "line_type": "analysis",
                "element": "Ni",
                "wavelength_nm": wave(1300),
                "actual_wavelength_nm": wave(1300),
                "enabled": True,
                "scan_width_points": 9,
                "background_offset_points": 20,
                "peak_mode": "gaussian",
                "peak_width_points": 5,
                "lower_peak": 100,
                "minimum_peak_ratio": 1.1,
                "internal_standard_mode": "line",
                "internal_standard_line_id": "IS",
                "standard_points": [],
            },
        ]
        conditions = {
            "ccd_layout_id": layout["id"],
            "dispersion_calibration_id": calibration["id"],
            "selected_ccds": [0],
            "reference_wavelength_nm": wave(500),
            "actual_reference_wavelength_nm": wave(500),
            "reference_width_points": 21,
            "analysis_unit": "ug/g",
            "calculation_profile": calculation_profile,
        }
        if complete_conditions:
            conditions = {**MethodCondition().model_dump(mode="json"), **conditions}
        if missing_internal_line:
            lines = [line for line in lines if line["id"] != "IS"]
        if copper_only:
            lines = [line for line in lines if line["id"] in {"reference-baseline", "AL", "A-none"}]
        payload = {"payload_schema": "method-v2-lines", "conditions": conditions, "lines": lines}
        now = utc_now()
        method_id = db.execute(
            (
                "INSERT INTO methods(name, description, work_type, status, current_version, "
                "created_at, updated_at) VALUES ('S16 测试方法', '', 'spectral', 'active', 1, ?, ?)"
            ),
            (now, now),
        ).lastrowid
        version_id = db.execute(
            (
                "INSERT INTO method_versions(method_id, version, state, payload_json, "
                "validation_errors_json, created_at) VALUES (?, 1, 'published', ?, '[]', ?)"
            ),
            (method_id, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), now),
        ).lastrowid
        sample_ids: list[int] = []
        for sample_index, sample_name in enumerate(sample_names):
            task_id = db.execute(
                (
                    "INSERT INTO acquisition_tasks(task_kind, name, status, device_profile_id, "
                    "ccd_layout_id, method_version_id, method_id, method_version, sample_name, "
                    "sample_kind, naming_mode, storage_mode, repeat_count, burn_frame_count, "
                    "dark_frame_count, countdown_seconds, countdown_remaining, "
                    "pre_excitation_seconds, sampling_period_seconds, burn_cycle_seconds, "
                    "dark_cycle_seconds, ccd_indices_json, created_at, updated_at) VALUES ('sample', "
                    "?, 'completed', ?, ?, ?, ?, 1, ?, 'normal', 'pre_recorded', 'averaged', 1, 1, "
                    "0, 0, 0, 0, 1, 1, 1, '[0]', ?, ?)"
                ),
                (f"task-{sample_index}", profile, layout["id"], version_id, method_id, sample_name, now, now),
            ).lastrowid
            sample_id = db.execute(
                (
                    "INSERT INTO acquisition_samples(task_id, repeat_index, sample_name_original, "
                    "sample_name, sample_kind, storage_mode, status, finalized, result_sha256, "
                    "created_at, completed_at, updated_at) VALUES (?, 0, ?, ?, 'normal', 'averaged', "
                    "'completed', 1, ?, ?, ?, ?)"
                ),
                (task_id, sample_name, sample_name, hashlib.sha256(sample_name.encode()).hexdigest(), now, now, now),
            ).lastrowid
            values = [10.0] * int(layout["points_per_ccd"])
            shift = 2
            amplitudes = {
                "reference-baseline": 1200.0,
                "AL": 700.0,
                "IS": internal_peak,
                "A-none": copper_peak[sample_index] if isinstance(copper_peak, tuple) else copper_peak,
                "A-background": 1000.0,
            }
            for line_id, amplitude in amplitudes.items():
                position = peak_points[line_id] + shift
                values[position - 1 : position + 2] = [amplitude / 3, amplitude, amplitude / 3]
            position = peak_points["A-gaussian"] + shift
            gaussian_values = [10.0] * 5 if flat_gaussian else [100.0, 400.0, 1000.0, 400.0, 100.0]
            values[position - 2 : position + 3] = gaussian_values
            if with_neighbor_peaks:
                values[:32] = [0.0] * 32
                for point in peak_points.values():
                    peak = point + shift
                    values[peak + 18:peak + 23] = [value * 1.2 for value in values[peak - 2:peak + 3]]
            for point, value in (detector_overrides or {}).get(sample_index, {}).items():
                values[point] = value
            blob = struct.pack(f"<{len(values)}f", *values)
            db.execute(
                (
                    "INSERT INTO acquisition_sample_bands(sample_id, ccd_index, storage_mode, "
                    "points_count, burn_frame_count, dark_frame_count, mean_blob, mean_sha256, "
                    "created_at) VALUES (?, 0, 'averaged', ?, 1, 0, ?, ?, ?)"
                ),
                (sample_id, len(values), blob, hashlib.sha256(blob).hexdigest(), now),
            )
            sample_ids.append(int(sample_id))
    return int(version_id), sample_ids


def _finish(service: AnalysisService, run: dict) -> dict:
    current = service.start(run["id"])
    for _ in range(30):
        if current["status"] in {"completed", "failed"}:
            return current
        current = service.step(run["id"])
    raise AssertionError("analysis did not settle")


def _simulate_pre_marker_measurements(patch):
    """Write an earlier run without detector flags or saturation checks."""
    from backend.modules.analysis import candidate, inputs, measurement_evidence, rules

    def historical_measurement(*args, **kwargs):
        result = candidate.calculate_candidate(*args, **kwargs)
        result["intermediates"].pop("saturated", None)
        return result

    patch.setattr(inputs, "calculate_candidate", historical_measurement)
    for module in (rules, candidate, measurement_evidence):
        patch.setattr(module, "ADC_LIMIT", 65536)


def test_spectrum_concentration_preview_fits_stored_points_for_bound_method(tmp_path: Path) -> None:
    database = Database(tmp_path / "spectrum-concentration.sqlite3")
    points = [
        {"name": f"S{i}", "value": intensity / 10, "adjusted_intensity": intensity,
         "intensity_valid": True, "active": True}
        for i, intensity in enumerate((100, 300, 600, 900), start=1)
    ]
    points.append({"name": "S5", "value": 600, "adjusted_intensity": 700, "intensity_valid": False, "active": True})
    _, sample_ids = _seed(database, copper_standards=points)

    preview = SpectrumViewerService(database).concentrations(f"sample:{sample_ids[0]}")
    copper, zinc, nickel = preview["rows"]
    assert preview["method_name"] == "S16 测试方法"
    assert [row["element"] for row in (copper, zinc, nickel)] == ["Cu", "Zn", "Ni"]
    assert copper["quantitative_signal"] == pytest.approx(790)
    assert copper['raw_intensity'] == pytest.approx(800)
    assert copper['point_index'] == 902 and copper['peak_found']
    assert copper["concentration"] == pytest.approx(79)
    assert copper["unit"] == "ug/g"
    assert copper["curve_source"] == "method_standards"
    assert zinc["concentration"] is None and "标准点不足" in zinc["message"]
    with database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM analysis_curve_snapshots").fetchone()[0] == 0


def seed_legacy_reference_review(database: Database) -> dict:
    standards = [{'name': f'S{i}', 'value': intensity / 10, 'adjusted_intensity': intensity,
                  'intensity_valid': True, 'active': True}
                 for i, intensity in enumerate((100, 300, 600, 1200), start=1)]
    version_id, sample_ids = _seed(database, copper_standards=standards)
    methods = MethodService(database)
    with database.write() as db:
        version = methods.bind_snapshots(db).by_id(version_id)
        condition = version.payload['conditions']
        layout = methods.bind_geometry(db, condition).prepared_layout() | {'ccd_indices': [0], 'ccd_count': 1, 'legacy_method_id': 42}
        raw = db.execute('SELECT mean_blob,mean_sha256 FROM acquisition_sample_bands WHERE sample_id=?', (sample_ids[0],)).fetchone()
        now = utc_now()
        db.execute('''INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)
                     VALUES (?,2,'published',?,'[]',?)''',
                   (version.method.id, json.dumps({**version.payload, 'legacy_migration': {'legacy_method_id': 42}}), now))
        db.execute('UPDATE methods SET current_version=2 WHERE id=?', (version.method.id,))
        baseline = next(line for line in version.payload['lines'] if line['line_type'] == 'baseline')
        zinc = next(line for line in version.payload['lines'] if line['element'] == 'Zn')
        different = {**version.payload, 'legacy_migration': {'legacy_method_id': 99},
                     'lines': [baseline, {**zinc, 'internal_standard_mode': 'none', 'standard_points': standards}]}

        def another_method(name, payload):
            method_id = db.execute('''INSERT INTO methods(name,description,work_type,status,current_version,created_at,updated_at)
                                      VALUES (?,'','spectral','active',1,?,?)''', (name, now, now)).lastrowid
            db.execute('''INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)
                          VALUES (?,1,'published',?,'[]',?)''', (method_id, json.dumps(payload), now))
            return method_id

        compatible_method = another_method('相容锌方法', different)
        incompatible_layout = db.execute('''INSERT INTO ccd_layouts(name,frame_count,ccds_per_frame,points_per_ccd,point_width,
            gap_points_json,ccd_indices_json,created_at) VALUES ('测试 1024 点布局',3,2,1024,?,?,'[0]',?)''',
            (layout['point_width'], json.dumps(layout['gap_points']), now)).lastrowid
        incompatible_calibration = db.execute('''INSERT INTO dispersion_calibrations(name,ccd_layout_id,coefficients_json,created_at)
            VALUES ('测试 1024 点色散',?,?,?)''', (incompatible_layout, json.dumps(layout['ws_cof']), now)).lastrowid
        incompatible_method = another_method('不相容锌方法', {**different, 'conditions': {**condition,
            'ccd_layout_id': incompatible_layout, 'dispersion_calibration_id': incompatible_calibration}})

        record_ids = {}
        int_points = [round(value) for value in struct.unpack('<2048f', raw['mean_blob'])]
        for format in ('cdt', 'cmt'):
            source = f'raw-mtd-{format}'
            burn = struct.pack('<2048H', *int_points) if format == 'cmt' else None
            ignition = {'burn_count': 1, 'burn_cyc': 1, 'dark_count': 0}
            db.execute('''INSERT INTO spectrum_migration_runs(id,fingerprint,format,status,source_json,reader_json,staging_json,
                          report_json,created_at,updated_at) VALUES (?,?,?,'committed','{}','{}','{}','{}',?,?)''',
                       (source, source, format, now, now))
            record_ids[format] = db.execute('''INSERT INTO spectrum_bands(import_run_id,source_sha256,record_index,format,band_id,
                sample_name,measure_time,frame_count,ccds_per_frame,points_per_ccd,ccd_count,ccd_indices_json,layout_json,ignition_json,
                bad_frame_indices_json,mean_blob,mean_sha256,burn_adcs_blob,burn_sha256,sampled_values_json,details_json)
                VALUES (?,?,0,?,7,'QA 旧谱图',?,3,2,2048,1,'[0]',?,?,'[]',?,?,?,?,'{}','{}')''',
                (source, source, format, now, json.dumps(layout), json.dumps(ignition), raw['mean_blob'], raw['mean_sha256'],
                 burn, hashlib.sha256(burn).hexdigest() if burn else None)).lastrowid
    return {'source_method': version.method.id, 'compatible_method': compatible_method, 'incompatible_method': incompatible_method,
            'raw_records': record_ids, 'sample': sample_ids[0], 'mean_sha256': raw['mean_sha256']}


def test_legacy_concentration_uses_only_the_open_compatible_method(tmp_path: Path):
    database = Database(tmp_path / 'legacy-concentration.sqlite3')
    fixture = seed_legacy_reference_review(database)
    methods = MethodService(database)
    viewer = SpectrumViewerService(database)
    for record_id in fixture['raw_records'].values():
        with database.write() as db:
            db.execute('UPDATE method_runtime_state SET current_method_id=NULL,current_version=NULL WHERE id=1')
        with pytest.raises(SpectrumViewerError, match='在「光谱方法」打开已发布的方法') as missing:
            viewer.concentrations(f'raw:{record_id}')
        assert missing.value.code == 'spectrum_concentration_method_required'

        methods.open(fixture['source_method'], 0)
        source = viewer.concentrations(f'raw:{record_id}')
        assert source['method_name'] == 'S16 测试方法' and source['method_version'] == 2
        assert 'method_notice' not in source
        copper = next(row for row in source['rows'] if row['element'] == 'Cu')
        assert copper['raw_intensity'] == pytest.approx(800) and copper['concentration'] == pytest.approx(79)

        methods.open(fixture['compatible_method'], 0)
        reference = viewer.concentrations(f'raw:{record_id}')
        assert reference['method_name'] == '相容锌方法' and reference['method_version'] == 1
        assert '旧方法编号为 42' in reference['method_notice']
        assert [row['element'] for row in reference['rows']] == ['Zn']
        assert reference['rows'][0]['raw_intensity'] == pytest.approx(1000)
        assert reference['rows'][0]['concentration'] == pytest.approx(99)

        methods.open(fixture['incompatible_method'], 0)
        with pytest.raises(SpectrumViewerError, match='不相容锌方法.*布局不相容.*打开适用') as incompatible:
            viewer.concentrations(f'raw:{record_id}')
        assert incompatible.value.code == 'spectrum_concentration_layout_incompatible'
        assert viewer.get(f'raw:{record_id}')['ccd']['points'][902]['value'] == 800
        with database.read() as db:
            assert db.execute('SELECT mean_sha256 FROM spectrum_bands WHERE id=?', (record_id,)).fetchone()[0] == fixture['mean_sha256']

    native = viewer.concentrations(f"sample:{fixture['sample']}")
    assert native['method_name'] == 'S16 测试方法' and native['method_version'] == 1
    assert 'method_notice' not in native and any(row['element'] == 'Cu' for row in native['rows'])


def test_s16_legacy_gaussian_golden_vectors() -> None:
    assert calculation_profile({"storage_profile": "legacy_specdirect_202"}) == "legacy_2_0_2"
    assert calculation_profile({}) == "modern_v1"
    golden = json.loads(
        (APP_ROOT.parent / "docs" / "acceptance-reports" / "S00" / "baseline" / "golden" / "legacy-gaussian.json").read_text(encoding="utf-8")
    )
    for case in golden["cases"]:
        actual = legacy_gaussian(case["input"])
        assert actual["ok"] is case["expected"]["ok"]
        if actual["ok"]:
            assert actual["center"] == pytest.approx(case["expected"]["center"], abs=1e-9)
            assert actual["peak_height"] == pytest.approx(case["expected"]["peak_double"], abs=1e-9)
            assert actual["sigma"] == pytest.approx(case["expected"]["sigma"], abs=1e-9)


def _independent_weighted_quadratic_gaussian(values: list[float]) -> tuple[float, float, float]:
    multiplier = 3 if len(values) == 3 else 2 if len(values) == 5 else 1
    count = 7 if len(values) == 3 else 9 if len(values) == 5 else len(values)
    samples: list[tuple[float, float]] = []
    for index in range(count):
        x = index / multiplier
        left = index // multiplier
        fraction = (index % multiplier) / multiplier
        weight = values[left] if fraction == 0 else values[left] + (values[left + 1] - values[left]) * fraction
        samples.append((x, weight))
    matrix = [[sum(weight * x ** (row + column) for x, weight in samples) for column in range(3)] for row in range(3)]
    vector = [sum(weight * math.log(weight) * x**row for x, weight in samples) for row in range(3)]
    augmented = [matrix[row] + [vector[row]] for row in range(3)]
    for column in range(3):
        pivot = max(range(column, 3), key=lambda row: abs(augmented[row][column]))
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        augmented[column] = [value / divisor for value in augmented[column]]
        for row in range(3):
            if row == column:
                continue
            factor = augmented[row][column]
            augmented[row] = [
                value - factor * pivot_value
                for value, pivot_value in zip(augmented[row], augmented[column], strict=True)
            ]
    a0, a1, a2 = (augmented[row][3] for row in range(3))
    sigma = math.sqrt(-0.5 / a2)
    center = -0.5 * a1 / a2
    peak = math.exp(a0 + 0.5 * center * a1)
    return center, peak, sigma


def test_s16_independent_gaussian_cross_check_and_legacy_peak_boundaries() -> None:
    golden = json.loads(
        (APP_ROOT.parent / "docs" / "acceptance-reports" / "S00" / "baseline" / "golden" / "legacy-gaussian.json").read_text(encoding="utf-8")
    )
    for case in golden["cases"]:
        if not case["expected"]["ok"]:
            continue
        center, peak, sigma = _independent_weighted_quadratic_gaussian(case["input"])
        product = legacy_gaussian(case["input"])
        assert product["center"] == pytest.approx(center, abs=1e-9)
        assert product["peak_height"] == pytest.approx(peak, abs=1e-9)
        assert product["sigma"] == pytest.approx(sigma, abs=1e-9)

    vectors = json.loads(
        (APP_ROOT.parent / "docs" / "acceptance-reports" / "S00" / "baseline" / "golden" / "legacy-signal-processing.json").read_text(
            encoding="utf-8"
        )
    )["peak_search"]
    checked = vectors[0]
    result = _search_peak(
        checked["values"],
        checked["initial_index"],
        len(checked["values"]),
        checked=True,
        lower_peak=checked["low_peak"],
        minimum_ratio=checked["low_ratio"],
    )
    assert (result["position"], result["peak"], result["minimum"]) == (
        checked["expected_index"],
        checked["expected_peak"],
        checked["expected_min"],
    )
    fallback = vectors[1]
    result = _search_peak(
        fallback["values"],
        fallback["initial_index"],
        len(fallback["values"]),
        checked=False,
        lower_peak=0,
        minimum_ratio=0,
    )
    assert (result["position"], result["peak"], result["minimum"]) == (
        fallback["expected_index"],
        fallback["expected_peak"],
        fallback["expected_min"],
    )
    tied = vectors[2]
    result = _search_peak(
        tied["values"], 0, len(tied["values"]), checked=False, lower_peak=0, minimum_ratio=0, maximum=True
    )
    assert (result["position"], result["peak"], result["minimum"]) == (
        tied["expected_index"],
        tied["expected_peak"],
        tied["expected_min"],
    )


def test_early_snapshot_band_references_are_checked_without_rewriting_history(tmp_path: Path) -> None:
    from backend.main import create_app
    from backend.modules.analysis.serialization import _json, _sha

    app = create_app(AppConfig(data_dir=tmp_path))
    runtime = app.state.runtime
    with TestClient(app) as client:
        credentials = {"username": "operator", "password": "correct-horse"}
        client.post("/api/v1/auth/bootstrap", json=credentials).raise_for_status()
        token = client.post("/api/v1/auth/login", json=credentials).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        _, ids = _seed(runtime.database)
        run = runtime.analysis_service().create_run({"acquisition_sample_ids": ids})
        snapshot = run["input_snapshot"]
        full = snapshot["samples"][0]["bands"][0]
        early = {key: full[key] for key in ("ccd_index", "points_count", "mean_sha256")}
        snapshot["samples"][0]["bands"][0] = early

        def store_snapshot():
            with runtime.database.write() as db:
                db.execute("UPDATE analysis_runs SET input_snapshot_json=?,input_sha256=? WHERE id=?",
                           (_json(snapshot), _sha(snapshot), run["id"]))

        store_snapshot()
        url = "/api/v1/analyses/runs"
        summaries = client.get("/api/v1/analyses/run-summaries", headers=headers).raise_for_status().json()
        assert summaries[0] == {key: run[key] for key in ("id", "name", "status")}
        detail_url = f'{url}/{run["id"]}'
        for item in (client.get(url, headers=headers).json()[0], client.get(detail_url, headers=headers).json()):
            assert item["input_snapshot"]["samples"][0]["bands"][0] == full
            assert item["input_sha256"] == _sha(snapshot)
        with runtime.database.read() as db:
            row = db.execute("SELECT input_snapshot_json,input_sha256 FROM analysis_runs WHERE id=?", (run["id"],)).fetchone()
            assert tuple(row) == (_json(snapshot), _sha(snapshot))

        early["mean_sha256"] = "0" * 64
        store_snapshot()
        for path in (url, detail_url):
            response = client.get(path, headers=headers)
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "analysis_snapshot_band_mismatch"
        # 旧详情不可用时仍能按 ID 翻页，列表不应读取旧谱图或依靠批次名称去重。
        newer = runtime.analysis_service().create_run({"acquisition_sample_ids": ids, "name": run["name"]})
        summary_url = "/api/v1/analyses/run-summaries"
        assert client.get(summary_url, params={"limit": 1}, headers=headers).json()[0]["id"] == newer["id"]
        assert client.get(summary_url, params={"before_id": newer["id"]}, headers=headers).json() == summaries
        assert client.get(summary_url, params={"before_id": run["id"]}, headers=headers).json() == []
        assert client.get(summary_url, params={"before_id": 0}, headers=headers).status_code == 422


def test_s16_multi_sample_profiles_internal_standards_and_replay(tmp_path: Path) -> None:
    database = Database(tmp_path / "analysis.sqlite3")
    version_id, sample_ids = _seed(database)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).analysis_service()
    candidates = service.options()["samples"]
    assert [sample["id"] for sample in candidates] == sample_ids
    assert [sample["acquisition_task_name"] for sample in candidates] == ["task-0", "task-1"]
    assert all(sample["method_version_id"] == version_id for sample in candidates)
    modern = _finish(
        service,
        service.create_run(
            {
                "name": "modern",
                "acquisition_sample_ids": sample_ids,
                "method_version_id": version_id,
                "calculation_profile": "modern_v1",
            }
        ),
    )
    assert modern["status"] == "completed"
    assert [sample["sample_name"] for sample in modern["samples"]] == ["S16-A", "S16-B"]
    assert modern["input_snapshot"]["method_version_id"] == version_id
    input_hashes = {sample["id"]: sample["input_sha256"] for sample in candidates}
    assert [(sample["id"], sample["result_sha256"]) for sample in modern["input_snapshot"]["samples"]] == [
        (sample_id, input_hashes[sample_id]) for sample_id in sample_ids
    ]
    assert [item["line_id"] for item in modern["samples"][0]["result_matrix"]] == [
        "A-none",
        "A-background",
        "A-gaussian",
    ]
    gaussian = next(item for item in modern["line_results"] if item["line_id"] == "A-gaussian")
    assert gaussian["gaussian_center"] == pytest.approx(1302, abs=1e-9)
    assert gaussian["gaussian_sigma"] is not None and gaussian["gaussian_area"] is not None
    assert gaussian["quantitative_signal"] == pytest.approx(gaussian["gaussian_area"] / 590.0)
    background = next(item for item in modern["line_results"] if item["line_id"] == "A-background")
    assert background["quantitative_signal"] == pytest.approx(100.0)
    aligned = next(item for item in modern["line_results"] if item["line_id"] == "A-none")
    assert aligned["peak_position"] == 902
    assert aligned["intermediates"]["reference_correction_points"] == 2

    legacy = _finish(
        service,
        service.create_run(
            {
                "name": "legacy",
                "acquisition_sample_ids": sample_ids[:1],
                "method_version_id": version_id,
                "calculation_profile": "legacy_2_0_2",
            }
        ),
    )
    legacy_gauss = next(item for item in legacy["line_results"] if item["line_id"] == "A-gaussian")
    single = lambda value: struct.unpack("<f", struct.pack("<f", value))[0]
    expected_peak = single(848.1213921230479)
    expected_net = single(expected_peak - single(10.0))
    expected_internal = single(single(600.0) - single(10.0))
    expected_quantitative = single(expected_net / expected_internal)
    assert legacy_gauss["peak_height"] == expected_peak
    assert legacy_gauss["net_signal"] == expected_net
    assert legacy_gauss["quantitative_signal"] == expected_quantitative
    assert legacy_gauss["quantitative_signal"] != pytest.approx(legacy_gauss["gaussian_area"] / 590.0)
    replay = _finish(
        service,
        service.create_run(
            {
                "name": "replay",
                "acquisition_sample_ids": sample_ids,
                "method_version_id": version_id,
                "calculation_profile": "modern_v1",
            }
        ),
    )
    assert replay["input_sha256"] == modern["input_sha256"]
    assert replay["result_sha256"] == modern["result_sha256"]


@pytest.mark.parametrize("height", [10, 70, 65535])
def test_internal_peak_only_allows_individual_review_with_usable_divisor(tmp_path, height):
    from backend.auth import AuthService

    database = Database(tmp_path / "invalid-internal.sqlite3")
    version_id, samples = _seed(database, internal_peak=height)
    AuthService(database).bootstrap("peak-reviewer", "correct-horse")
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    run = _finish(service, service.create_run({
        "name": "内标未达到阈值", "acquisition_sample_ids": samples[:1],
        "method_version_id": version_id, "calculation_profile": "legacy_2_0_2",
    }))
    assert run["status"] == "completed"
    qc = service.build_quality(run["id"])["quality"]["latest_snapshot"]
    assert not qc["publishable"]
    groups = {g["line_id"]: g for g in qc["groups"]}
    assert groups["A-none"]["statistics"]["effective_count"] == 1
    invalid = groups["A-gaussian"]
    assert invalid["members"][0]["invalid_internal_standard"]
    assert invalid["statistics"]["mean"] is None
    expected = "analysis_qc_peak_review" if height == 70 else "analysis_qc_internal_standard_invalid"
    assert invalid["warnings"][0]["code"] == expected
    with pytest.raises(AnalysisError) as blocked:
        service.decide_quality(run["id"], {
            "acquisition_task_id": invalid["acquisition_task_id"], "line_id": "A-gaussian",
            "action": "accept", "reason": "不能接受无效分母",
        })
    assert blocked.value.code == "analysis_qc_internal_standard_invalid"
    member = invalid["members"][0]
    review = {"acquisition_task_id": invalid["acquisition_task_id"], "line_id": "A-gaussian",
              "action": "accept", "reason": "核对内标", "confirm_peak_fallback": True,
              "line_result_id": member["line_result_id"], "qc_snapshot_id": qc["id"]}
    if height == 70:
        assert "内标 Fe" in member["peak_fallback"]
        accepted = service.decide_quality(run["id"], review, 1)["quality"]["latest_snapshot"]
        assert accepted["publishable"]
        ni = next(g for g in accepted["groups"] if g["line_id"] == "A-gaussian")
        assert ni["statistics"]["mean"] == member["value"] and ni["members"][0]["peak_confirmed"]
    else:
        assert not member.get("peak_fallback")
        with pytest.raises(AnalysisError) as failure:
            service.decide_quality(run["id"], review, 1)
        assert failure.value.code == "analysis_peak_review_invalid"


def test_s16_rechecks_stale_candidates_and_keeps_validation_order(tmp_path: Path) -> None:
    database = Database(tmp_path / "analysis-inputs.sqlite3")
    _, (first_id, second_id) = _seed(database)
    runtime = Runtime(AppConfig(data_dir=database.path.parent), database=database)
    service = runtime.analysis_service()
    options = service.options()["samples"]
    assert [item["id"] for item in options] == [first_id, second_id]

    runtime.acquisition_service().discard(options[1]["acquisition_task_id"], "样品异常")
    with database.write() as db:
        incomplete_id = db.execute(
            "INSERT INTO acquisition_samples(task_id, repeat_index, sample_kind, storage_mode, status, "
            "finalized, created_at, updated_at) "
            "SELECT task_id, 1, sample_kind, storage_mode, 'completed', 0, created_at, updated_at "
            "FROM acquisition_samples WHERE id=?",
            (first_id,),
        ).lastrowid

    assert [item["id"] for item in service.options()["samples"]] == [first_id]
    cases = [
        ([second_id, 99_999], {}, "analysis_sample_not_found", 404),
        ([incomplete_id, second_id], {"sample_names": []}, "analysis_sample_discarded", 409),
        ([incomplete_id], {"sample_names": []}, "analysis_sample_names_invalid", 422),
        ([incomplete_id], {}, "analysis_sample_not_finalized", 409),
    ]
    for ids, extra, code, status in cases:
        with pytest.raises(AnalysisError) as rejected:
            service.create_run({"acquisition_sample_ids": ids, **extra})
        assert (rejected.value.code, rejected.value.status_code) == (code, status)
    assert service.list_runs() == []


def test_custom_standards_from_queue_and_saved_normal_samples_use_the_bound_method(tmp_path: Path) -> None:
    from backend.modules.sample_queues import SampleQueueService

    database = Database(tmp_path / "custom-standards.sqlite3")
    points = [{"name": f"STD-{i:02}", "value": i, "active": True} for i in range(1, 5)]
    version_id, ids = _seed(database, copper_standards=points, sample_names=("std-01", "STD-02", "STD-03", "STD-04"))
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    analysis = runtime.analysis_service()
    original = analysis.create_run({"acquisition_sample_ids": ids})
    assert "sample_numbering" not in original["input_snapshot"]
    assert all(source["sample_kind"] == "normal" for source in original["sample_sources"])
    assert _finish(analysis, original)["status"] == "completed"
    run = analysis.build_quality(original["id"])
    groups = run["quality"]["latest_snapshot"]["groups"]
    assert all(group["sample_kind"] == "standard" for group in groups)
    copper = next(line for line in run["curves"]["lines"] if line["line_id"] == "A-none")
    assert len(copper["workspace"]["points"]) == 4
    assert all(point["original_intensity"] is not None for point in copper["workspace"]["points"])

    # Management samples, explicit analysis numbers and acquisition renames take precedence.
    with database.write() as db:
        db.execute("INSERT INTO acquisition_management_tasks SELECT task_id, ? FROM acquisition_samples WHERE id=?",
                   (utc_now(), ids[0]))
        db.execute("UPDATE acquisition_samples SET sample_kind='standard' WHERE id IN (?, ?)", ids[1:3])
    acquisition = runtime.acquisition_service()
    acquisition.rename(original["sample_sources"][2]["task_id"], ids[2], "UNKNOWN")
    copy = analysis.create_run({"acquisition_sample_ids": ids[:3], "sample_names": ["STD-01", "STD-02X", "UNKNOWN"]})
    assert _finish(analysis, copy)["status"] == "completed"
    changed = analysis.build_quality(copy["id"])["quality"]["latest_snapshot"]["groups"]
    assert all(group["sample_kind"] == "normal" for group in changed)
    assert {group["sample_name"] for group in changed if group["management_sample"]} == {"STD-01"}
    assert analysis.run(original["id"])["quality"]["latest_snapshot"]["groups"] == groups

    queue = SampleQueueService(database).create("ES", [{"pre_name": "std-01", "repeats": 2}], None)
    draft = acquisition.create_task({
        "method_id": original["method_id"], "method_version": original["method_version"],
        "queue_id": queue["id"], "queue_item_id": queue["items"][0]["id"],
    })
    assert draft["method_version_id"] == version_id
    assert draft["sample_kind"] == "standard" and draft["repeat_count"] == 2


def test_s16_run_sources_keep_same_named_tasks_separate_and_stay_in_run_scope(tmp_path: Path) -> None:
    database = Database(tmp_path / "analysis-sources.sqlite3")
    _, (first_id, second_id) = _seed(database)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).analysis_service()
    with database.write() as db:
        first_task, second_task = (
            db.execute("SELECT task_id FROM acquisition_samples WHERE id=?", (sample_id,)).fetchone()[0]
            for sample_id in (first_id, second_id)
        )
        db.execute("UPDATE acquisition_samples SET sample_name='D-同名' WHERE id IN (?, ?)", (first_id, second_id))
        db.execute("INSERT INTO acquisition_management_tasks VALUES (?, ?)", (second_task, utc_now()))
        blank_id, unrelated_id = [
            db.execute(
                "INSERT INTO acquisition_samples(task_id, repeat_index, sample_name, sample_kind, storage_mode, "
                "status, finalized, created_at, updated_at) VALUES (?, ?, ?, ?, 'averaged', 'completed', 1, ?, ?)",
                (first_task, repeat, name, kind, utc_now(), utc_now()),
            ).lastrowid
            for repeat, name, kind in [(1, "", "blank"), (2, "D-同名", "normal")]
        ]

    expected = [
        {"id": first_id, "task_id": first_task, "sample_name": "D-同名", "sample_kind": "normal", "management_sample": False},
        {"id": second_id, "task_id": second_task, "sample_name": "D-同名", "sample_kind": "normal", "management_sample": True},
    ]
    original = service.create_run({"acquisition_sample_ids": [first_id, second_id]})
    assert "sample_numbering" not in original["input_snapshot"]
    assert original["quality"]["latest_snapshot"] is None
    assert service.run(original["id"])["sample_sources"] == expected

    numbered = service.create_run({
        "acquisition_sample_ids": [first_id, blank_id, second_id],
        "sample_numbering": [
            {"name": "编号一", "repeats": 1}, {"name": "", "repeats": 0}, {"name": "编号二", "repeats": 1},
        ],
    })
    assert [item["acquisition_sample_id"] for item in numbered["samples"]] == [first_id, second_id]
    assert numbered["sample_sources"] == [
        *expected, {"id": blank_id, "task_id": first_task, "sample_name": "", "sample_kind": "blank", "management_sample": False},
    ]
    assert unrelated_id not in [item["id"] for item in numbered["sample_sources"]]
    assert "sample_sources" not in numbered["input_snapshot"]
    assert all("sample_sources" not in item for item in service.list_runs())


def test_monitor_observes_each_line_once_without_manual_decisions(tmp_path: Path) -> None:
    db = Database(tmp_path / "monitor.sqlite3")
    version, samples = _seed(db)
    service = Runtime(AppConfig(data_dir=tmp_path), database=db).analysis_service()
    inputs = {"acquisition_sample_ids": samples[:2], "method_version_id": version}
    ordinary = service.start(service.create_run(inputs)["id"])
    while ordinary["status"] == "running":
        ordinary = service.step(ordinary["id"])
    assert ordinary["status"] == "completed"
    run_id = service.start(service.create_run(inputs)["id"])["id"]
    shown = service.step(run_id, monitor=True)
    for index, line in enumerate(ordinary["line_results"]):
        point = shown["checkpoint"]
        assert point["status"] == "pending" and len(shown["line_results"]) == index
        assert (point["sample_position"], point["line_id"]) == (line["sample_position"], line["line_id"])
        shown = service.step(run_id, monitor=True, observed_checkpoint_id=point["id"])
        with pytest.raises(AnalysisError) as stale:
            service.step(run_id, monitor=True, observed_checkpoint_id=point["id"])
        assert stale.value.code == "analysis_checkpoint_changed"
    assert shown["status"] == "completed" and not shown["interventions"]
    assert shown["result_sha256"] == ordinary["result_sha256"]
    assert [row["result_sha256"] for row in shown["line_results"]] == [
        row["result_sha256"] for row in ordinary["line_results"]]


def test_s16_slow_checkpoint_adjust_continue_cancel_and_timeout(tmp_path: Path) -> None:
    database = Database(tmp_path / "slow.sqlite3")
    version_id, sample_ids = _seed(database)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).analysis_service()
    run = service.create_run(
        {
            "name": "slow",
            "acquisition_sample_ids": sample_ids[:1],
            "method_version_id": version_id,
            "slow_mode": True,
            "intervention_timeout_seconds": 60,
        }
    )
    service.start(run["id"])
    paused = service.step(run["id"])
    assert paused["status"] == "paused" and paused["line_results"] == []
    current = service.intervene(run["id"], "discard", None, "采用自动参考线")
    assert current["line_results"][0]["line_id"] == "reference-baseline"
    current = service.step(run["id"])
    adjusted = current["checkpoint"]["automatic_position"] + 1
    current = service.intervene(run["id"], "accept", adjusted, "人工复核后向长波移动 1 点")
    assert current["line_results"][-1]["peak_position"] == adjusted
    assert current["interventions"][-1]["before_position"] != current["interventions"][-1]["after_position"]
    for _ in range(20):
        if current["status"] == "completed":
            break
        current = service.step(run["id"])
        if current["status"] == "paused":
            current = service.intervene(run["id"], "discard", None, "后续谱线采用自动定位")
    assert current["status"] == "completed"
    with database.read() as db:
        details = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT details_json FROM audit_events WHERE action='analysis.intervention.accept'"
            ).fetchall()
        ]
    assert details[-1]["reason"] == "人工复核后向长波移动 1 点"
    assert details[-1]["after_ccd_point"] == adjusted + 1
    assert details[-1]["before_ccd_point"] == adjusted

    cancelled = service.create_run(
        {"name": "cancel", "acquisition_sample_ids": sample_ids[:1], "method_version_id": version_id, "slow_mode": True}
    )
    service.start(cancelled["id"])
    service.step(cancelled["id"])
    cancelled = service.cancel(cancelled["id"])
    assert cancelled["status"] == "cancelled" and cancelled["line_results"] == []

    timeout = service.create_run(
        {
            "name": "timeout",
            "acquisition_sample_ids": sample_ids[:1],
            "method_version_id": version_id,
            "slow_mode": True,
            "intervention_timeout_seconds": 1,
        }
    )
    service.start(timeout["id"])
    service.step(timeout["id"])
    with database.write() as db:
        db.execute(
            "UPDATE analysis_checkpoints SET deadline_at='2000-01-01T00:00:00+00:00' WHERE run_id=? AND status='pending'",
            (timeout["id"],),
        )
    timeout = service.step(timeout["id"])
    assert timeout["status"] == "failed" and timeout["failure_code"] == "analysis_intervention_timeout"
    assert timeout["line_results"] == []


@pytest.mark.parametrize("action", ["accept", "discard"])
def test_slow_review_cannot_apply_to_a_new_or_expired_checkpoint(tmp_path, action):
    database = Database(tmp_path / "checkpoint.sqlite3")
    version_id, sample_ids = _seed(database)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    run_id = service.create_run({"acquisition_sample_ids": sample_ids[:1],
                                 "method_version_id": version_id, "slow_mode": True})["id"]
    service.start(run_id)
    checkpoint = service.step(run_id)["checkpoint"]
    automatic = checkpoint["automatic_position"]
    with pytest.raises(AnalysisError) as stale:
        service.intervene(run_id, action, automatic, "错误检查点", checkpoint_id=checkpoint["id"] + 1)
    assert stale.value.code == "analysis_checkpoint_changed"
    search = checkpoint["candidate"]["intermediates"]["search"]
    if action == "accept":
        with pytest.raises(AnalysisError) as outside:
            service.intervene(run_id, action, search["window_end"] + 1, "窗口外")
        assert outside.value.code == "analysis_adjustment_outside_window"
    assert service.run(run_id)["status"] == "paused"
    with database.write() as db:
        db.execute("UPDATE analysis_checkpoints SET deadline_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                   (checkpoint["id"],))
    ended = service.intervene(run_id, action, automatic, "超时复核", checkpoint_id=checkpoint["id"])
    assert ended["status"] == "failed" and ended["failure_code"] == "analysis_intervention_timeout"
    assert ended["checkpoint"]["status"] == "cancelled" and ended["checkpoint"]["resolved_at"]
    assert ended["line_results"] == ended["interventions"] == []
    assert service.run(run_id)["status"] == "failed"
    with pytest.raises(AnalysisError) as repeated:
        service.intervene(run_id, action, automatic, "再次点击")
    assert repeated.value.code == "analysis_checkpoint_missing"
    with database.read() as db:
        assert db.execute("SELECT count(*) FROM audit_events WHERE action='analysis.run.failed' AND target_id=?",
                          (run_id,)).fetchone()[0] == 1


def test_s16_failure_has_stable_code_intermediates_and_immutable_results(tmp_path: Path) -> None:
    database = Database(tmp_path / "failure.sqlite3")
    version_id, sample_ids = _seed(database, flat_gaussian=True)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).analysis_service()
    failed = _finish(
        service,
        service.create_run({"name": "fail", "acquisition_sample_ids": sample_ids[:1], "method_version_id": version_id}),
    )
    assert failed["status"] == "failed"
    assert failed["failure_code"] == "analysis_gaussian_fit_failed"
    assert failed["failure_details"]["values"] == [10.0] * 5
    assert all(item["line_id"] != "A-gaussian" for item in failed["line_results"])
    with pytest.raises(sqlite3.IntegrityError):
        with database.write() as db:
            db.execute("UPDATE analysis_line_results SET peak_height=0 WHERE run_id=?", (failed["id"],))


def test_intensity_pdf_export_and_print_share_one_render(tmp_path, monkeypatch):
    import base64
    from importlib import import_module

    from tests.test_spec_gap_closure import _sample_chain

    _, runtime, _, _, _, _, run = _sample_chain(tmp_path)
    output = import_module('backend.modules.analysis.intensity_output')
    calls = []
    pdf = b'%PDF-shared'
    job = {'status': 'submitted'}

    def settings(_service):
        calls.append('settings')
        return {'printing': {'default_printer': 'chosen'}}

    def render(*args):
        calls.append('render')
        return pdf

    def dispatch(content, _directory, printer):
        assert content is pdf
        assert printer == 'chosen'
        calls.append('print')
        return job

    monkeypatch.setattr(output.AppService, 'get_settings', settings)
    monkeypatch.setattr(output, 'table_pdf', render)
    monkeypatch.setattr(output, 'dispatch_table', dispatch)
    result = runtime.analysis_service().intensity_output(run['id'], {'export_format': 'pdf', 'print_intensity': True}, 1)
    assert calls == ['settings', 'render', 'print']
    assert result['print_job'] == job
    assert [entry['filename'] for entry in result['files']] == [f"analysis-{run['id']}-intensity.pdf"]
    assert base64.b64decode(result['files'][0]['content_base64']) == pdf


def test_s16_api_permissions_and_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPECTRUM_DATA_DIR", str(tmp_path))
    import backend.config as config_module
    import backend.main as main_module

    test_config = config_module.AppConfig(data_dir=tmp_path)
    application = main_module.create_app(test_config)
    runtime = application.state.runtime
    with TestClient(application) as client:
        assert client.get("/api/v1/analyses/options").status_code == 401
        assert (
            client.post(
                "/api/v1/auth/bootstrap", json={"username": "operator", "password": "correct-horse"}
            ).status_code
            == 201
        )
        token = client.post("/api/v1/auth/login", json={"username": "operator", "password": "correct-horse"}).json()[
            "access_token"
        ]
        headers = {"Authorization": f"Bearer {token}"}
        version_id, sample_ids = _seed(runtime.database)
        created = client.post(
            "/api/v1/analyses/runs",
            headers=headers,
            json={"name": "api", "acquisition_sample_ids": sample_ids[:1], "method_version_id": version_id},
        )
        assert created.status_code == 201
        run_id = created.json()["id"]
        sources = created.json()["sample_sources"]
        assert [sample["id"] for sample in sources] == sample_ids[:1]
        detail = client.get(f"/api/v1/analyses/runs/{run_id}", headers=headers)
        assert detail.status_code == 200 and detail.json()["sample_sources"] == sources
        run_url = f"/api/v1/analyses/runs/{run_id}"
        started = client.post(f"{run_url}/start", headers=headers,
                              json={'calibration': operator_calibration(client, run_url, headers)})
        assert started.status_code == 200 and started.json()["sample_sources"] == sources
        listed = client.get("/api/v1/analyses/runs", headers=headers)
        assert listed.status_code == 200 and "sample_sources" not in listed.json()[0]
        capability = next(
            item for item in client.get("/api/v1/capabilities").json()["capabilities"] if item["key"] == "analysis"
        )
        assert {"analysis.read", "analysis.execute", "analysis.intervene"}.issubset(capability["permissions"])
        # Execution alone cannot open or consume an intervention checkpoint.
        from dataclasses import replace
        from backend.api.dependencies import require_session
        session = runtime.auth_service.get_session(token)
        application.dependency_overrides[require_session] = lambda: replace(
            session, permissions=frozenset({"analysis.read", "analysis.execute"}))
        for payload in ({"monitor": True}, {"observed_checkpoint_id": 1}):
            assert client.post(f"{run_url}/step", headers=headers, json=payload).status_code == 403
        ordinary = client.post(f"{run_url}/step", headers=headers)
        assert ordinary.status_code == 200 and len(ordinary.json()["line_results"]) == 1
        application.dependency_overrides.clear()
