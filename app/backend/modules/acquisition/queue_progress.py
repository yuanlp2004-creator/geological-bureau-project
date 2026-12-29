"""Read-only queue progress across independent sample acquisition sessions."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from ..sample_queues import SampleQueueService


VISIBLE_TASK = """t.discarded_at IS NULL AND (
    NOT EXISTS(SELECT 1 FROM acquisition_samples s
        JOIN acquisition_sample_disposals d ON d.sample_id=s.id WHERE s.task_id=t.id)
    OR EXISTS(SELECT 1 FROM acquisition_samples s WHERE s.task_id=t.id
        AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id))
)"""
FORMAL_QUEUE_TASK = """t.task_kind='sample' AND t.sample_kind!='preheat'
    AND t.queue_id IS NOT NULL AND t.queue_item_id IS NOT NULL"""


@dataclass
class QueueSummary:
    representative_id: int
    task_ids: set[int]
    progress: dict[str, Any]


def _summarize(queue: dict[str, Any], tasks: list[sqlite3.Row]) -> QueueSummary:
    items = queue['items']
    pending = {key: row for key, row in items.items() if SampleQueueService.pending(row)}
    target = next(iter(pending.values()), None)
    # The queue item's actual result, not the number of tasks or repeats, marks completion.
    winner = next((task for task in tasks if task['status'] == 'completed' and task['can_copy']
                   and task['queue_item_id'] in items and task['result_sha256']
                   and task['result_sha256'] == items[task['queue_item_id']]['spectrum_hash']), None)
    representative = winner or tasks[0]
    resume = None
    owners = [task for task in tasks if task['status'] not in ('draft', 'completed', 'failed', 'stopped')]
    active = next((task for task in owners if task['status'] != 'between_repeats'), None)
    if active or owners:
        # Never suggest advancing past an unconfirmed stop, a partial repeat, or a legacy conflict.
        representative = active or owners[0]
        item_id = representative['queue_item_id']
        if item_id in pending:
            target = pending[item_id]
            if (not active and sum(task['queue_item_id'] == item_id for task in owners) == 1
                    and _matches(representative, target)):
                resume = representative['id']
    elif target:
        # A newer retry supersedes a failed attempt. Never revive an old draft from another batch.
        attempt = max((task for task in tasks if task['queue_item_id'] == target['id']),
                      key=lambda task: task['id'], default=None)
        if attempt:
            representative = attempt
            if attempt['status'] == 'draft' and _matches(attempt, target):
                resume = attempt['id']
        elif winner:
            resume = winner['id']
    return QueueSummary(representative['id'], {task['id'] for task in tasks}, {
        'queue_name': queue['name'], 'completed': len(items) - len(pending), 'total': len(items),
        'task_count': len(tasks), 'next_item_id': target['id'] if target else None,
        'next_sample_name': target['sample_name'] if target else None, 'resume_task_id': resume,
    })


def _matches(task: sqlite3.Row, item: sqlite3.Row) -> bool:
    return task['sample_name'] == item['sample_name'] and task['repeat_count'] == item['repeats']


def queue_summaries(db: sqlite3.Connection, queue_ids: set[int]) -> dict[int, QueueSummary]:
    if not queue_ids:
        return {}
    queues = SampleQueueService.capture_rows(db, queue_ids)
    members = defaultdict(list)
    for task in db.execute(
        f"""SELECT t.id, t.queue_id, t.queue_item_id, t.status, t.sample_name, t.repeat_count, t.result_sha256,
                   json_type(t.simulator_json,'$.sample') IS NOT NULL
                   AND json_type(t.simulator_json,'$.seed') IS NOT NULL AS can_copy
            FROM acquisition_tasks t WHERE t.queue_id IN ({','.join('?' for _ in queue_ids)})
                AND {FORMAL_QUEUE_TASK} AND {VISIBLE_TASK}
            ORDER BY t.updated_at DESC, t.id DESC""", tuple(queue_ids)):
        members[task['queue_id']].append(task)
    return {qid: _summarize(queues[qid], tasks) for qid, tasks in members.items() if qid in queues}
