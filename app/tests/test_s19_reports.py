from __future__ import annotations

import base64
import hashlib
import io
import json
import struct
import sys
from xml.etree import ElementTree
from pathlib import Path

import pytest
from pypdf import PdfReader

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from backend.runtime import Runtime
from backend.config import AppConfig
from backend.db import Database, utc_now
from backend.modules.reports import ReportError, ReportService
from backend.modules.reports.rendering import _table
from backend.modules.reports.values import _sha
from backend.printing import SystemPrinters
from backend.modules.method_printing import MethodPrintService


def test_report_uses_driver_paper_and_legacy_font_size(tmp_path):
    from backend.modules.reports.rendering import _pdf
    database, run_id = _seed(tmp_path, result_count=3)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).reports_service()
    report = service.create({'analysis_run_ids':[run_id], 'template_key':'analysis-standard',
                             'arrangement':'standard', 'filters':{}}, None)
    report['printing'] = {'paper':'win:11:1480:2100', 'orientation':'landscape', 'font_size_pt':13,
                          'samples_per_page':2}
    content, pages = _pdf(report)
    document = PdfReader(io.BytesIO(content))
    assert len(document.pages) == pages and pages >= 2
    assert float(document.pages[0].mediabox.width) == pytest.approx(210*72/25.4, abs=.01)
    assert float(document.pages[0].mediabox.height) == pytest.approx(148*72/25.4, abs=.01)
    assert 'S19 sample 03' in ''.join(page.extract_text() for page in document.pages)


@pytest.fixture(autouse=True)
def isolated_print_adapter(monkeypatch):
    monkeypatch.setattr(SystemPrinters, '_system_printers', staticmethod(lambda: [
        {'name':'test-system-printer','display_name':'Test Windows printer','virtual':False,'system':True,'default':True}]))
    monkeypatch.setattr(SystemPrinters, 'dispatch_pdf', staticmethod(lambda *args: {'status':'queued'}))


def test_report_inputs_use_callers_transaction_and_detach(tmp_path, monkeypatch):
    database, run_id = _seed(tmp_path)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    with database.write() as db:
        db.execute("UPDATE analysis_runs SET name='transaction-local name' WHERE id=?", (run_id,))
        reader = runtime.analysis_service().bind_report_inputs(db)
        def forbidden(*args, **kwargs):
            raise AssertionError("report reader opened another connection")
        with monkeypatch.context() as patch:
            patch.setattr(database, "read", forbidden)
            patch.setattr(database, "write", forbidden)
            run = reader.run(run_id)
            snapshot = reader.latest_results(run_id)
            payload = reader.method_payload(run["method_version_id"])
    assert run["name"] == "transaction-local name"
    assert snapshot.merge_id is not None
    assert snapshot.rows()[0]["values"]
    assert payload["lines"][0]["unit"] == "ug/g"


def _seed(
    tmp_path: Path, result_count: int = 1, *, decimal_places: int = 2, unit: str = "ug/g", base_value: float = 42.75,
    ranges: dict[int, dict] | None = None, numbers: list[dict] | None = None,
) -> tuple[Database, int]:
    database = Database(tmp_path / "reports.sqlite3")
    database.initialize()
    now = utc_now()
    with database.write() as db:
        profile = db.execute("SELECT id FROM device_profiles LIMIT 1").fetchone()[0]
        layout = db.execute("SELECT id FROM ccd_layouts WHERE name='default'").fetchone()[0]
        method_id = db.execute(
            (
                "INSERT INTO methods(name, description, work_type, status, current_version, "
                "created_at, updated_at) VALUES ('S19 test method', '', 'spectral', 'active', 1, "
                "?, ?)"
            ),
            (now, now),
        ).lastrowid
        payload = {
            "lines": [
                {
                    "id": "Fe-line",
                    "line_type": "analysis",
                    "element": "Fe",
                    "wavelength_nm": 248.3,
                    "enabled": True,
                    "unit": unit,
                    "decimal_places": decimal_places,
                }
            ]
        }
        version_id = db.execute(
            (
                "INSERT INTO method_versions(method_id, version, state, payload_json, "
                "validation_errors_json, created_at) VALUES (?, 1, 'published', ?, '[]', ?)"
            ),
            (method_id, json.dumps(payload), now),
        ).lastrowid
        task_id = db.execute(
            (
                "INSERT INTO acquisition_tasks(task_kind,name,status,device_profile_id,ccd_layout"
                "_id,method_version_id,method_id,method_version,sample_name,sample_kind,naming_mo"
                "de,storage_mode,repeat_count,burn_frame_count,dark_frame_count,countdown_seconds"
                ",countdown_remaining,pre_excitation_seconds,sampling_period_seconds,burn_cycle_s"
                "econds,dark_cycle_seconds,ccd_indices_json,created_at,updated_at) VALUES "
                "('sample','S19 task','completed',?,?,?,?,1,'S19 "
                "sample','normal','pre_recorded','averaged',1,1,0,0,0,0,1,1,1,'[0]',?,?)"
            ),
            (profile, layout, version_id, method_id, now, now),
        ).lastrowid
        sample_id = db.execute(
            (
                "INSERT INTO acquisition_samples(task_id,repeat_index,sample_name_original,sample"
                "_name,sample_kind,storage_mode,status,finalized,result_sha256,created_at,complet"
                "ed_at,updated_at) VALUES (?,0,'S19 sample','S19 "
                "sample','normal','averaged','completed',1,'sample-hash',?,?,?)"
            ),
            (task_id, now, now, now),
        ).lastrowid
        run_id = db.execute(
            (
                "INSERT INTO analysis_runs(name,status,method_id,method_version_id,method_version"
                ",calculation_profile,slow_mode,intervention_timeout_seconds,input_snapshot_json,"
                "input_sha256,created_at,updated_at) VALUES ('S19 "
                "run','completed',?,?,1,'modern_v1',0,300,?,'run-hash',?,?)"
            ),
            (method_id, version_id, json.dumps({'samples': numbers} if numbers else {}), now, now),
        ).lastrowid
        db.execute(
            (
                "INSERT INTO analysis_run_samples(run_id,position,acquisition_sample_id,sample_na"
                "me,input_sha256,result_matrix_json,result_sha256,completed_at) VALUES "
                "(?,0,?,'S19 sample','sample-input','[]','sample-result',?)"
            ),
            (run_id, sample_id, now),
        )
        db.execute(
            (
                "INSERT INTO analysis_line_results(run_id,sample_position,line_position,line_id,l"
                "ine_type,element,wavelength_nm,ccd_index,expected_position,peak_position,peak_he"
                "ight,background,net_signal,quantitative_signal,calculation_profile,intermediates"
                "_json,result_sha256,created_at) VALUES (?,0,0,'Fe-line','analysis','Fe',248.3,0,"
                "10,10,20,1,19,12.5,'modern_v1','{}','line-hash',?)"
            ),
            (run_id, now),
        )
        qc_id = db.execute(
            (
                "INSERT INTO analysis_qc_snapshots(run_id,sequence,groups_json,publishable,result"
                "_sha256,created_at) VALUES (?,1,'[]',1,'qc-hash',?)"
            ),
            (run_id, now),
        ).lastrowid
        adjustment = db.execute(
            (
                "INSERT INTO analysis_curve_adjustment_sets(run_id,line_id,qc_snapshot_id,sequenc"
                "e,fit_mode,coordinate_type,points_json,workspace_sha256,created_at) VALUES "
                "(?,'Fe-line',?,1,'linear','normal','[]','adjustment-hash',?)"
            ),
            (run_id, qc_id, now),
        ).lastrowid
        db.execute(
            (
                "INSERT INTO analysis_curve_snapshots(id,run_id,line_id,qc_snapshot_id,adjustment"
                "_set_id,sequence,fit_mode,coordinate_type,points_json,fit_json,diagnostics_json,"
                "chart_json,publishable,result_sha256,created_at) VALUES "
                "(701,?,'Fe-line',?,?,1,'linear','normal','[]','{}','{}','[]',1,'curve-hash',?)"
            ),
            (run_id, qc_id, adjustment, now),
        )
        db.execute(
            "INSERT INTO analysis_active_curves(run_id,line_id,curve_snapshot_id,updated_at) VALUES (?,'Fe-line',701,?)",
            (run_id, now),
        )
        merged = [
            {
                "acquisition_task_id": int(task_id),
                "sample_name": numbers[index]["name"] if numbers else f"S19 sample {index + 1:02d}",
                **({"sample_group_position": index} if numbers else {}),
                "sample_kind": "normal",
                "values": [
                    {
                        "element": "Fe",
                        "line_id": "Fe-line",
                        "wavelength_nm": 248.3,
                        "curve_snapshot_id": 701,
                        "value": base_value + index,
                        "intensity": 12.5,
                        "candidate_count": 1,
                        **(ranges or {}).get(index, {}),
                    }
                ],
            }
            for index in range(result_count)
        ]
        db.execute(
            (
                "INSERT INTO analysis_result_merges(run_id,sequence,curve_snapshot_ids_json,resul"
                "ts_json,result_sha256,created_at) VALUES (?,1,'[701]',?,'merge-hash',?)"
            ),
            (run_id, json.dumps(merged), now),
        )
    return database, int(run_id)


def test_dat_axes_and_equal_names_survive_transposition_filter_and_export(tmp_path):
    database = Database(tmp_path / "reports.sqlite3")
    database.initialize()
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.reports_service()
    data = struct.pack("<Hd2h", 0x0A64, 42000, 4, 2)
    data += b"".join(struct.pack("<11p", name) for name in (b"T2", b"T1", b"T2", b"T10"))
    data += struct.pack("<5p5p2h8f", b"Sn", b"Ag", 2, 2, 101, 102, 103, 104, 201, 202, 203, 204)
    path = tmp_path / "names.dat"
    path.write_bytes(data)
    migration = runtime.result_migration_service()
    migration.commit(migration.stage(str(path), None)["id"], None)
    payload = {"legacy_result_ids": [1], "report_number": "DAT-1"}
    report = service.create(payload)
    expected = [["样品号", "Sn", "Ag"], ["T2（第1组）", "101.00", "201.00"], ["T1", "102.00", "202.00"],
                ["T2（第2组）", "103.00", "203.00"], ["T10", "104.00", "204.00"]]
    assert _table(report["model"]) == expected
    assert [row["sample_name"] for row in report["model"]["rows"][::2]] == ["T2", "T1", "T2", "T10"]
    assert "T2（第2组）" in service.preview(report["id"])
    service.confirm(report["id"])
    for fmt in ("excel", "csv", "pdf"):
        result = service.export(report["id"], {"format": fmt, "download": True})
        raw = base64.b64decode(result["content_base64"])
        text = PdfReader(io.BytesIO(raw)).pages[0].extract_text() if fmt == "pdf" else raw.decode("utf8")
        assert text.index("101.00") < text.index("102.00") < text.index("103.00") < text.index("104.00")
        assert "T2（第1组）" in text and "T2（第2组）" in text
    swapped = service.create({**payload, "arrangement": "exchange"})
    assert _table(swapped["model"]) == list(map(list, zip(*expected)))
    filtered = service.create({**payload, "arrangement": "exchange", "table_layout": "detail",
                               "filters": {"sample_name": " T2 "}})
    assert [row[1:5] for row in _table(filtered["model"])[1:]] == [
        ["Sn", "T2（第1组）", None, "101.00"], ["Sn", "T2（第2组）", None, "103.00"],
        ["Ag", "T2（第1组）", None, "201.00"], ["Ag", "T2（第2组）", None, "203.00"]]
    assert path.read_bytes() == data

    collision = data.replace(struct.pack("<11p", b"T2"), struct.pack("<11p", b"A"))
    collision = collision.replace(struct.pack("<11p", b"T1"), struct.pack("<11p", "A（第1组）".encode("gb18030")))
    path = tmp_path / "collision.dat"
    path.write_bytes(collision)
    migration.commit(migration.stage(str(path), None)["id"], None)
    other = service.create({"legacy_result_ids": [2], "filters": {"element": " Sn "}})
    table = _table(other["model"])
    assert table[0] == ["样品号", "Sn"]
    assert table[2] == ["A（第1组）", "102.00"]
    assert len(set(row[0] for row in table[1:])) == 4


def test_repeated_dat_elements_require_detail_even_for_older_drafts(tmp_path):
    database = Database(tmp_path / "reports.sqlite3")
    database.initialize()
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.reports_service()
    raw = struct.pack("<Hd2h11p5p5p2h2f", 0x0A64, 42000, 1, 2, b"T\x0b2", b"Sn", b"Sn", 2, 2, 101, 201)
    path = tmp_path / "duplicate.dat"
    path.write_bytes(raw)
    migration = runtime.result_migration_service()
    migration.commit(migration.stage(str(path), None)["id"], None)
    payload = {"legacy_result_ids": [1]}
    with pytest.raises(ReportError) as invalid:
        service.create(payload)
    assert invalid.value.code == "report_matrix_ambiguous" and invalid.value.status_code == 422
    assert "完整明细长表" in invalid.value.message and not service.list()
    detail = service.create({**payload, "table_layout": "detail"})
    assert [row["calculated_value"] for row in detail["model"]["rows"]] == [101, 201]
    assert detail["model"]["rows"][0]["sample_name"] == "T\x0b2"
    service.confirm(detail["id"])
    result = service.export(detail["id"], {"format": "excel", "download": True})
    raw_excel = base64.b64decode(result["content_base64"])
    assert "质控状态 旧文件未提供" in "".join(ElementTree.fromstring(raw_excel).itertext())
    other = runtime.postprocessing_service().export({
        "kind": "result_matrix", "record_ids": ["result:1"], "format": "excel", "output_directory": str(tmp_path)
    })
    for content in [raw_excel, Path(other["path"]).read_bytes()]:
        cells = list(ElementTree.fromstring(content).itertext())
        assert "T\\u000B2" in cells and any(v.startswith("101.") for v in cells) and any(v.startswith("201.") for v in cells)
    assert path.read_bytes() == raw
    # Insert a draft in the pre-fix shape. Published models are immutable.
    model = {**detail["model"], "table_layout": "legacy_matrix"}
    digest = _sha({"template": detail["template_key"], "version": detail["template_version"], "model": model})
    with database.write() as db:
        draft_id = db.execute(
            "INSERT INTO reports(report_number,version,template_id,source_run_ids_json,filter_json,arrangement,"
            "model_json,model_sha256,status,created_at,updated_at) SELECT report_number,version+1,template_id,"
            "source_run_ids_json,filter_json,arrangement,?,?,'draft',created_at,updated_at FROM reports WHERE id=?",
            (json.dumps(model), digest, detail["id"]),
        ).lastrowid
    for call in (service.preview, service.confirm):
        with pytest.raises(ReportError) as ambiguous:
            call(draft_id)
        assert ambiguous.value.code == "report_matrix_ambiguous"
    assert service.get(draft_id)["status"] == "draft"


def test_matrix_trace_and_long_timestamps_are_readable_across_pages(tmp_path):
    import pymupdf
    from backend.modules.reports.rendering import _pdf
    database, run_id = _seed(tmp_path, result_count=12)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).reports_service()
    report = service.confirm(service.create({"analysis_run_ids": [run_id], "report_number": "Trace-004"})["id"])
    trace = ["Trace-004 v1", report["model"]["runs"][0]["method_name"],
             report["model"]["rows"][0]["calculation_profile"], "质控状态 通过"]
    excel = service.export(report["id"], {"format": "excel", "download": True})
    workbook = ElementTree.fromstring(base64.b64decode(excel["content_base64"]))
    sheets = workbook.findall("{urn:schemas-microsoft-com:office:spreadsheet}Worksheet")
    assert len(sheets) == 2 and "样品号" in list(sheets[0].itertext())
    outputs = [service.preview(report["id"]), "".join(sheets[1].itertext())]
    report["model"]["analysis_times"] = [f"2026-12-28T0{i}:52:45.000+00:00" for i in range(6)]
    report["printing"] = {"paper": "A4", "font_size_pt": 9, "samples_per_page": 3}
    content, pages = _pdf(report)
    with pymupdf.open(stream=content, filetype="pdf") as document:
        assert len(document) == pages >= 4
        for page in document:
            assert "分析时间详见报告末尾" in page.get_text()
            assert all(block[0] >= 0 and block[2] <= page.rect.width for block in page.get_text("blocks"))
        text = "".join(page.get_text() for page in document)
        assert all(time in "".join(text.split()) for time in report["model"]["analysis_times"])
        outputs.append(text)
    for output in outputs:
        for value in trace:
            assert "".join(value.split()) in "".join(output.split())


def test_report_order_and_preexisting_draft_compatibility(tmp_path):
    numbers = [{"id": i + 1, "name": name, "sample_group_position": i} for i, name in enumerate(["2", "10", "1"])]
    database, run_id = _seed(tmp_path, result_count=3, numbers=numbers)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).reports_service()
    payload = {"analysis_run_ids": [run_id], "report_number": "重印"}
    report = service.create(payload)
    assert [row[0] for row in _table(report["model"])[1:]] == ["2", "10", "1"]
    model = report["model"]
    del model["source_order"]
    model["rows"].sort(key=lambda row: row["sample_name"])
    report["model_sha256"] = _sha({"template": report["template_key"], "version": report["template_version"], "model": model})
    with database.read() as db:
        service._check_draft(db, report)
    assert [row[0] for row in _table(model)[1:]] == ["1", "10", "2"]
    for number in ("其它", "再测"):
        service.create({**payload, "report_number": number})
    assert service.list(1, report_number="重印", single_run_id=run_id)[0]["id"] == report["id"]
    assert not service.list(1, report_number="重印", single_run_id=run_id + 1)


def test_report_keeps_frozen_original_numbers_for_separate_same_name_groups(tmp_path):
    frozen = [{'id': i + 1, 'sample_name_original': raw, 'capture_name': f'C{i}', 'name': 'X',
               'sample_group_position': i} for i, raw in enumerate(['', 'PRE'])]
    database, run_id = _seed(tmp_path, result_count=2, numbers=frozen)
    reports = Runtime(AppConfig(data_dir=tmp_path), database=database).reports_service()
    payload = {"analysis_run_ids": [run_id], "table_layout": "detail"}
    draft = reports.create(payload)
    a, b = draft['model']['rows']
    assert a['sample_number_history'] == [{'id': 1, 'sample_name_original': '', 'capture_name': 'C0'}]
    assert b['sample_number_history'] == [{'id': 2, 'sample_name_original': 'PRE', 'capture_name': 'C1'}]
    with database.write() as db:
        db.execute("INSERT INTO acquisition_sample_numbers SELECT id,'LATER',1,'task:1' FROM acquisition_samples")
    assert reports.confirm(draft['id'])['model'] == draft['model']
    assert reports.get(draft['id'])['model'] == draft['model']
    assert "42.75" in reports.preview(draft["id"])


@pytest.mark.parametrize("change", ["quality", "merge"])
def test_first_confirmation_rechecks_sources_but_history_can_be_reprinted(tmp_path, change):
    database, run_id = _seed(tmp_path)
    reports = Runtime(AppConfig(data_dir=tmp_path), database=database).reports_service()
    payload = {"analysis_run_ids": [run_id], "table_layout": "detail"}
    history = reports.confirm(reports.create(payload)["id"])
    assert 'sample_number_history' not in history['model']['rows'][0]
    draft = reports.create(payload)
    assert "42.75" in reports.preview(draft["id"])
    with database.write() as db:
        if change == "quality":
            db.execute(
                "INSERT INTO analysis_qc_snapshots(run_id,sequence,groups_json,publishable,result_sha256,created_at) "
                "VALUES (?,2,'[]',0,'excluded',?)", (run_id, utc_now()),
            )
        else:
            db.execute(
                "INSERT INTO analysis_result_merges(run_id,sequence,curve_snapshot_ids_json,results_json,result_sha256,created_at) "
                "SELECT run_id,2,curve_snapshot_ids_json,replace(results_json,'42.75','8.25'),'new-merge',? "
                "FROM analysis_result_merges WHERE run_id=?", (utc_now(), run_id),
            )
    for action in (reports.preview, reports.confirm):
        with pytest.raises(ReportError, match="重新建立报告") as error:
            action(draft["id"])
        assert error.value.code == "report_results_stale" and error.value.status_code == 409
    export = {"format": "excel", "output_directory": str(tmp_path / "out")}
    with pytest.raises(ReportError) as error:
        reports.export(draft["id"], export)
    assert error.value.code == "report_not_confirmed" and reports.get(draft["id"])["status"] == "draft"
    assert not reports.exports(draft["id"])
    with database.read() as db:
        assert db.execute("SELECT count(*) FROM audit_events WHERE action='report.confirm' AND target_id=?",
                          (draft["id"],)).fetchone()[0] == 0
    assert reports.confirm(history["id"])["model"] == history["model"]
    assert "42.75" in reports.preview(history["id"])
    assert "42.75" in Path(reports.export(history["id"], export)["path"]).read_text(encoding="utf-8")
    if change == "merge":
        fresh = reports.confirm(reports.create(payload)["id"])
        assert fresh["model"]["rows"][0]["display_value"] == "8.25"


@pytest.mark.parametrize("layout,arrangement", [
    ("detail", "standard"), ("legacy_matrix", "standard"), ("legacy_matrix", "exchange"),
])
def test_range_warnings_travel_with_result_without_changing_raw_values(tmp_path, layout, arrangement):
    database, run_id = _seed(tmp_path, result_count=16, ranges={
        0: {"range_label": "超上限·封顶", "range_limited": True, "range_status": "above", "range_max": 10},
        1: {"range_label": "", "range_status": "within", "content_status": "within"},
        13: {"range_label": "低于下限", "range_limited": False, "range_status": "below", "value": -1e-8},
        14: {"range_label": "高于上限", "range_status": "above", "value": 1e38},
        15: {"range_label": "含量低于下限", "range_limited": False, "range_status": "within", "content_status": "below"},
    })
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).reports_service()
    payload = {"analysis_run_ids": [run_id], "table_layout": layout, "arrangement": arrangement}
    report = service.create(payload)
    rows = report["model"]["rows"]
    assert rows[0]["calculated_value"] == 42.75 and rows[0]["range_max"] == 10
    assert rows[0]["display_value"] == "超上限·封顶（兼容值 42.75）"
    assert rows[1]["display_value"] == "43.75" and rows[2]["display_value"] == "44.75"
    assert rows[-3]["calculated_value"] == -1e-8 and rows[-3]["display_value"] == "低于下限（估计值 -1.00000E-8）"
    assert rows[-2]["calculated_value"] == 1e38 and rows[-2]["display_value"] == "高于上限（估计值 1.00000E+38）"
    assert rows[-1]["display_value"] == "含量低于下限（估计值 57.75）"
    assert "4 项结果" in report["model"]["provenance_note"]
    ordinary = service.create({**payload, "filters": {"sample_name": "sample 03"}})
    assert "provenance_note" not in ordinary["model"]
    assert "range_label" not in ordinary["model"]["rows"][0]

    outputs = [service.preview(report["id"])]
    service.confirm(report["id"])
    for fmt in ("txt", "csv", "excel", "pdf"):
        result = service.export(report["id"], {"format": fmt, "output_directory": str(tmp_path), "filename": fmt})
        if fmt == "pdf":
            document = PdfReader(result["path"])
            outputs.append("".join(page.extract_text() for page in document.pages))
        else:
            outputs.append(Path(result["path"]).read_text(encoding="utf-8-sig"))
    for output in outputs:
        for row in (rows[0], rows[1], rows[-3], rows[-2], rows[-1]):
            assert "".join(row["display_value"].split()) in "".join(output.split())
    assert service.get(report["id"])["model"] == report["model"]


def test_report_model_and_outputs_are_consistent(tmp_path: Path) -> None:
    database, run_id = _seed(tmp_path)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).reports_service()
    report = service.create(
        {"analysis_run_ids": [run_id], "template_key": "analysis-standard", "arrangement": "standard", "filters": {}},
        None,
    )
    assert report["version"] == 1 and report["model"]["rows"][0]["report_number"] == report["report_number"]
    assert report["model"]["rows"][0]["calculated_value"] == 42.75
    assert report["model"]["rows"][0]["curve_snapshot_id"] == 701
    assert "quantitative_signal" not in report["model"]["columns"]
    assert service.preview(report["id"]).find(report["report_number"]) >= 0
    with pytest.raises(ReportError) as unconfirmed:
        service.export(
            report["id"],
            {
                "format": "pdf",
                "output_directory": str(tmp_path / "exports"),
                "filename": "blocked",
                "same_name_strategy": "suffix",
            },
            None,
        )
    assert unconfirmed.value.code == "report_not_confirmed"
    report = service.confirm(report["id"], None)
    output_dir = tmp_path / "exports"
    paths = []
    for fmt in ("txt", "csv", "excel", "pdf"):
        result = service.export(
            report["id"],
            {"format": fmt, "output_directory": str(output_dir), "filename": "result", "same_name_strategy": "suffix"},
            None,
        )
        paths.append(Path(result["path"]))
        assert result["byte_length"] == paths[-1].stat().st_size
    assert len(paths) == len({path.name for path in paths})
    assert paths[0].read_bytes().startswith(b"\xef\xbb\xbf")
    assert paths[-1].read_bytes().startswith(b"%PDF")
    print_result = service.export(
        report["id"], {"format": "print", "printer_name": "test-system-printer", "same_name_strategy": "suffix"}, None
    )
    assert print_result["dispatch_status"] == "queued"
    assert Path(print_result["path"]).is_file()
    assert len(PdfReader(print_result["path"]).pages) == print_result["page_count"]


def test_report_filter_and_same_name_error(tmp_path: Path) -> None:
    database, run_id = _seed(tmp_path)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).reports_service()
    with pytest.raises(ReportError) as error:
        service.create(
            {
                "analysis_run_ids": [run_id],
                "template_key": "analysis-standard",
                "arrangement": "standard",
                "filters": {"element": "missing"},
            },
            None,
        )
    assert error.value.code == "report_rows_empty"
    report = service.create(
        {"analysis_run_ids": [run_id], "template_key": "analysis-standard", "arrangement": "exchange", "filters": {},'table_layout':'detail'},
        None,
    )
    assert report["model"]["columns"][:4] == ["report_number", "element", "wavelength_nm", "sample_name"]
    assert report["model"]["rows"][0]["element"] == "Fe"
    assert report["model"]["rows"][0]["wavelength_nm"] == 248.3
    assert report["model"]["rows"][0]["sample_name"] == "S19 sample 01"
    assert service.preview(report["id"]).find("元素") >= 0
    report = service.confirm(report["id"], None)
    payload = {
        "format": "csv",
        "output_directory": str(tmp_path / "exports"),
        "filename": "fixed",
        "same_name_strategy": "error",
    }
    exported = service.export(report["id"], payload, None)
    csv_text = Path(exported["path"]).read_text(encoding="utf-8-sig")
    assert csv_text.splitlines()[0].split(",")[:4] == ["报告编号", "元素", "波长 (nm)", "样品名称"]
    assert csv_text.splitlines()[1].split(",")[1:4] == ["Fe", "248.3", "S19 sample 01"]
    with pytest.raises(ReportError) as duplicate:
        service.export(report["id"], payload, None)
    assert duplicate.value.code == "report_export_exists"


def test_report_pdf_paginates_without_dropping_last_row(tmp_path: Path) -> None:
    database, run_id = _seed(tmp_path, result_count=45)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).reports_service()
    from backend.services import AppService
    from backend.schemas.system import SettingsPatch
    AppService(database).update_settings(SettingsPatch.model_validate({'printing':{'samples_per_page':20,'orientation':'landscape'}}))
    report = service.create(
        {"analysis_run_ids": [run_id], "template_key": "analysis-standard", "arrangement": "standard", "filters": {}},
        None,
    )
    report = service.confirm(report["id"], None)
    result = service.export(
        report["id"],
        {"format": "pdf", "output_directory": str(tmp_path), "filename": "many", "same_name_strategy": "suffix"},
        None,
    )
    reader = PdfReader(result["path"])
    assert result["page_count"] == 3 == len(reader.pages)
    extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "S19 sample 45" in extracted


def test_report_system_dispatch_failure_retains_pdf_record_and_defaults(tmp_path, monkeypatch):
    database, run_id = _seed(tmp_path)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).reports_service()
    methods = Runtime(AppConfig(data_dir=database.path.parent), database=database).method_print_service()
    defaults = methods.app_service.get_settings()["printing"]
    printer = {
        "name": "Failing-Printer",
        "display_name": "Failing Printer",
        "virtual": False,
        "system": True,
        "default": False,
    }
    monkeypatch.setattr(SystemPrinters, "_system_printers", staticmethod(lambda: [printer]))
    assert service.printers() == methods.printers()
    assert service.printers()[0]["name"] == "Failing-Printer"
    report = service.create(
        {"analysis_run_ids": [run_id], "template_key": "analysis-standard", "arrangement": "standard", "filters": {}},
        None,
    )
    report = service.confirm(report["id"], None)
    calls = []

    def fail_dispatch(pdf_path, printer_name, settings):
        assert pdf_path.read_bytes().startswith(b"%PDF")
        calls.append((pdf_path, printer_name))
        raise RuntimeError("test spooler unavailable")

    monkeypatch.setattr(SystemPrinters, "dispatch_pdf", staticmethod(fail_dispatch))
    payload = {"format": "print", "printer_name": printer["name"]}
    with pytest.raises(ReportError) as failed:
        service.export(report["id"], payload, None)
    error = failed.value
    assert error.code == "print_dispatch_failed" and error.status_code == 500
    pdf_path = Path(error.details["pdf_path"])
    assert calls == [(pdf_path, printer["name"])]
    assert pdf_path.is_file()
    with database.read() as db:
        job = dict(db.execute("SELECT * FROM report_exports WHERE report_id=?", (report["id"],)).fetchone())
        audit = dict(db.execute("SELECT * FROM audit_events WHERE action='report.print'").fetchone())
    assert job["status"] == "failed"
    assert job["error_code"] == error.code
    assert job["error_message"] == "test spooler unavailable"
    assert job["actual_path"] == str(pdf_path)
    assert job["content_sha256"] == hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    assert job["byte_length"] == pdf_path.stat().st_size
    assert job["page_count"] == len(PdfReader(pdf_path).pages)
    assert json.loads(job["report_json"]) == {"printer_name": printer["name"], "model_sha256": report["model_sha256"]}
    assert json.loads(audit["details_json"]) == {
        "export_id": job["id"],
        "printer_name": printer["name"],
        "status": "failed",
        "error_code": error.code,
    }
    assert service.get(report["id"]) == report
    assert methods.app_service.get_settings()["printing"] == defaults
    monkeypatch.setattr(SystemPrinters, "dispatch_pdf", staticmethod(lambda path, name, settings: calls.append((path, name))))
    retried = service.export(report["id"], payload, None)
    assert retried["dispatch_status"] == "queued"
    assert retried["id"] != job["id"]
    assert pdf_path.is_file()
