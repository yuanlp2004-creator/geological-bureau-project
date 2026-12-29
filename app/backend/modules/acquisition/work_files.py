"""Portable sample spectra. Analysis reuses only a matching, committed acquisition."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from ...spectrum_archive import encode as _encode, read_archive, verify_files, write_archive, verify_capture
from ..methods import MethodService
from .compensation import compensation_notices
from .observations import saved_line_positions
from .preparation import evaporation_records
from .samples import SampleQueries
from .turns import band_rows, context
from .values import AcquisitionError


_EXTENSIONS = {'averaged': '.cdt', 'full_interval': '.cmt'}


def capture_file_discarded(db, kind: str, source_id: int) -> bool:
    """Only explicit disposal is terminal. A missing or unreadable source is not."""
    if kind == "sample":
        row = db.execute(
            "SELECT 1 FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id "
            "LEFT JOIN acquisition_sample_disposals d ON d.sample_id=s.id "
            "WHERE s.id=? AND (t.discarded_at IS NOT NULL OR d.sample_id IS NOT NULL)", (source_id,)
        ).fetchone()
    elif kind == "evaporation":
        row = db.execute(
            "SELECT 1 FROM acquisition_tasks t WHERE t.id=? AND t.task_kind='evaporation' AND "
            "(t.discarded_at IS NOT NULL OR EXISTS (SELECT 1 FROM acquisition_samples s "
            "JOIN acquisition_sample_disposals d ON d.sample_id=s.id WHERE s.task_id=t.id))", (source_id,)
        ).fetchone()
    else:
        return False
    return row is not None


def _frame_digest(db, sample, multiple):
    """Bind any interval recalculation to the original accepted frames, even outside a saved exposure."""
    columns = 'phase,frame_index,ccd_index,points_count,points_sha256,points_blob,damaged'
    if multiple:
        rows = db.execute(f'SELECT turn_index,{columns} FROM acquisition_turn_frames '
                          'WHERE task_id=? AND repeat_index=? AND accepted=1 '
                          'ORDER BY turn_index,phase,frame_index,ccd_index', (sample['task_id'], sample['repeat_index']))
    else:
        rows = db.execute(f'SELECT 0 AS turn_index,{columns} FROM acquisition_frames '
                          'WHERE sample_id=? ORDER BY phase,frame_index,ccd_index', (sample['id'],))
    digest = sha256()
    for row in rows:
        blob = row['points_blob']
        if (row['damaged'] or not blob or len(blob) != row['points_count'] * 2
                or sha256(blob).hexdigest() != row['points_sha256']):
            raise AcquisitionError('sample_frame_invalid', '样品原始帧校验失败')
        digest.update(_encode(row[:6]))
    return digest.hexdigest()


def _snapshot(database, sample_id):
    with database.read() as db:
        db.execute('BEGIN')
        sample = SampleQueries(db).recalculable_sample(sample_id)
        if sample is None:
            raise AcquisitionError('sample_work_file_unavailable', '当前库没有对应的完整可分析样品，请打开原数据目录', status_code=409)
        version = MethodService(database).bind_snapshots(db).by_id(sample['method_version_id'], published_only=True)
        capture = dict(db.execute(
            'SELECT s.id,s.task_id,s.repeat_index,s.sample_name_original,s.sample_kind,s.storage_mode,'
            's.completed_at,s.result_sha256,t.method_id,t.method_version_id,t.method_version,t.ccd_layout_id,'
            't.burn_frame_count,t.dark_frame_count,t.burn_cycle_seconds,t.dark_cycle_seconds,'
            't.sampling_period_seconds,t.pre_excitation_seconds,t.repeat_count,t.device_profile_id,'
            "json_extract(t.excitation_condition_json,'$.band_name') AS band_name,"
            "json_extract(t.simulator_json,'$.exposure_by_ccd') AS exposure_json "
            'FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id WHERE s.id=?', (sample_id,)
        ).fetchone())
        capture['exposure_by_ccd'] = json.loads(capture.pop('exposure_json') or '{}')
        capture['measure_time'] = sample['measure_time']
        turns, _ = context(db, sample['task_id'])
        if (not version or version.method.id != capture['method_id'] or version.version != capture['method_version']
                or (turns and turns['method_content_sha256'] != version.content_sha256)):
            raise AcquisitionError('sample_work_file_method', '样品和已发布方法版本不一致', status_code=409)
        capture['method_content_sha256'] = version.content_sha256
        capture['frames_sha256'] = _frame_digest(db, sample, turns and turns['multiple'])
        capture['compensation'] = compensation_notices(db, sample['task_id'], sample['repeat_index'])
        number = db.execute('SELECT number_name,number_position,number_group FROM acquisition_sample_numbers '
                            'WHERE sample_id=?', (sample_id,)).fetchone()
        labels = {'sample_name': sample['sample_name'], 'number': dict(number) if number else None,
                  'saved_line_positions': saved_line_positions(db, sample_id)}
        bands = band_rows(db, sample_id)

    if not bands or turns and {(b['turn_index'], b['ccd_index']) for b in bands} != {
            (turn['turn_index'], ccd) for turn in turns['plan'] for ccd in turn['ccd_indices']}:
        raise AcquisitionError('sample_work_file_bands', '样品谱带不完整')
    files = _band_files(bands)
    return {'format': 'GeoSpectrum.gsamp', 'version': 1, 'capture': capture, 'labels': labels,
            'turns': turns, 'bands': bands, 'endianness': 'little', 'mean_dtype': 'float32', 'frame_dtype': 'uint16'}, files


def _band_files(bands):
    files = {}
    for slot, band in enumerate(bands):
        band.pop('id')
        band.pop('sample_id')
        band['files'] = {}
        for phase, column, size in [('mean', 'mean_blob', 4), ('burn', 'burn_frames_blob', 2 * band['burn_frame_count']),
                                    ('dark', 'dark_frames_blob', 2 * band['dark_frame_count'])]:
            blob = band.pop(column)
            digest = band[phase + '_sha256']
            if phase != 'mean' and band['storage_mode'] == 'averaged' and blob is None and digest is None:
                continue
            if blob is None or len(blob) != size * band['points_count'] or sha256(blob).hexdigest() != digest:
                raise AcquisitionError('sample_work_file_bands', '样品谱带长度或内容校验失败')
            name = f'bands/{slot}/{phase}.bin'
            band['files'][phase] = name
            files[name] = blob
    return files


def write_sample(database, sample_id: int, path: Path) -> str:
    manifest, files = _snapshot(database, sample_id)
    write_archive(path, manifest, files, error=AcquisitionError, label='样品', kind='sample')
    return _EXTENSIONS[manifest['capture']['storage_mode']]


def open_sample(database, path: Path, actor, *, full_time_only: bool = False) -> dict:
    """Opening is read-only. The caller audits the operation under the current actor."""
    with read_archive(path, format_name='GeoSpectrum.gsamp', kind='sample',
                      label='样品', error=AcquisitionError) as (manifest, archive):
        mode = manifest['capture']['storage_mode']
        if path.suffix.lower() not in {'.gsamp', _EXTENSIONS[mode]}:
            raise AcquisitionError('sample_work_file_mode', '样品文件后缀与保存模式不一致，均值样品应为 CDT，全时样品应为 CMT')
        if full_time_only and mode != 'full_interval':
            raise AcquisitionError('sample_work_file_full_time', '全时数据仅支持全时样品，请选择保存了全时帧的样品文件')
        sample_id = manifest['capture']['id']
        if type(sample_id) is not int or not 0 < sample_id < 2**63:
            raise ValueError
        expected, files = _snapshot(database, sample_id)
        labels = manifest.pop('labels')
        current = expected.pop('labels')
        if _encode(manifest) != _encode(expected):
            raise AcquisitionError('sample_work_file_mismatch', '当前库的采集记录或方法与样品文件不一致，请核对数据目录',
                                   status_code=409)
        verify_files(archive, files)
    result = {'sample_ids': [sample_id], 'task_id': expected['capture']['task_id'],
              'method_version_id': expected['capture']['method_version_id'], 'reused': True}
    if labels != current:
        result['warning'] = '样号或谱线位置已更新，本次使用当前库保存的样号和线位'
    return result


def _evaporation_snapshot(database, task_id):
    # A preliminary capture has one independently committed record per angle.
    # Use exactly the same visibility and grouping as the EDT conversion screen.
    with database.read() as db:
        db.execute('BEGIN')
        methods = MethodService(database)
        records = evaporation_records(db, task_id, methods)
        if len(records) != 1:
            raise AcquisitionError('evaporation_work_file_unavailable', '当前库没有对应的完整蒸发记录，请核对数据目录', status_code=409)
        capture = records[0]
        sample_id = capture['sample_id']
        task = db.execute('SELECT t.method_version_id,t.device_profile_id,t.excitation_condition_json,'
                          't.evaporation_condition_json,t.sampling_period_seconds,s.sample_name_original '
                          'FROM acquisition_tasks t JOIN acquisition_samples s ON t.id=s.task_id WHERE s.id=?',
                          (sample_id,)).fetchone()
        # Post-capture renaming changes the display, never the measured identity.
        capture['sample_name'] = task['sample_name_original']
        capture['excitation'] = json.loads(task['excitation_condition_json'])
        capture['band_name'] = capture['excitation'].get('band_name', capture['sample_name'])
        capture['evaporation'] = json.loads(task['evaporation_condition_json'])
        capture['sampling_period_seconds'] = task['sampling_period_seconds']
        capture['device_profile_id'] = task['device_profile_id']
        if task['method_version_id'] is not None:
            method = methods.bind_snapshots(db).by_id(task['method_version_id'], published_only=True)
            if not method:
                raise AcquisitionError('evaporation_work_file_method', '原蒸发记录的方法版本不可用', status_code=409)
            capture.update(method_version_id=method.version_id, method_content_sha256=method.content_sha256)
        capture['compensation'] = compensation_notices(db, task_id, capture['record_index'])
        bands = [dict(row) for row in db.execute(
            'SELECT * FROM acquisition_sample_bands WHERE sample_id=? ORDER BY ccd_index', (sample_id,))]
        _check_evaporation_frames(db, capture, bands)
    files = _band_files(bands)
    return {'format': 'GeoSpectrum.edt', 'version': 1, 'capture': capture, 'bands': bands,
            'endianness': 'little', 'mean_dtype': 'float32', 'frame_dtype': 'uint16'}, files


def _check_evaporation_frames(db, capture, bands):
    invalid = AcquisitionError('evaporation_work_file_frames', '蒸发谱带与原始帧不一致或不完整', status_code=409)
    by_ccd = {band['ccd_index']: band for band in bands}
    points = capture['points_per_ccd']
    if not bands or set(by_ccd) != set(capture['ccd_indices']):
        raise invalid
    hashes = []
    for ccd in capture['ccd_indices']:
        band = by_ccd[ccd]
        if (band['storage_mode'] != 'full_interval' or band['points_count'] != points
                or any(band[p + '_frame_count'] != capture['ignition'][p + '_count'] for p in ('burn', 'dark'))):
            raise invalid
        hashes.extend(band[p + '_sha256'] for p in ('mean', 'burn', 'dark'))
    if not all(hashes) or sha256('|'.join(hashes).encode()).hexdigest() != capture['source_sha256']:
        raise invalid
    total = 0
    for frame in db.execute('SELECT * FROM acquisition_frames WHERE sample_id=?', (capture['sample_id'],)):
        band = by_ccd.get(frame['ccd_index'])
        phase, index = frame['phase'], frame['frame_index']
        start = index * points * 2
        data = frame['points_blob']
        if (not band or frame['damaged'] or not data or frame['points_count'] != points
                or frame['task_id'] != capture['task_id'] or frame['repeat_index'] != capture['record_index']
                or index >= band[phase + '_frame_count'] or not band[phase + '_frames_blob']
                or data != band[phase + '_frames_blob'][start:start + points * 2]
                or sha256(data).hexdigest() != frame['points_sha256']):
            raise invalid
        total += 1
    if total != len(bands) * (capture['ignition']['burn_count'] + capture['ignition']['dark_count']):
        raise invalid


def write_evaporation(database, task_id: int, path: Path) -> None:
    write_archive(path, *_evaporation_snapshot(database, task_id), error=AcquisitionError, label='蒸发', kind='evaporation')


def open_evaporation(database, path: Path, actor) -> dict:
    capture = verify_capture(database, path, suffix='.edt', snapshot=_evaporation_snapshot,
                             kind='evaporation', label='蒸发', error=AcquisitionError)
    return {'kind': 'evaporation', 'task_id': capture['task_id'], 'task_ids': [capture['task_id']],
            'record_id': capture['id'], 'sample_ids': [capture['sample_id']],
            'file_group': capture['viewer_group'], 'reused': True}
