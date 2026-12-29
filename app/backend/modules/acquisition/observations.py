"""Spectrum observations and saved sample line positions for capture workbenches."""
import json
from base64 import b64encode
from math import isfinite

from ...db import utc_now
from ..calculation_profile import calculation_profile
from ..methods import MethodService
from ..spectral_lines import exposure_interval
from ..spectrum_calibration import correct_workbench_positions
from .sample_list import require_visible
from .turns import band_rows, context
from .values import AcquisitionError, _json


def inherit_positions(db, task, sample_id):
    """Freeze each turn at sample start. Never update an earlier or a manually adjusted sample."""
    if task['task_kind'] != 'sample' or task['sample_kind'] == 'preheat' or not task['method_version_id']:
        return
    session = json.loads(task['excitation_condition_json']).get('sample_session_id')
    # A prepared queue successor reuses its parent's frozen turn plan. Comparing that
    # plan also excludes a changed angle, calibration, selection or CCD assignment.
    db.execute("""
        INSERT INTO acquisition_saved_line_positions
            (sample_id,turn_index,positions_json,updated_at,inherited_from_sample_id)
        SELECT ?,turn_index,positions_json,?,source FROM (
            SELECT p.sample_id AS source,p.turn_index,p.positions_json,
                   row_number() OVER (PARTITION BY p.turn_index ORDER BY p.updated_at DESC,p.sample_id DESC) AS rank
            FROM acquisition_saved_line_positions p JOIN acquisition_samples s ON s.id=p.sample_id
            JOIN acquisition_tasks t ON t.id=s.task_id
            LEFT JOIN acquisition_turn_tasks plan ON plan.task_id=t.id
            WHERE p.inherited_from_sample_id IS NULL AND s.status='completed' AND s.finalized=1
              AND t.discarded_at IS NULL AND t.method_version_id=? AND t.ccd_layout_id=?
              AND (t.id=? OR json_extract(t.excitation_condition_json,'$.sample_session_id')=?)
              AND plan.config_json IS (SELECT config_json FROM acquisition_turn_tasks WHERE task_id=?)
              AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id)
              AND NOT EXISTS(SELECT 1 FROM acquisition_sample_list l WHERE l.sample_id=s.id AND l.hidden_at IS NOT NULL)
        ) WHERE rank=1 AND positions_json!='{}'
        ON CONFLICT(sample_id,turn_index) DO NOTHING
        """, (sample_id, utc_now(), task['method_version_id'], task['ccd_layout_id'], task['id'], session, task['id']))


def saved_line_positions(db, sample_id):
    """Return absolute CCD search centers saved for or inherited by this sample."""
    return {line_id: {**location, 'turn_index': row['turn_index']}
            for row in db.execute('SELECT turn_index, positions_json FROM acquisition_saved_line_positions WHERE sample_id=?',
                                  (sample_id,))
            for line_id, location in json.loads(row['positions_json']).items()}


class CaptureObservation:
    def __init__(self, service, db, task_id, turn_index):
        self.service, self.db, self.turn_index = service, db, turn_index
        self.task, self.layout, _ = service.repository._context(task_id, db)
        if self.task['discarded_at']:
            raise AcquisitionError('acquisition_task_discarded', '该摄谱任务已删除', status_code=409)
        self.capture_turn = json.loads(self.task['excitation_condition_json'] or '{}').get('capture_turn')
        config, _ = context(db, task_id)
        self.turn = next((turn for turn in (config or {}).get('plan', []) if turn['turn_index'] == turn_index), None)
        if (config and self.turn is None) or (not config and turn_index != (self.capture_turn or {}).get('turn_index', 0)):
            raise AcquisitionError('sample_turn_invalid', '任务没有指定的转角')
        self.ccds = self.turn['ccd_indices'] if self.turn else json.loads(self.task['ccd_indices_json'])
        self.frame_turn = turn_index if config or self.capture_turn else None

    def method_lines(self):
        version_id = self.task['method_version_id']
        methods = MethodService(self.service.database)
        snapshot = methods.bind_snapshots(self.db).by_id(version_id, published_only=True) if version_id else None
        if snapshot is None:
            return {'lines': [], 'geometry': None, 'reference_offset': 0}
        version = snapshot.print_version()
        conditions = version['conditions']
        planned = self.turn and {line['id']: line for line in self.turn['lines']}
        geometry_id = self.turn and self.turn['dispersion_calibration_id']
        if self.capture_turn and self.capture_turn.get('multiple'):
            angle = next((row for row in conditions.get('angle_exposures', [])
                          if row['angle_deg'] == self.capture_turn['angle_deg']), {})
            geometry_id = angle.get('dispersion_calibration_id')
            if not geometry_id:
                return {'lines': [], 'geometry': None, 'reference_offset': 0}
            if angle.get('line_ids') is not None:
                allowed = set(angle['line_ids'])
                version['lines'] = [line for line in version['lines'] if line['id'] in allowed]
        locator = methods.bind_geometry(self.db, {**conditions,
            'dispersion_calibration_id': geometry_id or conditions['dispersion_calibration_id']})
        geometry = self.turn['geometry'] if self.turn else locator.prepared_layout()
        if locator.layout_id != self.task['ccd_layout_id']:
            return {'lines': [], 'geometry': None, 'reference_offset': 0}

        lines, reference_offset = [], 0
        for line in version['lines']:
            if not line['enabled'] or (planned is not None and line['id'] not in planned):
                continue
            theory = locator.locate(line['wavelength_nm'])
            actual_wave = line.get('actual_wavelength_nm') or line['wavelength_nm']
            stored = locator.locate(actual_wave)
            location = planned[line['id']] if planned is not None else (
                {'ccd_index': stored.ccd_index, 'point_index': stored.point} if stored and locator.calibrated(actual_wave) else None)
            if location is None or location['ccd_index'] not in self.ccds:
                continue
            ccd = location['ccd_index']
            point = round(location['point_index'])
            interval = None if self.task['task_kind'] == 'evaporation' else exposure_interval(line, conditions)
            if line.get('reference_baseline') and theory is not None and theory.ccd_index == ccd:
                reference_offset = point - round(theory.point)
            lines.append({**line, 'ccd_index': ccd, 'point_index': point, 'observation_interval': interval})
        if reference_offset and calculation_profile(conditions) == 'legacy_2_0_2':
            for line in lines:
                shifted = line['point_index'] + reference_offset
                if not line.get('reference_baseline') and 0 <= shifted < geometry['points_per_ccd']:
                    line['point_index'] = shifted
        return {'lines': lines, 'geometry': {'points_per_ccd': geometry['points_per_ccd'],
                'gap_points': geometry['gap_points'], 'ws_cof': geometry['ws_cof']}, 'reference_offset': reference_offset}

    def _sample(self, repeat):
        row = self.db.execute('SELECT s.* FROM acquisition_samples s WHERE task_id=? AND repeat_index=? '
            'AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id)',
            (self.task['id'], repeat)).fetchone()
        if row is None or row['status'] not in {'completed', 'collecting'}:
            raise AcquisitionError('acquisition_observation_unavailable', '当前记录没有可用的采集谱图', status_code=409)
        return row

    def saved_positions(self, repeat):
        return self.saved_calibration(repeat)['saved_positions']

    def saved_calibration(self, repeat):
        sample = self._sample(repeat)
        row = self.db.execute(
            'SELECT positions_json,inherited_from_sample_id FROM acquisition_saved_line_positions WHERE sample_id=? AND turn_index=?',
            (sample['id'], self.turn_index),
        ).fetchone()
        positions = {key: value['point_index'] for key, value in json.loads(row['positions_json']).items()} if row else {}
        result = {'saved_positions': positions}
        if row and row['inherited_from_sample_id']:
            result['inherited_from_sample_id'] = row['inherited_from_sample_id']
        return result

    def save_positions(self, repeat, positions, previous_positions, actor):
        sample = self._sample(repeat)
        require_visible(self.db, [sample['id']])
        if (self.task['task_kind'] != 'sample' or sample['sample_kind'] == 'preheat'
                or sample['status'] != 'completed' or not sample['finalized']):
            raise AcquisitionError('acquisition_positions_sample_unfinished', '请在完成并保存的样品谱图上校正谱线', status_code=409)
        current = self.saved_positions(repeat)
        if positions == current:
            return current
        if previous_positions != current:
            raise AcquisitionError('acquisition_positions_changed', '此样品的校正位置已更新，请重新打开谱图后再保存', status_code=409)
        lines = {line['id']: line for line in self.method_lines()['lines']}
        bands = {row['ccd_index']: row['points_count'] for row in band_rows(self.db, sample['id'], band_position=-1)
                 if row.get('turn_index', self.turn_index) == self.turn_index}
        saved = {}
        for line_id, point in positions.items():
            line = lines.get(line_id)
            if line is None or not 0 <= point < bands.get(line['ccd_index'], 0):
                raise AcquisitionError('acquisition_position_outside_ccd', '校正点位必须属于本转角中谱线对应的 CCD',
                                       details={'line_id': line_id, 'point': point})
            saved[line_id] = {'ccd_index': line['ccd_index'], 'point_index': point}
        self.db.execute(
            'INSERT INTO acquisition_saved_line_positions(sample_id,turn_index,positions_json,updated_at) VALUES (?,?,?,?) '
            'ON CONFLICT(sample_id,turn_index) DO UPDATE SET positions_json=excluded.positions_json, '
            'updated_at=excluded.updated_at,inherited_from_sample_id=NULL',
            (sample['id'], self.turn_index, _json(saved), utc_now()),
        )
        self.service.repository._audit(self.db, actor, 'acquisition.sample.positions.save', self.task['id'],
            {'sample_id': sample['id'], 'turn_index': self.turn_index, 'previous_positions': current, 'positions': positions})
        return positions

    def _frames(self, repeat, ccd, **filters):
        rows, _ = self.service.measurement_frames(self.db, self.task['id'], repeat, self.frame_turn,
            ccd_index=ccd, include_points=True, **filters)
        if any(row['damaged'] for row in rows):
            raise AcquisitionError('acquisition_frame_integrity_failed', '当前 CCD 含有损坏的原始帧')
        return rows

    def band(self, repeat, ccd, interval=None, frame=None):
        if ccd not in self.ccds:
            raise AcquisitionError('acquisition_observation_ccd_invalid', 'CCD 不在当前转角的采集范围内')
        sample = self._sample(repeat)
        if frame is not None:
            rows = self._frames(repeat, ccd, phase='burn', frame_index=frame)
            if len(rows) == 1 and rows[0].get('points'):
                return {'points': rows[0]['points'], 'frame_sha256': rows[0]['points_sha256']}
        elif sample['finalized'] and sample['sample_kind'] != 'preheat':
            if interval is not None:
                band = next((row for row in band_rows(self.db, sample['id']) if row['ccd_index'] == ccd
                             and row.get('turn_index', self.turn_index) == self.turn_index), None)
                if not band:
                    raise AcquisitionError('acquisition_observation_interval_unavailable', '当前谱带没有保留分时帧')
                if band['storage_mode'] == 'averaged':
                    burns, darks = self.service.records.completed_exposure_frames(self.db, self.task, sample, band)
                    start, end = interval
                    return {'points': self.service.measurement_interval(self.task, burns[start - 1:end], darks),
                            'sample_id': sample['id'], 'turn_index': self.turn_index, 'ccd_index': ccd}
            return self.service.interval_band(self.db, sample['id'], ccd, interval,
                                              turn_index=self.frame_turn, allow_single_frame=True)
        elif self.task['sample_kind'] == 'preheat' and self.task['status'] == 'completed':
            start, end = interval or (1, self.task['burn_frame_count'])
            rows = self._frames(repeat, ccd)
            burns = [row['points'] for row in rows if row['phase'] == 'burn' and start - 1 <= row['frame_index'] < end]
            darks = [row['points'] for row in rows if row['phase'] == 'dark']
            if len(burns) == end - start + 1 and len(darks) == self.task['dark_frame_count']:
                return {'points': self.service.measurement_interval(self.task, burns, darks)}
        raise AcquisitionError('acquisition_observation_unavailable', '当前记录没有可用的采集谱图', status_code=409)

    def exposed_band(self, repeat, ccd, interval):
        self._validate_interval(interval)
        return self.band(repeat, ccd, interval=interval)

    def point_frames(self, repeat, ccd):
        from .codec import _pack_uint16

        if ccd not in self.ccds:
            raise AcquisitionError('acquisition_observation_ccd_invalid', 'CCD 不在当前转角的采集范围内')
        sample = self._sample(repeat)
        if sample['finalized'] and self.task['sample_kind'] != 'preheat':
            band = next((row for row in band_rows(self.db, sample['id']) if row['ccd_index'] == ccd
                         and row.get('turn_index', self.turn_index) == self.turn_index), None)
            if not band or band['storage_mode'] != 'full_interval':
                raise AcquisitionError('acquisition_observation_interval_unavailable', '当前谱带没有保留分时帧', status_code=409)
        frames = self._frames(repeat, ccd, allow_paused=True)
        point_count = self.layout['points_per_ccd']
        phases = {phase: [row for row in frames if row['phase'] == phase] for phase in ('burn', 'dark')}
        if not frames or any([row['frame_index'] for row in rows] != list(range(len(rows)))
                             or any(len(row.get('points', ())) != point_count for row in rows)
                             for rows in phases.values()):
            raise AcquisitionError('acquisition_observation_frames_unavailable', '当前 CCD 没有连续可读的分时帧', status_code=409)
        data = b''.join(_pack_uint16(row['points']) for rows in phases.values() for row in rows)
        return {
            'record_id': f'capture:{self.task["id"]}:{self.turn_index}:{repeat}',
            'sample_name': sample['sample_name'], 'ccd_index': ccd, 'source_sha256': '',
            'pre_excitation_seconds': self.task['pre_excitation_seconds'],
            'burn_cycle_seconds': self.task['burn_cycle_seconds'], 'dark_cycle_seconds': self.task['dark_cycle_seconds'],
            'burn_count': len(phases['burn']), 'dark_count': len(phases['dark']), 'point_count': point_count,
            'frames_base64': b64encode(data).decode('ascii'),
        }

    def _validate_interval(self, interval):
        if not 1 <= interval[0] <= interval[1] <= self.task['burn_frame_count']:
            raise AcquisitionError('acquisition_observation_interval_invalid', '曝光区间超出当前记录的燃烧帧范围')

    def correct(self, repeat, scope, interval, frame, prior_positions, ccd, frame_sha256):
        if frame is not None and interval is not None:
            raise AcquisitionError('acquisition_observation_interval_unavailable', '原始燃烧帧不能应用分时区间')
        if interval is not None:
            self._validate_interval(interval)
        if frame is not None and self.band(repeat, ccd, frame=frame)['frame_sha256'] != frame_sha256:
            raise AcquisitionError('acquisition_observation_frame_changed', '观察帧已更新，请重选当前帧后校线', status_code=409)
        settings = self.method_lines()
        lines = settings['lines']
        if not lines or scope == 'reference' and not any(line['reference_baseline'] for line in lines):
            raise AcquisitionError('acquisition_observation_lines_missing', '当前转角没有可校正的参考线或谱线')

        sample = self._sample(repeat)
        supports_interval = frame is None and sample['storage_mode'] == 'full_interval'

        def interval_for(line):
            return interval or (line['observation_interval'] if supports_interval else None)

        def values_for(ccd, selected_interval):
            return self.band(repeat, ccd, interval=selected_interval, frame=frame)['points']

        positions = correct_workbench_positions(lines, lambda line: (line['ccd_index'], line['point_index']),
            values_for, reference_only=scope == 'reference', prior_positions=prior_positions, interval_for=interval_for)
        return [{'id': line['id'], 'point': point, 'found': found}
                for line, target, point, found in positions if target is not None and point is not None and isfinite(point)]
