"""One short sample transfer per ignition, following TCcdBand.FillErrCcdCyc."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace

from ..devices import ACQ_BYTES, ACQ_FRAME_COUNT, ACQ_HEADER_GOOD, AcquisitionState, DeviceEvent
from .codec import _pack_uint16, _unpack_uint16
from .frame_store import store_event, verified_frames
from .monitoring_repository import attempt_key, get_monitoring_state, monitoring_config
from .values import COMPENSATED, AcquisitionError


def sample_compensations(db, sample_ids: list[int]) -> dict[int, str]:
    """One lookup for a page of saved repeats, including corrections outside the live decision log."""
    if not sample_ids:
        return {}
    rows = db.execute("""
        SELECT s.id AS sample_id, d.repeat_index, d.turn_index, d.attempt, d.reason,
               json_extract(m.state_json, '$.accepted_attempts') AS winners
        FROM acquisition_samples s
        JOIN acquisition_monitoring_decisions d ON d.task_id=s.task_id AND d.repeat_index=s.repeat_index
        LEFT JOIN acquisition_monitoring_state m ON m.task_id=s.task_id
        WHERE s.id IN (SELECT value FROM json_each(?)) AND s.status='completed' AND s.finalized
          AND d.decision='correct' AND json_extract(d.observed_json, '$.compensated')=1
        ORDER BY d.id
    """, (json.dumps(sample_ids),))
    grouped: dict[int, list[str]] = {}
    for row in rows:
        key = attempt_key(row['repeat_index'], row['turn_index'])
        if row['attempt'] == json.loads(row['winners'] or '{}').get(key, 0):
            grouped.setdefault(row['sample_id'], []).append(row['reason'])
    return {sample_id: '。'.join(notices) for sample_id, notices in grouped.items()}


def compensation_notices(db, task_id, repeat_index=None, *, winners=None):
    rows = db.execute(
        "SELECT repeat_index,turn_index,attempt,reason FROM acquisition_monitoring_decisions "
        "WHERE task_id=? AND decision='correct' AND json_extract(observed_json,'$.compensated')=1 "
        "AND (? IS NULL OR repeat_index=?) ORDER BY id", (task_id, repeat_index, repeat_index),
    ).fetchall()
    if not rows:
        return []
    if winners is None:
        winners = get_monitoring_state(db, task_id)['accepted_attempts']
    return [row['reason'] for row in rows
            if row['attempt'] == winners.get(attempt_key(row['repeat_index'], row['turn_index']), 0)]


def source_indices(phase: str, index: int, count: int) -> tuple[int, ...]:
    if count < 2 or not 0 <= index < count or phase not in ('burn', 'dark'):
        raise AcquisitionError('sample_frame_gap', '缺帧所在阶段没有可用的相邻帧')
    if index == count - 1:
        return (index - 1,)
    if phase == 'dark' or index == 0:
        return (index + 1,)
    return index - 1, index + 1


def _gap(db, task, state):
    # The warning decision is immutable, even if a later peak warning changed the live observation.
    row = db.execute(
        "SELECT * FROM acquisition_monitoring_decisions WHERE id=? AND task_id=? AND repeat_index=? "
        "AND attempt=? AND decision='warn'",
        (state['pending_gap_id'], task['id'], task['current_repeat_index'], state['attempt']),
    ).fetchone()
    if row is None:
        raise AcquisitionError('sample_frame_gap', '找不到本轮短收记录')
    details = json.loads(row['observed_json'])
    return row, DeviceEvent('frame_gap', AcquisitionState.DEBUGGING, frame_index=row['frame_index'],
                            message=row['reason'], details=details, correlation_id=f"acquisition-{task['id']}")


def retain_gap(db, task, sample, state):
    """A stopped or failed exposure gets only the original damaged slot, never computed points."""
    if not state.get('pending_gap_id') or sample is None:
        return
    row, event = _gap(db, task, state)
    store_event(db, task, sample, event.details['phase'], row['frame_index'], event, event.details['elapsed_ms'],
                damaged=True, damage_code=event.details['code'], damage_message=event.message,
                attempt=state['attempt'], monitoring=event.details,
                isolate_attempts=monitoring_config(task).get('isolated', False))
    state.pop('pending_gap_id')


def compensate(db, task, sample, state, turn_index):
    row, gap = _gap(db, task, state)
    details = gap.details
    phase, index = details['phase'], row['frame_index']
    if (task['task_kind'] != 'sample' or sample['sample_kind'] == 'preheat' or row['turn_index'] != turn_index
            or len(state['frame_gaps']) != 1 or details.get('transport') != 'serial'
            or details.get('code') != 'serial_frame_incomplete' or details.get('phase_index') != index
            or details.get('headers') != [ACQ_HEADER_GOOD] * ACQ_FRAME_COUNT
            or not 0 < details['actual'] < ACQ_BYTES or details['byte_length'] != details['actual']
            or details['expected'] != ACQ_BYTES
            or (index == task[f'{phase}_frame_count'] - 1 and (phase == 'dark' or not task['dark_frame_count']))):
        raise AcquisitionError('sample_frame_gap', '缺帧不符合单次补偿条件，未生成正式谱带')
    sources = source_indices(phase, index, task[f'{phase}_frame_count'])
    isolated = monitoring_config(task).get('isolated', False)
    checked = verified_frames(db, task, sample, turn_index, state['attempt'], isolated=isolated, missing=(phase, index))
    if checked is None:
        raise AcquisitionError('sample_frame_gap', '其余帧不完整或校验失败，无法补偿')
    selected, neighbours = checked
    ccds, hashes = [], {}
    for ccd in selected:
        originals = [neighbours[n, ccd] for n in sources]
        values = [_unpack_uint16(item['points_blob'], item['points_count']) for item in originals]
        # Delphi's shr 1 truncates the sum without narrowing the operands to uint16.
        points = values[0] if len(values) == 1 else [(a + b) >> 1 for a, b in zip(*values, strict=True)]
        ccds.append({'ccd_index': ccd, 'points': points})
        hashes[str(ccd)] = {'sources': [item['points_sha256'] for item in originals],
                            'derived': hashlib.sha256(_pack_uint16(points)).hexdigest()}
    numbers = '、'.join(str(n + 1) for n in sources)
    method = '复制' if len(sources) == 1 else '逐点平均'
    label = '燃烧' if phase == 'burn' else '空白'
    from .turns import context
    plan, _ = context(db, task['id'])
    prefix = f"转角 {plan['plan'][turn_index]['angle_deg']:g}° " if plan and plan['multiple'] else ''
    summary = f'{prefix}{label}第 {index + 1} 帧短收，已用第 {numbers} 帧{method}补偿'
    evidence = {**details, 'compensated': True, 'source_indices': sources, 'point_hashes': hashes,
                'gap_decision_id': row['id'], 'algorithm': 'copy' if len(sources) == 1 else 'floor_mean'}
    derived = replace(gap, event_type='frame_compensated', ccds=ccds, message=summary, details=evidence)
    store_event(db, task, sample, phase, index, derived, details['elapsed_ms'], damage_code=COMPENSATED,
                damage_message=summary, attempt=state['attempt'], monitoring=evidence, isolate_attempts=isolated)
    state.pop('pending_gap_id')
    state.pop('frame_gaps')
    return summary, evidence


def describe_frame(item, *, evidence):
    """The evidence endpoint describes the physical transfer, even after successful compensation."""
    if item.get('damage_code') != COMPENSATED:
        return
    item['compensated'] = True
    if evidence:
        item['derived_points_sha256'] = item['points_sha256']
        item.pop('points', None)
        item.update(damaged=1, points_count=0, points_sha256=None, peak_value=None,
                    peak_position=None, integral_value=None, damage_code='serial_frame_incomplete')
        if 'accepted' in item:
            item['accepted'] = 0
