"""Store captured frames and verify an isolated attempt in the caller's transaction."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from ...db import utc_now
from ..methods import OpticalCatalog
from .codec import _pack_uint16
from .values import _json


def store_event(
    db: sqlite3.Connection,
    task: sqlite3.Row,
    sample: sqlite3.Row,
    phase: str,
    frame_index: int,
    event: Any,
    virtual_time_ms: float,
    *,
    damaged: bool = False,
    damage_code: str | None = None,
    damage_message: str | None = None,
    attempt: int = 0,
    monitoring: dict[str, Any] | None = None,
    isolate_attempts: bool = False,
) -> None:
    from .turns import store_frame
    if store_frame(db, task, sample, phase, frame_index, event, virtual_time_ms, damaged,
                   attempt=attempt, monitoring=monitoring):
        return
    selected = [int(value) for value in json.loads(task["ccd_indices_json"] or "[]")]
    by_index = {int(ccd["ccd_index"]): ccd for ccd in (event.ccds or [])}
    details = event.details or {}
    for ccd_index in selected:
        ccd = by_index.get(ccd_index)
        points = ccd.get('points', []) if ccd is not None and (isolate_attempts or not damaged) else []
        blob = _pack_uint16(points) if points else None
        points_sha = hashlib.sha256(blob).hexdigest() if blob is not None else None
        if isolate_attempts:
            db.execute(
                (
                    "INSERT INTO acquisition_attempt_frames(task_id, sample_id, repeat_index, attempt, phase, "
                    "frame_index, ccd_index, points_blob, points_count, points_sha256, "
                    "raw_transfer_sha256, raw_byte_length, headers_json, virtual_time_ms, "
                    "peak_value, peak_position, integral_value, monitoring_json, damaged, damage_code, "
                    "damage_message, captured_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    task["id"],
                    sample["id"],
                    sample["repeat_index"],
                    int(attempt),
                    phase,
                    frame_index,
                    ccd_index,
                    blob,
                    len(points),
                    points_sha,
                    details.get("sha256"),
                    int(details.get("byte_length", 0)),
                    _json(details.get("headers", [])),
                    virtual_time_ms,
                    max(points) if points else None,
                    points.index(max(points)) if points else None,
                    float(sum(points)) if points else None,
                    _json(monitoring or {}),
                    int(damaged or ccd is None),
                    damage_code,
                    damage_message,
                    utc_now(),
                ),
            )
        else:
            db.execute(
                (
                    "INSERT INTO acquisition_frames(task_id, sample_id, repeat_index, phase, "
                    "frame_index, ccd_index, points_blob, points_count, points_sha256, "
                    "raw_transfer_sha256, raw_byte_length, headers_json, virtual_time_ms, "
                    "peak_value, peak_position, integral_value, damaged, damage_code, "
                    "damage_message, captured_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "?, ?, ?, ?, ?, ?)"
                ),
                (
                    task["id"],
                    sample["id"],
                    sample["repeat_index"],
                    phase,
                    frame_index,
                    ccd_index,
                    blob,
                    len(points),
                    points_sha,
                    details.get("sha256"),
                    int(details.get("byte_length", 0)),
                    _json(details.get("headers", [])),
                    virtual_time_ms,
                    max(points) if points else None,
                    points.index(max(points)) if points else None,
                    float(sum(points)) if points else None,
                    int(damaged or ccd is None),
                    damage_code,
                    damage_message,
                    utc_now(),
                ),
            )


def verified_frames(db, task, sample, turn_index, attempt, *, isolated=True, missing=None):
    """Check the complete physical grid, optionally excluding exactly one known short transfer."""
    from .turns import context
    config, _ = context(db, task['id'])
    if config and config['multiple']:
        turn = config['plan'][turn_index]
        ccds = turn['ccd_indices']
        count = turn['geometry']['points_per_ccd']
        rows = db.execute('SELECT * FROM acquisition_turn_frames WHERE task_id=? AND repeat_index=? '
                          'AND turn_index=? AND attempt=?', (task['id'], sample['repeat_index'], turn_index, attempt))
    else:
        ccds = json.loads(task['ccd_indices_json'])
        count = OpticalCatalog(db).points_per_ccd(task["ccd_layout_id"])
        if isolated:
            rows = db.execute('SELECT * FROM acquisition_attempt_frames WHERE sample_id=? AND attempt=?', (sample['id'], attempt))
        else:
            rows = db.execute('SELECT * FROM acquisition_frames WHERE sample_id=?', (sample['id'],))
    expected = {(phase, frame_index, ccd) for phase in ('burn', 'dark')
                for frame_index in range(task[f'{phase}_frame_count']) if (phase, frame_index) != missing for ccd in ccds}
    neighbours = {}
    for row in rows:
        key = (row['phase'], row['frame_index'], row['ccd_index'])
        blob = row['points_blob'] or b''
        if (key not in expected or row['damaged'] or row['points_count'] != count or
                len(blob) != count * 2 or hashlib.sha256(blob).hexdigest() != row['points_sha256']):
            return None
        if missing and row['phase'] == missing[0] and abs(row['frame_index'] - missing[1]) == 1:
            neighbours[row['frame_index'], row['ccd_index']] = row
        expected.remove(key)
    return None if expected else (ccds, neighbours)


def attempt_complete(db, task, sample, turn_index, attempt):
    return verified_frames(db, task, sample, turn_index, attempt) is not None


def store_damaged(
    db: sqlite3.Connection,
    task: sqlite3.Row,
    sample: sqlite3.Row,
    phase: str,
    frame_index: int,
    event: Any,
    *,
    attempt: int = 0,
    monitoring: dict[str, Any] | None = None,
    isolate_attempts: bool = False,
) -> None:
    details = event.details or {}
    store_event(
        db,
        task,
        sample,
        phase,
        frame_index,
        event,
        virtual_time(task, sample["repeat_index"], phase, frame_index),
        damaged=True,
        damage_code=str(details.get("code", "device_fault")),
        damage_message=event.message or "CCD 帧损坏",
        attempt=attempt,
        monitoring=monitoring,
        isolate_attempts=isolate_attempts,
    )


def virtual_time(task: sqlite3.Row, repeat_index: int, phase: str, frame_index: int) -> float:
    per_repeat = float(task["pre_excitation_seconds"]) + (
        int(task["burn_frame_count"]) + int(task["dark_frame_count"])
    ) * float(task["sampling_period_seconds"])
    offset = float(task["countdown_seconds"]) + repeat_index * per_repeat + float(task["pre_excitation_seconds"])
    if phase == "dark":
        offset += int(task["burn_frame_count"]) * float(task["sampling_period_seconds"])
    return (offset + frame_index * float(task["sampling_period_seconds"])) * 1000
