"""Export a CMT batch or acquisition task at fixed measured peak positions."""
from collections import defaultdict
from functools import cache
import hashlib
from io import BytesIO
import json
from pathlib import Path

from ...db import utc_now
from ..acquisition import AcquisitionError, AcquisitionService
from ..analysis import calculation_profile
from ..devices import DeviceService
from ..legacy_migration import LegacyMigrationError
from ..methods import MethodDomainError
from ..spectrum_calibration import acquired_locations, legacy_location, locate_peaks
from ..spectrum_migration import SpectrumMigrationService
from ..spectrum_observation import acquired_exposure_frames, legacy_exposure_source, LegacyObservationError
from .errors import PostProcessingError
from .legacy_full_time import (
    LegacyCmtMeasurement, legacy_average, legacy_background_offset, legacy_decimal, legacy_sample_label,
)
from .serialization import _json


class FullTimeExport:
    def __init__(self, database, methods):
        self.database = database
        self.methods = methods
        self.acquisition = AcquisitionService(database)

    def _batches(self, requested=None):
        groups = defaultdict(list)
        with self.database.read() as db:
            db.execute('BEGIN')
            sources = SpectrumMigrationService.source_records(db, ('cmt',), include_ignition=True)
            # A prepared import creates one acquisition per source record.
            # Read collection membership, numbers and task headers in one snapshot.
            samples = db.execute(
                f"SELECT id, task_id, task_name, burn_frame_count, sample_name, completed_at, method_id, sample_file_group "
                f"FROM ({AcquisitionService.spectrum_index_sql()}) "
                "WHERE task_kind='sample' AND storage_mode='full_interval' ORDER BY sort_time, sort_slot"
            )
            by_id = {row['id']: {
                'id': row['id'], 'task_id': row['task_id'], 'burn_count': row['burn_frame_count'],
                'name': row['task_name'], 'sample_name': row['sample_name'], 'created_at': row['completed_at'],
                'method_bound': row['method_id'] is not None, 'group': row['sample_file_group'],
            } for row in samples}
            for target in db.execute("SELECT id,name,revision,updated_at,records_json FROM postprocessing_prepared_targets "
                                     "WHERE storage_mode='full_interval' ORDER BY updated_at DESC"):
                members = json.loads(target['records_json'])
                if not members or not all(item['id'] in by_id for item in members):
                    continue
                key = f"prepared:{target['id']}:{target['revision']}"
                for position, item in enumerate(members, 1):
                    sample = by_id[item['id']]
                    sample['collection_position'] = position
                    groups[key].append(sample | {'name': target['name'], 'created_at': target['updated_at']})
            previous = {row[0] for row in db.execute(
                "SELECT members.value FROM postprocessing_conversion_runs r, json_each(r.sample_ids_json) members "
                "WHERE json_extract(r.report_json, '$.target_id') IS NOT NULL AND r.status='converted'"
            )}
        for row in sorted(sources, key=lambda row: (row['source_sha256'], row['record_index'], row['id'])):
            key = 'raw:' + row['source_sha256']
            groups[key].append({
                'id': row['id'], 'burn_count': int(json.loads(row['ignition_json']).get('burn_count') or 0),
                'name': row['source_filename'] or f"CMT · {row['source_sha256'][:12]}",
                'created_at': row['imported_at'],
                'sample_name': row['sample_name'] if 'sample_no_original' in row else row['sample_name'] or row['band_name'],
            })
        for sample in by_id.values():
            if sample['id'] in previous and 'collection_position' not in sample:
                sample['replaced'] = True
            groups[sample['group']].append(sample)
            # Keep explicit task selections from v1 files and earlier API clients
            # usable without listing a second source for every queue item.
            if requested == f"task:{sample['task_id']}" and requested != sample['group']:
                groups[requested].append(sample)
        return groups

    def options(self, requested=None):
        current = self.methods.current()
        version = current.get('referenced_version')
        return {
            'current_method': {'id': version['id'], 'name': current['title'], 'version': version['version']} if version else None,
            'sources': [{'id': key, 'name': rows[0]['name'], 'kind': 'cmt' if key.startswith('raw:') else 'sample',
                         **({'source_sha256': key[4:]} if key.startswith('raw:') else {}),
                         **({'method_bound': all(row['method_bound'] for row in rows)} if not key.startswith('raw:') else {}),
                         **({field: rows[0][field] for field in ('collection_position', 'replaced') if field in rows[0]}
                            if key.startswith('task:') else {}),
                         'created_at': max(row['created_at'] or '' for row in rows),
                         'record_count': len(rows), 'burn_count': min(row['burn_count'] for row in rows)}
                        for key, rows in self._batches(requested).items()],
        }

    def export(self, payload, actor):
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell

        source, start, end = (payload[key] for key in ('source_id', 'start_frame', 'end_frame'))
        records = self._batches(source).get(source)
        if not records:
            if source.startswith('prepared:'):
                raise PostProcessingError('full_time_source_changed', '预备摄谱已更换或追加记录，请刷新后重新选择', status_code=409)
            raise PostProcessingError('full_time_source_missing', '未找到可导出的全时批次', status_code=404)
        common_frames = min(row['burn_count'] for row in records)
        if not 1 <= start <= end <= common_frames:
            raise PostProcessingError('full_time_interval_invalid', '曝光区间超出整批记录共同保存的燃烧帧')
        is_cmt = source.startswith('raw:')
        current = self.methods.current() if is_cmt else {}
        version = current.get('referenced_version')
        if is_cmt and (version is None or version['id'] != payload.get('method_version_id')):
            raise PostProcessingError('full_time_method_required', '请打开当前方法并刷新后再导出 CMT', status_code=409)
        if is_cmt:
            try:
                with self.database.read() as db:
                    geometry = self.methods.bind_geometry(db, version['conditions'])
                    drift = DeviceService.current_ccd_drift_um(db)
            except MethodDomainError as exc:
                raise PostProcessingError('full_time_layout_incompatible', exc.message, status_code=422) from exc

        legacy = is_cmt and calculation_profile(version['conditions']) == 'legacy_2_0_2'
        measurement = None
        if legacy:
            measurement_end = int(version['conditions'].get('frame_count') or common_frames)
            if not 1 <= measurement_end <= common_frames:
                raise PostProcessingError(
                    'full_time_method_frames_mismatch', 'CMT 保存的燃烧帧少于当前方法要求的采样次数', status_code=409,
                )
        workbook = Workbook(write_only=True)
        legacy_matrix = workbook.create_sheet('Sheet1') if legacy else None
        information = workbook.create_sheet('批次信息')
        frames = None if legacy else workbook.create_sheet('逐帧强度')
        peaks = workbook.create_sheet('谱线峰位')
        if frames is not None:
            frames.freeze_panes = 'D2'
        if legacy_matrix is not None:
            legacy_matrix.freeze_panes = 'B3'
        peaks.freeze_panes = 'D2'

        def append(sheet, values, intensity_format=False):
            # A sample name or filename may begin with '='. Keep all labels as text.
            cells = []
            for index, value in enumerate(values):
                cell = WriteOnlyCell(sheet, value=value)
                if isinstance(value, str):
                    cell.data_type = 's'
                if intensity_format and index > 0 and value is not None:
                    cell.number_format = '0.0'
                cells.append(cell)
            sheet.append(cells)

        peaks.append(['记录', '样品编号', '谱线', '波长 (nm)', '转角 (°)', 'CCD', '峰位', '区间背景', '状态'])
        method_id = None
        method_name = current.get('title')
        lines = []
        missed = 0
        found = 0
        digests = hashlib.sha256()
        try:
            for number, record in enumerate(records, 1):
                if is_cmt:
                    with self.database.read() as db:
                        row = SpectrumMigrationService.source_record(db, record['id'])
                    if row['format'] != 'cmt' or source != 'raw:' + row['source_sha256']:
                        raise PostProcessingError('full_time_source_changed', '导出期间 CMT 批次发生变化，请刷新后重试', status_code=409)
                    sample_name = record['sample_name']
                    layout = json.loads(row['layout_json'])
                    indices = layout.get('ccd_indices') or list(range(row['ccd_count']))
                    layout.update(ccd_count=row['ccd_count'], points_per_ccd=row['points_per_ccd'], ccd_indices=indices)
                    check = geometry.check_legacy_layout(layout, allow_drift_um=drift, allow_subset=True, lines=version['lines'])
                    if check.reason:
                        raise PostProcessingError('full_time_layout_incompatible',
                            f'第 {number} 条 CMT 记录与当前方法的 CCD 布局或色散曲线不相容，请打开匹配的方法后再导出。',
                            status_code=422, details={'reason': check.reason, 'record_number': number})
                    locate = lambda line: legacy_location(layout, line.get('actual_wavelength_nm') or line['wavelength_nm'])
                    decode = legacy_exposure_source(row)
                    band_label = lambda slot: (None, indices[slot])
                    group_for_slot = lambda slot: None
                    label = row['band_id'] if row['band_id'] is not None else number
                    digests.update(row['source_sha256'].encode('ascii'))
                else:
                    snapshot = self.acquisition.spectrum_snapshot(record['id'], include_frames=True)
                    sample = snapshot['sample']
                    sample_name = record['sample_name']
                    label = int(sample['repeat_index']) + 1 if source.startswith('task:') else number
                    version, method_name, positions = self._sample_method(snapshot, method_id, version, method_name)
                    locate = lambda line: positions.get(line['id'])
                    decode = lambda slot: acquired_exposure_frames(snapshot, slot)
                    bands = snapshot['bands']
                    band_label = lambda slot: (bands[slot].get('angle_deg'), bands[slot]['ccd_index'])
                    group_for_slot = lambda slot: bands[slot].get('turn_index')
                    digests.update(sample['result_sha256'].encode('ascii'))
                if method_id is None:
                    method_id = version['id']
                    lines = [line for line in version['lines'] if line['enabled']]
                    output_lines = [line for line in lines if not line.get('reference_baseline')]
                    if not output_lines:
                        raise PostProcessingError('full_time_lines_missing', '方法中没有可导出的有效谱线')
                    if frames is not None:
                        append(frames, ['记录', '样品编号', '燃烧帧', '燃烧时间 (s)',
                                        *[f"{line['element']} {line['wavelength_nm']:g} nm" for line in output_lines]])
                read_frames = cache(decode)
                if legacy:
                    mean = cache(lambda slot, interval: read_frames(slot).mean(*interval))
                    if measurement is None:
                        measurement = LegacyCmtMeasurement(lines, layout, (1, measurement_end))
                        measurement.calibrate(mean)
                        self._legacy_headers(legacy_matrix, measurement.lines, start, end, append)
                    measured = measurement.measure(mean)
                    for line in measurement.lines:
                        slot, peak, background, status = measured[line['id']]
                        if peak is None:
                            missed += 1
                        elif not line.get('reference_baseline'):
                            found += 1
                        append(peaks, [label, sample_name, line['element'], line['wavelength_nm'], None,
                                       indices[slot] + 1 if slot is not None else None,
                                       peak + 1 if peak is not None else None,
                                       legacy_decimal(background) if background is not None else None, status])
                    self._legacy_rows(legacy_matrix, measurement.lines, measured, read_frames,
                                      sample_name, start, end, append)
                    continue
                mean = cache(lambda slot, _: read_frames(slot).mean(start, end))
                columns = {}
                cycle = None
                for line, target, peak in locate_peaks(lines, locate, mean, group_for_slot=group_for_slot):
                    if line.get('reference_baseline'):
                        continue
                    angle, ccd = band_label(target[0]) if target else (None, None)
                    background = None
                    if target and peak is not None:
                        slot = target[0]
                        series = read_frames(slot)
                        cycle = series.burn_cycle
                        columns[line['id']] = series.intensities(peak, start, end)
                        if offset := int(line.get('background_offset_points', 0)):
                            values = mean(slot, None)
                            width = min(7, len(values))
                            left = max(0, min(peak + offset - width // 2, len(values) - width))
                            background = min(values[left:left + width])
                        found += 1
                    else:
                        missed += 1
                    append(peaks, [label, sample_name, line['element'], line['wavelength_nm'], angle,
                                   ccd + 1 if ccd is not None else None, peak + 1 if peak is not None else None,
                                   background, '已定位' if peak is not None else '未检出有效峰' if target else '谱线超出记录布局'])
                for index, frame in enumerate(range(start, end + 1)):
                    append(frames, [label, sample_name, frame, frame * cycle if cycle is not None else None,
                                    *[columns[line['id']][index] if line['id'] in columns else None for line in output_lines]])
            if not found:
                raise PostProcessingError('full_time_peaks_missing', '整批记录中没有找到有效谱线峰，请检查方法和曝光区间')
            for row in [
                ['来源', records[0]['name']], ['方法', method_name], ['方法版本', version['version']],
                ['方法版本 ID', method_id], ['起始帧', start], ['结束帧', end], ['记录数', len(records)],
                ['未检出或越界的谱线数', missed], ['来源标识', source],
            ]:
                append(information, row)
            if source.startswith(('prepared:', 'session:')):
                append(information, ['记录', '样品编号', '任务 ID', '样品记录 ID'])
                for number, record in enumerate(records, 1):
                    append(information, [number, record['sample_name'], record['task_id'], record['id']])
            if legacy:
                append(information, ['计算档案', 'legacy_2_0_2'])
                append(information, ['校线及背景计算帧范围', f'[1-{measurement_end}]'])
            output = BytesIO()
            workbook.save(output)
        except (AcquisitionError, LegacyMigrationError, MethodDomainError, LegacyObservationError) as exc:
            raise PostProcessingError('full_time_frames_invalid', f"第 {number} 条记录：{exc}") from exc
        finally:
            for sheet in workbook.worksheets:
                if not sheet.closed:
                    sheet.close()
                # openpyxl normally removes its staging XML on save; failed batches also need cleanup.
                if sheet._writer is not None and Path(sheet._writer.out).is_file():
                    sheet._writer.cleanup()
        content = output.getvalue()
        if len(content) > 64 * 1024 * 1024:
            raise PostProcessingError('full_time_workbook_too_large', '工作簿超过桌面保存的 64 MiB 限制，请缩小曝光区间')
        with self.database.write() as db:
            db.execute("INSERT INTO audit_events(actor_user_id,action,target_type,details_json,created_at) "
                       "VALUES (?,'postprocessing.full_time.export','postprocessing',?,?)",
                       (actor, _json(payload | {'record_count': len(records), 'method_version_id': method_id,
                                               'source_digest': digests.hexdigest(), 'sha256': hashlib.sha256(content).hexdigest()}), utc_now()))
        return content

    @staticmethod
    def _legacy_headers(sheet, lines, start, end, append):
        labels, ranges = ['强度编号'], [' ' * 10]
        for line in lines:
            labels.append(line['element'])
            ranges.append(f'[{start:2d}-{end:2d}]')
            if legacy_background_offset(line):
                labels.append(None)
                ranges.append(None)
        append(sheet, labels)
        append(sheet, ranges)

    @staticmethod
    def _legacy_rows(sheet, lines, measured, read_frames, sample_name, start, end, append):
        rows = [[legacy_sample_label(sample_name)]] + [[None] for _ in range(end - start + 1)]
        for line in lines:
            slot, peak, background, _ = measured[line['id']]
            has_background = legacy_background_offset(line) != 0
            first_background = legacy_decimal(background) if background is not None else None
            if peak is None:
                values = [None] * len(rows)
            else:
                intensities = read_frames(slot).intensities(peak, start, end)
                values = [legacy_decimal(value) for value in intensities]
                values.append(legacy_average(intensities))
            for index, (row, value) in enumerate(zip(rows, values)):
                row.append(value)
                if has_background:
                    row.append(first_background if index == 0 else None)
        for row in rows:
            append(sheet, row, intensity_format=True)

    def _sample_method(self, snapshot, expected_id, version, name):
        version_id = snapshot['sample'].get('method_version_id')
        if version_id is None or (expected_id is not None and version_id != expected_id):
            raise PostProcessingError('full_time_method_required', '批次没有统一的已发布方法版本')
        with self.database.read() as db:
            if version is None:
                method = self.methods.bind_snapshots(db).by_id(version_id, published_only=True)
                if method is None:
                    raise PostProcessingError('full_time_method_required', '采集绑定的方法版本不存在')
                version, name = method.print_version(), method.method.name
            positions = {}
            if not snapshot.get('turns'):
                locator = self.methods.bind_geometry(db, version['conditions'])
                positions = {line['id']: locator.locate(line.get('actual_wavelength_nm') or line['wavelength_nm'])
                             for line in version['lines']}
        return version, name, acquired_locations(snapshot, positions)
