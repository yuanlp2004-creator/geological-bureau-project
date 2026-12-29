"""Shared presentation order for the capture list, numbering and analysis selection."""
from ...db import utc_now
from .samples import SampleQueries
from .values import AcquisitionError, _json


SLOT_TIME_SQL = "coalesce(julianday(json_extract(source.simulator_json,'$.measure_time')), julianday(slot.completed_at))"


def require_visible(db, sample_ids):
    if db.execute("SELECT 1 FROM acquisition_sample_list WHERE hidden_at IS NOT NULL "
                  "AND sample_id IN (SELECT value FROM json_each(?)) LIMIT 1", (_json(sample_ids),)).fetchone():
        raise AcquisitionError('sample_list_hidden', '样品已从列表移除，不能继续修改', status_code=409)


def ordered_slots(db, version_id=None, *, file_group=None):
    # Reassign slots, not timestamps. A partial reorder keeps unrelated rows in place.
    where = ' AND t.method_version_id=?' if version_id is not None else ''
    params = [] if version_id is None else [version_id]
    if file_group is not None:
        where += f' AND {SampleQueries.FILE_GROUP_SQL}=?'
        params.append(file_group)
    return db.execute("""
        SELECT s.id,t.method_version_id,slot.id AS slot,t.id AS task_id,
               json_extract(t.excitation_condition_json,'$.sample_session_id') AS session_id
        FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id
        LEFT JOIN acquisition_sample_list l ON l.sample_id=s.id
        JOIN acquisition_samples slot ON slot.id=coalesce(l.sort_slot,s.id)
        JOIN acquisition_tasks source ON source.id=slot.task_id
        WHERE s.finalized=1 AND s.status='completed' AND t.task_kind='sample' AND s.sample_kind!='preheat'
          AND t.discarded_at IS NULL AND l.hidden_at IS NULL
          AND NOT coalesce(json_extract(t.excitation_condition_json,'$.capture_turn.multiple'),0)
          AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id)
        """ + where + f" ORDER BY {SLOT_TIME_SQL}, slot.id", params)


def sample_order(db, version_id=None):
    counts = {}
    result = {}
    for row in ordered_slots(db, version_id):
        sample_id, version = row['id'], row['method_version_id']
        counts[version] = counts.get(version, 0) + 1
        result[sample_id] = counts[version]
    return result


def manage_samples(repository, db, ids, remove_id, original, actor, *, analysis_run_id=None):
    selected = set(ids)
    if len(selected) != len(ids) or remove_id in selected or (not ids and not remove_id):
        raise AcquisitionError('sample_list_invalid', '请核对样品列表，样品不能重复')
    requested = selected | ({remove_id} if remove_id else set())
    current = [row for row in ordered_slots(db) if row['id'] in requested]
    if len(current) != len(requested) or (original is not None and original != [row['id'] for row in current]):
        raise AcquisitionError('sample_list_changed', '样品已移除或顺序已变化，请刷新后重试', status_code=409)
    if len({row['method_version_id'] for row in current}) != 1:
        raise AcquisitionError('sample_list_method', '请选择同一方法版本的样品')
    if not analysis_run_id and len({row['session_id'] or row['task_id'] for row in current}) != 1:
        raise AcquisitionError('sample_list_batch', '摄谱列表只能调整同一批次的样品')
    # Check all active tasks in these sessions, including a newly started successor.
    busy = db.execute("""
        WITH targets AS (
            SELECT t.id,json_extract(t.excitation_condition_json,'$.sample_session_id') AS session
            FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id
            WHERE s.id IN (SELECT value FROM json_each(?))
        )
        SELECT 1 FROM acquisition_tasks t
        WHERE t.task_kind='sample' AND t.status NOT IN ('draft','completed','failed','stopped')
          AND (t.id IN (SELECT id FROM targets)
               OR json_extract(t.excitation_condition_json,'$.sample_session_id') IN (SELECT session FROM targets))
        LIMIT 1""", (_json(list(requested)),)).fetchone()
    if busy:
        raise AcquisitionError('sample_list_busy', '请先结束本批摄谱和全部重复，再调整样品列表', status_code=409)
    if remove_id:
        db.execute("""INSERT INTO acquisition_sample_list(sample_id,hidden_at) VALUES (?,?)
                      ON CONFLICT(sample_id) DO UPDATE SET hidden_at=excluded.hidden_at""", (remove_id, utc_now()))
        repository._audit(db, actor, 'acquisition.sample.hide', remove_id, {'sample_id': remove_id})
        # A historical run may be in a different order. Removing one row never reorders its siblings.
        return
    before = [row['id'] for row in current]
    if before != ids:
        db.executemany("""INSERT INTO acquisition_sample_list(sample_id,sort_slot) VALUES (?,?)
                          ON CONFLICT(sample_id) DO UPDATE SET sort_slot=excluded.sort_slot""",
                       [(sample_id, row['slot']) for sample_id, row in zip(ids, current, strict=True)])
        repository._audit(db, actor, 'acquisition.sample.order', ids[0], {'before': before, 'sample_ids': ids})
