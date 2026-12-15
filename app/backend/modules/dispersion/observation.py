"""Live and completed dispersion observations. No device control or frame mutation."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ..exposure import mean_points
from ..integrations import DamagedFrame, IntegrationTrace, MissingFrames
from .repository import DispersionRepository
from .values import DispersionError, _json


class DispersionObservations:
    def __init__(self, repository: DispersionRepository):
        self.repository = repository

    def spectrum_snapshot(self, task_id: int, ccd: int) -> dict[str, Any]:
        with self.repository.database.read() as db:
            db.execute("BEGIN")
            records = self.repository.read_spectra(db, task_id)
            if not records:
                raise DispersionError("dispersion_spectrum_not_found", "色散谱图不存在", status_code=404)
            record = records[0]
            indices = record["ccd_indices"]
            if not 0 <= ccd < len(indices):
                raise DispersionError("dispersion_point_invalid", "CCD 超出当前谱带范围")
            layout = self.repository._context(task_id, db).layout
            geometry = {
                "ccd_indices": indices, "ccd_count": len(indices), "points_per_ccd": layout["points_per_ccd"],
                "gap_points": json.loads(layout["gap_points_json"]), "point_width_um": layout["point_width"],
                "ws_cof": self.repository._reference_coefficients(db, layout),
            }
            frames = self.repository.read_frames(db, task_id, ccd_index=indices[ccd])
        return {"record": record, "layout": geometry, "frames": frames}

    def _source(self, task_id: int, ccd: int, snapshot: dict | None) -> tuple[dict, list[dict]]:
        if snapshot is not None:
            record = snapshot["record"] | {"layout": snapshot["layout"], "status": "completed"}
            return record, snapshot["frames"]

        # A live acquisition may finish while the UI requests its integrations.
        # Read status, dimensions and frames at a single SQLite snapshot.
        with self.repository.database.read() as db:
            db.execute("BEGIN")
            context = self.repository._context(task_id, db)
            task = self.repository._decode(context.task)
            task["layout"] = {
                "points_per_ccd": context.layout["points_per_ccd"],
                "point_width_um": context.layout["point_width"],
            }
            frames = self.repository.read_frames(db, task_id, ccd_index=ccd)
        return task, frames

    def point_details(self, task_id: int, ccd: int, point: int | None, *, snapshot: dict | None = None) -> dict[str, Any]:
        task, frames = self._source(task_id, ccd, snapshot)
        points_per_ccd = task['layout']['points_per_ccd']
        if ccd not in task['ccd_indices'] or (point is not None and not 0 <= point < points_per_ccd):
            raise DispersionError('dispersion_point_invalid', '点位超出当前 CCD')
        trace = IntegrationTrace(points_per_ccd, point)
        try:
            for phase in ("burn", "dark"):
                integrations = [frame for frame in frames if frame["phase"] == phase]
                expected = len(integrations)
                if task["status"] == "completed":
                    expected = task["frame_count" if phase == "burn" else "dark_frame_count"]
                trace.add_frames(phase, integrations, expected)
        except MissingFrames as exc:
            raise DispersionError("dispersion_point_frames_missing", "当前谱带的分时帧不完整", status_code=409) from exc
        except DamagedFrame as exc:
            raise DispersionError("dispersion_point_layout_invalid", "分时帧与 CCD 布局不符") from exc
        if not trace:
            raise DispersionError('dispersion_point_frames_missing', '当前谱带没有可读取的分时帧', status_code=409)
        condition = task['condition']
        ignition = condition.get('ignition', {})
        sampling = task['sampling_period_seconds']
        result = {
            'record_id': f'dispersion:{task_id}', 'sample_name': task['name'], 'ccd_index': ccd,
            'source_sha256': condition.get('source_sha256', ''),
            'pre_excitation_seconds': ignition.get('pre_burn', task['pre_excitation_seconds']),
            'burn_cycle_seconds': ignition.get('burn_cyc', sampling), 'dark_cycle_seconds': ignition.get('dark_cyc', sampling),
            **trace.details(),
        }
        if point is None:
            return result
        result["wavelength_nm"] = None
        result['sha256'] = hashlib.sha256(_json(result).encode('utf-8')).hexdigest()
        return result

    def observation_spectrum(self, task_id: int, ccd: int, start: int, end: int, *, snapshot: dict | None = None) -> dict:
        task, frames = self._source(task_id, ccd, snapshot)
        if ccd not in task['ccd_indices'] or not 1 <= start <= end <= task['frame_count']:
            raise DispersionError('dispersion_observation_range_invalid', '请选择有效的 CCD 和曝光区间')
        burns = [frame for frame in frames if frame['phase'] == 'burn' and start - 1 <= frame['frame_index'] < end]
        darks = [frame for frame in frames if frame['phase'] == 'dark']
        if [frame['frame_index'] for frame in burns] != list(range(start - 1, end)):
            raise DispersionError('dispersion_observation_frames_missing', '所选区间的燃烧帧尚未完整保存')
        complete = task['status'] == 'completed'
        if complete and [frame['frame_index'] for frame in darks] != list(range(task['dark_frame_count'])):
            raise DispersionError('dispersion_observation_frames_missing', '当前谱带缺少完整的空白帧', status_code=409)
        used_frames = burns + darks if complete else burns
        if any(len(frame['points']) != task['layout']['points_per_ccd'] for frame in used_frames):
            raise DispersionError('dispersion_observation_points_invalid', '已保存谱帧与 CCD 布局不符')
        if complete:
            ignition = task['condition'].get('ignition', {})
            period = task['sampling_period_seconds']
            points = mean_points(
                [frame['points'] for frame in burns], [frame['points'] for frame in darks],
                ignition.get('burn_cyc', period), ignition.get('dark_cyc', period),
            )
        else:
            points = [sum(values) / len(burns) for values in zip(*(frame['points'] for frame in burns))]
        return {
            'task_id': task_id, 'label': task['condition'].get('band_name', task['name']),
            'point_width_um': task['layout']['point_width_um'],
            'ccd': ccd, 'exposure': [start, end], 'points': points,
            'frame_sha256': [frame['points_sha256'] for frame in used_frames],
        }
