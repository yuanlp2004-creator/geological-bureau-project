"""Legacy peak/background wide tables with native snapshots and explicit output choices."""
from __future__ import annotations
import base64,csv,hashlib,io,json
from ...db import utc_now
from ...services import AppService
from ...table_output import table_pdf,dispatch_table,table_excel
from ..acquisition import SampleQueries
from .daily_operations import completed_calibration
from .errors import AnalysisError
from .rules import quantitation_error


_POINT_SOURCES = {
    "manual_review": "慢进确认", "calibration": "校线确认",
    "saved_capture": "摄谱保存", "automatic": "自动寻峰",
}

MAX_ANALYSIS_BYTES = 64 * 1024 * 1024


def check_analysis_size(size: int) -> None:
    if size > MAX_ANALYSIS_BYTES:
        raise AnalysisError("analysis_file_size", "分析文件超过 64 MiB 限制，请分批处理", status_code=413)


def snapshot_bytes(snapshot: dict, *, for_file: bool = True) -> bytes:
    try:
        content = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise AnalysisError("analysis_file_invalid", "分析数据格式错误或含无效数值", status_code=422) from exc
    if for_file:
        check_analysis_size(len(content))
    return content


def intensity_snapshot(db, run_id, run, payload, lines):
    if run['status']!='completed':raise AnalysisError('analysis_intensity_incomplete','分析完成后才能输出强度表',status_code=409)
    samples = db.execute(
        "SELECT a.position, a.sample_name, a.acquisition_sample_id, s.task_id, s.repeat_index "
        f"FROM analysis_run_samples a JOIN {SampleQueries.REPEATS_SQL} s ON s.id=a.acquisition_sample_id "
        "WHERE a.run_id=? ORDER BY a.position", (run_id,),
    ).fetchall()
    frozen = json.loads(run["input_snapshot_json"])
    results=[dict(row) for row in db.execute('SELECT * FROM analysis_line_results WHERE run_id=? ORDER BY sample_position,line_position',(run_id,))]
    columns=[line for line in lines if line['line_type']!='baseline']
    by_line = {(item["sample_position"], str(item["line_id"])): item for item in results}
    if not samples or not columns or any((sample["position"], str(line["id"])) not in by_line for sample in samples for line in columns):
        raise AnalysisError('analysis_intensity_missing','强度矩阵不完整，禁止输出')
    header=['强度编号'];table=[header]
    for line in columns:
        header.append(f"{line['element']} {line['wavelength_nm']:g} 峰值")
        if line.get('background_offset_points',0):header.append(f"{line['element']} 背景")
    header.extend(["组内重复", "原采集序号", "采集任务 ID", "采集记录 ID"])
    header.extend(f"{line['element']} {line['wavelength_nm']:g} CCD 点号及来源" for line in columns)
    sources = []
    for sample in samples:
        position = sample["position"]
        numbered = frozen["samples"][position] if frozen.get("sample_numbering") else {}
        repeat = numbered.get("numbered_repeat_index", sample["repeat_index"]) + 1
        captured = sample["repeat_index"] + 1
        row = [f"{sample['sample_name']} [{repeat}]"]
        for line in columns:
            item = by_line[position, str(line["id"])]
            row.append(item['peak_height'])
            if line.get('background_offset_points',0):row.append(item['background'])
        row.extend([repeat, captured, sample["task_id"], sample["acquisition_sample_id"]])
        for line in columns:
            item = by_line[position, str(line["id"])]
            details = json.loads(item["intermediates_json"])
            source = _POINT_SOURCES.get(details.get("position_source"), "历史记录")
            label = f"CCD {item['ccd_index'] + 1} 第 {item['peak_position'] + 1} 点 · {source}"
            if item["line_type"] == "analysis" and (issue := quantitation_error(details, recorded_only=True)):
                label += f" · {issue['message']}，仅供复核"
            row.append(label)
        table.append(row)
        sources.append({"sample_position": position, "sample_group_position": numbered.get("sample_group_position"),
                        "analysis_repeat_number": repeat, "capture_repeat_number": captured,
                        "acquisition_task_id": sample["task_id"], "acquisition_sample_id": sample["acquisition_sample_id"]})
    snapshot={'format':'geospectrum-intensity-v1','run_id':run_id,'method_version_id':run['method_version_id'],
              'calculation_profile':run['calculation_profile'],'table':table,'sample_sources':sources,
              'line_results':results,'method':payload,'input_snapshot_sha256':run['input_sha256']}
    return snapshot


def intensity_output(service,run_id: int,options: dict,actor: int) -> dict:
    with service.database.read() as db:
        run,payload,lines=service.repository._context(db,run_id)
        snapshot = intensity_snapshot(db, run_id, run, payload, lines)
        table = snapshot["table"]
        samples = snapshot["sample_sources"]
        preview = None
        if samples and options.get('save_positions'):
            preview = completed_calibration(service, db, run, payload, lines, samples[-1]['sample_position'])
            if not preview['save_allowed']:
                raise AnalysisError('analysis_calibration_peak_missing', '存在无效定位，不能保存校正波长')
    content = snapshot_bytes(snapshot, for_file=bool(options.get("save_intensity")))
    digest=hashlib.sha256(content).hexdigest(); files=[]
    fmt = options.get('export_format')
    if fmt not in {None, 'excel', 'pdf'}:
        raise AnalysisError('analysis_intensity_format_invalid', '强度导出格式无效')
    if fmt == 'excel':
        data = table_excel(table, 'Intensity')
        files.append({'filename':f'analysis-{run_id}-intensity.xls','content_base64':base64.b64encode(data).decode(),'media_type':'application/vnd.ms-excel'})
    pdf = None
    print_intensity = options.get('print_intensity')
    if fmt == 'pdf' or print_intensity:
        printing = AppService(service.database).get_settings()['printing']
        pdf = table_pdf(table, '分析强度表', printing, f"分析批次 #{run_id}")
        if fmt == 'pdf':
            files.append({'filename':f'analysis-{run_id}-intensity.pdf','content_base64':base64.b64encode(pdf).decode(),'media_type':'application/pdf'})
    if options.get('save_intensity'):files.append({'filename':f'analysis-{run_id}-intensity.pdt','content_base64':base64.b64encode(content).decode(),'media_type':'application/json'})
    if options.get('print_to_text'):
        stream=io.StringIO(newline='');csv.writer(stream,delimiter='\t',lineterminator='\r\n').writerows(table)
        files.append({'filename':f'analysis-{run_id}-intensity.txt','content_base64':base64.b64encode(('\ufeff'+stream.getvalue()).encode('utf-8')).decode(),'media_type':'text/plain'})
    method = service.methods.save_calibrated_positions(preview, actor) if preview is not None else None
    job=None
    if print_intensity:
        job=dispatch_table(pdf,service.database.path.parent,options.get('printer_name') or printing['default_printer'])
        if fmt != 'pdf':
            files.append({'filename':f'analysis-{run_id}-intensity.pdf','content_base64':base64.b64encode(pdf).decode(),'media_type':'application/pdf'})
    with service.database.write() as db:
        service.repository._audit(db,actor,'analysis.intensity.output',run_id,{'options':options,'snapshot_sha256':digest,'print_job':job,'method_draft_version':method.get('latest_version') if method else None})
    return {'table':table,'files':files,'snapshot_sha256':digest,'print_job':job,'method_draft':method}
