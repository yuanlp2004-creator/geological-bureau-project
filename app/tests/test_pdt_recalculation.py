"""PDT imports can retain valid method standards without any analysis run."""
import hashlib
import json
import struct

import pytest

from backend.db import utc_now
from backend.modules.postprocessing import PostProcessingError
from tests.test_s18_postprocessing import _fixture


def _segmented_source(tmp_path):
    database, service = _fixture(tmp_path)
    now = utc_now()
    points = [{"name": f"S{i}", "value": i * 2, "intensity_valid": True,
               "original_intensity": i, "adjusted_intensity": i} for i in range(1, 5)]
    method = {
        "legacy_migration": {"legacy_method_id": 24, "evidence": {
            "primary": {"ExpSegMode": True},
            "lines": [{"normalized_id": "Ag", "exposure_start_frame": 5, "exposure_end_frame": 10}]}},
        "conditions": {"storage_profile": "legacy_specdirect_202", "legacy_exposure_mode": False,
                       "frame_count": 15, "angle_exposures": [{"storage_mode": "full_interval"}]},
        "lines": [
            {"id": "Ag", "element": "Ag", "line_type": "analysis", "enabled": True,
             "wavelength_nm": 328.0683, "internal_standard_mode": "line", "internal_standard_line_id": "Ge",
             "standard_points": points},
            {"id": "Ge", "element": "Ge", "line_type": "internal_standard", "enabled": True,
             "wavelength_nm": 326.9494},
        ],
    }
    payload = {
        "method_legacy_id": 24, "method_target_id": 1, "line_count": 4, "band_count": 1, "header": 0x0A73,
        "lines": [{"element": e, "wavelength_nm": w, "back": 1}
                  for e, w in [("基线", 253.65), ("Ge", 326.9494), ("Ge", 326.9494), ("Ag", 328.0683)]],
        "exposure_segments": [{"left": l, "right": r} for l, r in [(1, 15), (1, 15), (5, 10), (5, 10)]],
        "sample_rows": [{"name": "sample"}],
    }
    blob = struct.pack("<8f", 100, 1, 80, 5, 12, 2, 33, 3)
    with database.write() as db:
        db.execute("INSERT INTO methods(id,name,description,work_type,status,created_at,updated_at) "
                   "VALUES (1,'pdt','','analysis','active',?,?)", (now, now))
        db.execute("INSERT INTO method_versions(id,method_id,version,state,payload_json,created_at) "
                   "VALUES (1,1,1,'published',?,?)", (json.dumps(method), now))
        db.execute("INSERT INTO result_migration_runs(id,fingerprint,format,status,source_json,parser_json,"
                   "staging_json,report_json,created_at,updated_at) "
                   "VALUES ('pdt','original','pdt','committed','{}','{}','{}','{}',?,?)", (now, now))
        db.execute("INSERT INTO result_matrices(import_run_id,source_sha256,record_index,format,payload_json,"
                   "matrix_blob,matrix_sha256) VALUES ('pdt','original',0,'pdt',?,?,?)",
                   (json.dumps(payload), blob, hashlib.sha256(blob).hexdigest()))
    return database, service, method, payload, blob


def test_pdt_method_fit_restores_intervals_matches_permuted_rows_and_freezes_points(tmp_path):
    database, service, method, payload, blob = _segmented_source(tmp_path)
    options = service.recalculation_options()
    assert options["sources"][0]["pdt_versions"] == [1]
    curve, = options["curve_snapshots"]
    assert curve["curve_source"] == "method_standards"
    key = curve["id"]
    request = {"source_record_ids": ["result:1"], "method_version_id": 1, "curve_snapshot_ids": [key]}
    result = service.recalculate(request)
    assert result["status"] == "completed"
    source, = result["result"]["sources"]
    assert source["pdt_mapping"] == {"exposure_restored": True, "source_indices": [0, 3, 1, 2]}
    assert source["lines"][0]["quantitative_signal"] == 3
    assert source["lines"][0]["calculated_value"] == pytest.approx(6)
    assert service.recalculate(request)["id"] == result["id"]
    draft = {"fit_mode": "linear", "coordinate_type": "normal",
             "points": [{"point_index": 1, "adjusted_intensity": 2.5, "active": True}]}
    variant = service.recalculate({**request, "curve_drafts": {key: draft}})
    assert variant["status"] == "completed" and variant["id"] != result["id"]
    assert variant["result"]["curve_variants"][str(key)]["points"][1]["adjusted_intensity"] == 2.5
    assert service.recalculation_curve(key)["snapshot"]["points"][1]["adjusted_intensity"] == 2
    with database.read() as db:
        assert db.execute("SELECT count(*) FROM analysis_curve_snapshots").fetchone()[0] == 0
        assert json.loads(db.execute("SELECT payload_json FROM method_versions").fetchone()[0]) == method
    with pytest.raises(PostProcessingError, match="仅用于旧版 PDT"):
        service.recalculate({**request, "calculation_profile": "modern_v1"})
    payload["exposure_segments"][2] = payload["exposure_segments"][1]
    row = {"format": "pdt", "source_sha256": "original", "payload_json": json.dumps(payload), "matrix_blob": blob}
    with pytest.raises(PostProcessingError, match="无法唯一对应"):
        service._recalculate_legacy_result(row, method, {}, "legacy_2_0_2")


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_same_legacy_key_rechecks_every_imported_layout_in_both_orders(tmp_path, order):
    from copy import deepcopy
    from backend.modules.legacy_migration import LegacyMigrationService
    from backend.modules.result_migration import ResultMigrationService
    from tests.test_s09_result_migration import source_file

    database, service, method, payload, _ = _segmented_source(tmp_path)
    now = utc_now()
    other = deepcopy(method)
    other['lines'][0]['wavelength_nm'] = 250.123
    with database.write() as db:
        db.execute("INSERT INTO methods(id,name,description,work_type,status,created_at,updated_at) "
                   "VALUES (2,'second','','analysis','active',?,?)", (now, now))
        db.execute("INSERT INTO method_versions(id,method_id,version,state,payload_json,created_at) "
                   "VALUES (2,2,1,'published',?,?)", (json.dumps(other), now))
        for identifier in order:
            name = f'library-{identifier}'
            db.execute("INSERT INTO legacy_migration_runs(id,fingerprint,status,source_files_json,reader_json,"
                       "staging_json,report_json,created_at,updated_at) VALUES (?,?,'committed','[]','{}','{}','{}',?,?)",
                       (name, name, now, now))
            db.execute("INSERT INTO legacy_import_entities(run_id,source_sha256,entity_type,legacy_key,target_id,"
                       "payload_sha256,details_json,created_at) VALUES (?,?,'method','24',?,'hash','{}',?)",
                       (name, name, identifier, now))
        # A historical load pinned the most recently imported key, although its layout differs.
        db.execute("UPDATE result_matrices SET payload_json=?", (json.dumps(payload | {'method_target_id': 2}),))
    assert LegacyMigrationService(database).resolve_method_id(24) is None
    sample = tmp_path / 'original.pdt'
    sample.write_bytes(source_file('pdt').read_bytes())
    stage = ResultMigrationService(database).stage(str(sample), None)
    assert stage['staging']['records'][0]['method_match_status'] == 'ambiguous'
    options = service.recalculation_options()
    assert options['sources'][0]['pdt_versions'] == [1]
    assert options['sources'][0]['method_id'] is None
    key = options['curve_snapshots'][0]['id']
    req = {'source_record_ids': ['result:1'], 'method_version_id': 1, 'curve_snapshot_ids': [key]}
    assert service.recalculate(req)['status'] == 'completed'
    with database.write() as db:
        db.execute("INSERT INTO method_versions(id,method_id,version,state,payload_json,created_at) "
                   "VALUES (3,2,2,'published',?,?)", (json.dumps(method), now))
    assert set(service.recalculation_options()['sources'][0]['pdt_versions']) == {1, 3}


def test_older_pdt_pages_and_integrity_use_committed_metadata(tmp_path):
    from backend.modules.result_migration import ResultMigrationService, ResultMigrationError
    database, service, _, payload, blob = _segmented_source(tmp_path)
    with database.write() as db:
        for number, fmt in enumerate(['pdt', 'pdt', 'dat'], 2):
            db.execute("INSERT INTO result_matrices(import_run_id,source_sha256,record_index,format,payload_json,"
                       "matrix_blob,matrix_sha256) VALUES ('pdt',?,0,?,?,?,?)",
                       (str(number), fmt, json.dumps(payload), blob, hashlib.sha256(blob).hexdigest()))
        tables = ResultMigrationService.intensity_tables(db, [1])
        header = tables[0]['table'][0]
        assert len(header) == len(set(header)) and header[3].endswith('[1–15 帧] 峰值')
        assert header[5].endswith('[5–10 帧] 峰值')
        payload['lines'][1]['wavelength_nm'] += 0.000001
        db.execute('UPDATE result_matrices SET payload_json=? WHERE id=2', (json.dumps(payload),))
    with pytest.raises(PostProcessingError, match='相同谱线布局'):
        service.intensity_table([1, 2], 'txt')
    first = service.recalculation_options(1)
    assert [s['id'] for s in first['sources']] == ['result:3']
    second = service.recalculation_options(1, page='results', before_result=first['next_result'])
    assert second['sources'][0]['id'] == 'result:2'
    focused = service.recalculation_options(1, focus_result=1)
    assert [s['id'] for s in focused['sources']] == ['result:1', 'result:3']
    assert focused['next_result'] == 3
    with database.write() as db:
        db.execute("UPDATE result_matrices SET matrix_blob=? WHERE id=1", (struct.pack('<f', 4095) + blob[4:],))
        with pytest.raises(ResultMigrationError, match='哈希'):
            ResultMigrationService.intensity_tables(db, [1])
    req = {'source_record_ids': ['result:1'], 'method_version_id': 1,
           'curve_snapshot_ids': [focused['curve_snapshots'][0]['id']]}
    blocked = service.recalculate(req)
    assert blocked['status'] == 'blocked'
    assert blocked['result']['blocked'][0]['code'] == 'intensity_pdt_integrity'
