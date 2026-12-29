"""Native WDT files contain only verified frames from a completed formal capture."""
from hashlib import sha256
import json
from pathlib import Path
import zlib

from ...spectrum_archive import verify_capture, write_archive
from ..methods import MethodService
from .values import DispersionError


def _frame_files(db, capture):
    invalid = DispersionError('dispersion_work_file_frames', '色散原始帧不完整或校验失败', status_code=409)
    indices = capture['ccd_indices']
    layout = capture['layout']
    points = layout['points_per_ccd']
    if not indices or len(set(indices)) != len(indices) or not set(indices) <= set(layout['ccd_indices']):
        raise invalid
    counts = {'burn': capture['frame_count'], 'dark': capture['dark_frame_count']}
    frames = {(ccd, phase): bytearray() for ccd in indices for phase, count in counts.items() if count}
    for row in db.execute('SELECT * FROM dispersion_task_frames WHERE task_id=? ORDER BY phase,frame_index,ccd_index',
                          (capture['task_id'],)):
        buffer = frames.get((row['ccd_index'], row['phase']))
        if (buffer is None or len(buffer) != row['frame_index'] * points * 2 or row['points_count'] != points
                or row['compression'] != 'zlib' or row['dtype'] != 'uint16' or row['endianness'] != 'little'):
            raise invalid
        decoder = zlib.decompressobj()
        try:
            raw = decoder.decompress(row['points_blob'], points * 2 + 1)
        except zlib.error as exc:
            raise invalid from exc
        if (len(raw) != points * 2 or not decoder.eof or decoder.unused_data
                or sha256(raw).hexdigest() != row['points_sha256']):
            raise invalid
        buffer.extend(raw)
    bands, files = [], {}
    for (ccd, phase), data in frames.items():
        if len(data) != counts[phase] * points * 2:
            raise invalid
        name = f'bands/{ccd}/{phase}.bin'
        bands.append({'ccd_index': ccd, 'phase': phase, 'frame_count': counts[phase],
                      'file': name, 'sha256': sha256(data).hexdigest()})
        files[name] = bytes(data)
    return bands, files


def _snapshot(database, task_id):
    with database.read() as db:
        db.execute('BEGIN')
        task = db.execute("SELECT * FROM dispersion_tasks WHERE id=? AND status='completed' "
                          "AND discarded_at IS NULL AND completed_at IS NOT NULL", (task_id,)).fetchone()
        condition = json.loads(task['condition_json']) if task else {}
        if (not task or condition.get('preheat') or condition.get('source_record_id') is not None
                or task['burn_frames_captured'] != task['frame_count']
                or task['dark_frames_captured'] != task['dark_frame_count']):
            raise DispersionError('dispersion_work_file_unavailable', '当前库没有对应的完整色散记录，请核对数据目录', status_code=409)
        capture = {key: task[key] for key in ('name', 'device_profile_id', 'method_id', 'method_version',
                                               'frame_count', 'dark_frame_count', 'pre_excitation_seconds',
                                               'sampling_period_seconds', 'started_at', 'completed_at')}
        # A later calibration may create a corrected layout. The original frames stay valid.
        layout_id = condition.get('original_layout_id', task['ccd_layout_id'])
        methods = MethodService(database)
        capture.update(task_id=task_id, ccd_layout_id=layout_id, layout=methods.layout_geometry(db, layout_id),
                       ccd_indices=json.loads(task['ccd_indices_json']), capture_turn=condition.get('capture_turn'),
                       band_name=condition.get('band_name'))
        if task['method_id'] is not None:
            method = methods.bind_snapshots(db).published_revision(task['method_id'], task['method_version'])
            if not method:
                raise DispersionError('dispersion_work_file_method', '原色散记录的方法版本不可用', status_code=409)
            capture['method_content_sha256'] = method.content_sha256
        bands, files = _frame_files(db, capture)
    return {'format': 'GeoSpectrum.wdt', 'version': 1, 'capture': capture, 'bands': bands,
            'endianness': 'little', 'frame_dtype': 'uint16'}, files


def dispersion_file_discarded(db, task_id: int) -> bool:
    return db.execute(
        "SELECT 1 FROM dispersion_tasks WHERE id=? AND discarded_at IS NOT NULL", (task_id,)
    ).fetchone() is not None


def write_dispersion(database, task_id: int, path: Path) -> None:
    write_archive(path, *_snapshot(database, task_id), error=DispersionError, label='色散', kind='dispersion')


def open_dispersion(database, path: Path, actor) -> dict:
    capture = verify_capture(database, path, suffix='.wdt', snapshot=_snapshot,
                             kind='dispersion', label='色散', error=DispersionError)
    task_id = capture['task_id']
    turn = capture['capture_turn'] or {}
    group = turn.get('group') if turn.get('multiple') else None
    return {'kind': 'dispersion', 'task_id': task_id, 'task_ids': [task_id],
            'record_id': f'dispersion:{task_id}', 'file_group': f'dispersion:{group or task_id}', 'reused': True}
