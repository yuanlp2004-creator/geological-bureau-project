"""Ordered cross-source catalog and version-checked sample numbers."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ...db import Database, utc_now
from ..result_migration import ResultSources
from ..spectrum_migration import SpectrumSources
from .values import SpectrumViewerError, _finite, _json


class SpectrumCatalog:
    def __init__(self, database: Database):
        self.database = database

    def list(
        self, *, kind: str = "all", limit: int = 100, angle_deg: float | None = None, offset: int = 0,
        query: str = "", scope: str = "all", group: str = "",
    ) -> list[dict[str, Any]]:
        with self.database.read() as db:
            # Large records have their angle after the frame buffers. Map a
            # bounded window on this read connection only, never on a writer.
            if group.startswith('raw:') and limit > 200:
                db.execute('PRAGMA mmap_size = 1073741824')
            rows = self._catalog_rows(
                db, scope=scope, kind=kind, query=query, angle_deg=angle_deg, group=group,
                limit=max(1, min(int(limit), 1000)), offset=max(0, offset),
            )
            from ..acquisition import AcquisitionService
            records = []
            sample_rows = {}
            for row in rows:
                record = {key: row[key] for key in ('id', 'kind', 'format', 'source_sha256', 'sample_name', 'band_name')}
                if row['kind'] != 'result':
                    record['angle_deg'] = row['angle']
                if row['kind'] == 'sample':
                    sample_rows[row['sort_id']] = record
                    record.update(task_id=row['task_id'], task_name=row['task_name'], task_kind=row['task_kind'])
                    collection = _json(row['collection'], None)
                    if collection:
                        record.update(file_group_key='prepared:' + collection['id'], file_group_name=collection['name'])
                    elif row['turn_group'] is not None:
                        record.update(file_group_key='evaporation:' + row['turn_group'], turn_index=row['turn_index'])
                    elif row['sample_file_group'].startswith('session:'):
                        record['file_group_key'] = row['sample_file_group']
                elif row['format'] == 'dispersion':
                    record['task_name'] = row['task_name']
                record.update(_json(row['summary'], {}))
                records.append(record)
            for sample_id, message in AcquisitionService.sample_compensations(db, list(sample_rows)).items():
                sample_rows[sample_id]['compensation_notice'] = message
            if sample_rows and group.startswith(('session:', 'task:')):
                # The repeat counter starts over at each queue row. The viewer
                # must use the same batch-wide numbers as the numbering dialog.
                session = next(iter(sample_rows.values())).get('file_group_key', '')
                if session.startswith('session:'):
                    by_id = {record['id']: record for record in sample_rows.values()}
                    for entry in self._session_numbers(db, session[8:], limit=-1):
                        if (record := by_id.get(entry['record_id'])) is not None:
                            record['sample_no'] = max(0, entry['sample_no'])
            return records

    @staticmethod
    def _catalog_rows(db, *, scope, kind, query, angle_deg, group="", limit=None, offset=0):
        from ..acquisition import AcquisitionService
        from ..dispersion import DispersionService
        from ..postprocessing import prepared_collection_index_sql

        if kind not in {'all', 'raw', 'result', 'sample'}:
            raise SpectrumViewerError("spectrum_kind_invalid", "kind must be all, raw, or result", status_code=422)
        if scope not in {'all', 'evaporation'}:
            raise SpectrumViewerError('spectrum_scope_invalid', '查看范围无效', status_code=422)

        term = query.strip().casefold()
        db.create_function('catalog_angle', 1, _finite, deterministic=True)
        db.create_function('catalog_turn_name', 2, lambda name, angle: f"{name or '未命名'} · {angle:g}°", deterministic=True)
        db.create_function('catalog_digest', 1, lambda hashes: hashlib.sha256(hashes.encode('ascii')).hexdigest(),
                           deterministic=True)
        db.create_function('catalog_search', 5, lambda identifier, name, names, band, digest:
                           ' '.join(str(value or '') for value in
                                    (identifier, name, _json(names, []), band, digest)).casefold(), deterministic=True)

        branches = []
        candidates = []
        page = limit is not None
        session_page = page and group.startswith('session:')
        params = {'term': term, 'angle': angle_deg, 'group': group, 'limit': limit, 'offset': offset}
        if page:
            params['source_limit'] = min(offset + limit, 2**63 - 1)
            params['offset'] = min(offset, 2**63 - 1)

        def add(source, prefix, rank, *, where=(), summary, **fields):
            if (group.startswith('raw:') and prefix != 'raw') or (session_page and prefix != 'sample'):
                return
            record_kind = 'raw' if prefix == 'dispersion' else prefix
            columns = {
                'id': f"'{prefix}:' || id", 'sort_id': 'id', 'kind': f"'{record_kind}'", 'rank': str(rank),
                'format': 'format', 'source_sha256': 'source_sha256', 'file_key': f"'{record_kind}:' || source_sha256",
                'task_id': 'NULL', 'task_name': 'NULL', 'task_kind': 'NULL', 'file_group_name': 'NULL',
                'sample_name': 'sample_name', 'sample_names': 'NULL', 'band_name': 'NULL', 'angle': 'NULL',
                'collection': 'NULL', 'turn_group': 'NULL', 'turn_index': 'NULL', 'sample_file_group': 'NULL',
            } | fields
            output = ['id', 'sort_id', 'kind', 'rank', 'format', 'source_sha256',
                      'task_id', 'task_name', 'task_kind']
            if page:
                columns['summary'] = summary
                output += ['sample_name', 'band_name', 'angle', 'collection', 'turn_group', 'turn_index', 'sample_file_group', 'summary']
            else:
                output += ['file_key', 'file_group_name']
            filters = list(where)
            if angle_deg is not None:
                match = f"abs(({columns['angle']}) - :angle) <= 0.000001"
                if prefix == 'sample':
                    match = f"""({match} OR EXISTS(SELECT 1 FROM json_each(turn_bands_json) b
                        WHERE abs(json_extract(b.value, '$.angle_deg') - :angle) <= 0.000001))"""
                filters.append(match)
            if term and not (prefix == 'raw' and group.startswith('raw:') and term in group[4:].casefold()):
                values = ', '.join(columns[key] for key in ('id', 'sample_name', 'sample_names', 'band_name', 'source_sha256'))
                filters.append(f'instr(catalog_search({values}), :term) > 0')
            if prefix == 'raw' and group.startswith('raw:'):
                filters.append('source_sha256 = substr(:group, 5)')
            elif prefix == 'sample' and group.startswith('task:') and group[5:].isascii() and group[5:].isdigit():
                filters.append('task_id = CAST(substr(:group, 6) AS INTEGER)')
            elif group:
                keys = f"({columns['file_key']}) = :group"
                if prefix == 'sample':
                    keys += " OR 'task:' || task_id = :group"
                filters.append(f'({keys})')
            fields_sql = ', '.join(f'{columns[key]} AS {key}' for key in output)
            restriction = ' WHERE ' + ' AND '.join(filters) if filters else ''
            if page and not session_page:
                # Keep the merge narrow. Reading details_json can traverse every
                # overflow page of a full-time band even when no BLOB is returned.
                candidates.append(f"""SELECT * FROM (
                    SELECT id AS sort_id, '{record_kind}' AS kind, {rank} AS rank
                    FROM {source}{restriction} ORDER BY sort_id DESC LIMIT :source_limit)""")
                restriction = f' WHERE id IN (SELECT sort_id FROM page_ids WHERE rank = {rank})'
            branches.append(f'SELECT {fields_sql} FROM {source}{restriction}')

        if kind in {'all', 'raw'}:
            details = "CASE WHEN json_valid(details_json) THEN details_json END"
            ignition = "CASE WHEN json_valid(ignition_json) THEN ignition_json END"
            add(f'{SpectrumSources.index_sql(include_summary=page)} raw_band', 'raw', 0, where=("format='edt'",) if scope == 'evaporation' else (),
                sample_name='sample_name',
                band_name="coalesce(nullif(band_name, ''), long_name)",
                angle=f"catalog_angle(json_extract({details}, '$.angle_deg'))",
                summary=f"""json_object('record_index', record_index, 'band_id', band_id, 'sample_no', sample_no,
                    'measure_time', measure_time, 'frame_count', frame_count,
                    'burn_count', coalesce(json_extract({ignition}, '$.burn_count'), 0),
                    'ccd_count', ccd_count, 'points_per_ccd', points_per_ccd,
                    'available', json_object('mean', json(iif(has_mean, 'true', 'false')),
                        'burn', json(iif(has_burn, 'true', 'false')),
                        'dark', json(iif(has_dark, 'true', 'false'))))""")
        if scope == 'all' and kind in {'all', 'result'} and angle_deg is None:
            payload = 'CASE WHEN json_valid(payload_json) THEN payload_json END'

            def field(key):
                return f"json_extract({payload}, '$.{key}')"

            names = field('sample_names')
            source = ResultSources.INDEX_SQL if page or term else ResultSources.FILES_SQL
            add(source, 'result', 1, sample_name=field('sample_names[0]'), sample_names=names,
                summary=f"""json_object('record_index', record_index, 'sample_names', json(coalesce({names}, '[]')),
                    'measure_time', {field('measure_time')}, 'line_count', coalesce({field('line_count')}, 0),
                    'band_count', coalesce({field('band_count')}, 0), 'sample_count', coalesce({field('sample_count')}, 0),
                    'matrix_kind', {field('matrix_kind')}, 'method_match_status', {field('method_match_status')})""")
        if kind in {'all', 'sample'}:
            collection = f"({prepared_collection_index_sql()})"
            prepared_key = f"'prepared:' || json_extract({collection}, '$.id')"
            prepared_name = f"json_extract({collection}, '$.name')"
            turn_group = "json_extract(capture_turn_json, '$.group')"
            angle = "json_extract(capture_turn_json, '$.angle_deg')"
            add(f'({AcquisitionService.spectrum_index_sql()}) sample', 'sample', 2,
                where=("task_kind='evaporation'",) if scope == 'evaporation' else (),
                format="'acquisition'", source_sha256='result_sha256', task_id='task_id', task_name='task_name',
                sample_name='sample_name',
                task_kind='task_kind', file_group_name=prepared_name,
                collection=collection, turn_group=turn_group, turn_index="json_extract(capture_turn_json, '$.turn_index')",
                file_key=f"coalesce({prepared_key}, 'evaporation:' || {turn_group}, sample_file_group)",
                sample_file_group='sample_file_group',
                band_name=f"""CASE WHEN capture_turn_json IS NOT NULL
                    THEN catalog_turn_name(coalesce(capture_band_name, nullif(sample_name, ''), task_name), {angle})
                    ELSE capture_band_name END""",
                angle=angle,
                summary="""json_object('record_index', id, 'repeat_index', repeat_index, 'sample_no', number_position,
                    'sample_name_original', sample_name_original, 'number_group', number_group,
                    'storage_mode', storage_mode, 'method_id', method_id,
                    'method_version', method_version, 'measure_time',
                    coalesce(nullif(json_extract(simulator_json, '$.measure_time'), ''), completed_at),
                    'frame_count', frame_count, 'burn_count', frame_count,
                    'turn_bands', json(turn_bands_json),
                    'ccd_count', coalesce(nullif(json_array_length(turn_bands_json), 0), json_array_length(ccd_indices_json)),
                    'points_per_ccd', points_per_ccd,
                    'available', json_object('mean', json('true'), 'burn', json(iif(storage_mode='full_interval', 'true', 'false')),
                        'dark', json(iif(storage_mode='full_interval', 'true', 'false'))))""")
        if scope == 'all' and kind in {'all', 'raw'}:
            turn_group = """CASE WHEN json_extract(condition_json, '$.capture_turn.multiple')
                THEN nullif(json_extract(condition_json, '$.capture_turn.group'), '') END"""
            angle = "json_extract(condition_json, '$.capture_turn.angle_deg')"
            file_key = f"'dispersion:' || coalesce({turn_group}, id)"
            add(f'({DispersionService.spectrum_index_sql()})', 'dispersion', 3,
                format="'dispersion'", source_sha256='catalog_digest(frame_hashes)', task_name='name',
                sample_name='name', file_key=file_key, angle=angle,
                band_name=f"""CASE WHEN ({turn_group}) IS NOT NULL THEN catalog_turn_name(
                    coalesce(json_extract(condition_json, '$.band_name'), name), {angle})
                    ELSE coalesce(json_extract(condition_json, '$.band_name'), name) END""",
                summary=f"""json_object('record_index', id, 'file_group_key', {file_key},
                    'measure_time', completed_at, 'turn_index', json_extract(condition_json, '$.capture_turn.turn_index'),
                    'frame_count', frame_count, 'burn_count', frame_count, 'ccd_count', json_array_length(ccd_indices_json),
                    'points_per_ccd', points_per_ccd, 'available', json_object('mean', json('true'), 'burn', json('true'),
                    'dark', json(iif(dark_frame_count > 0, 'true', 'false'))))""")
        if not branches:
            return ()
        if session_page:
            # Each task restarts its repeat index. Page the batch in the same
            # persisted order as sample numbering, including manual insertions.
            return db.execute(branches[0] + ' ORDER BY sample.sort_time, sample.sort_slot LIMIT :limit OFFSET :offset', params)
        order = ' ORDER BY sort_id DESC, kind, rank'
        statement = ' UNION ALL '.join(branches) + order
        if page:
            # Numeric IDs may coincide across sources. Rank identifies the source
            # even when dispersion and raw rows share the same public kind.
            keys = ' UNION ALL '.join(candidates) + order + ' LIMIT :limit OFFSET :offset'
            statement = f'WITH page_ids AS ({keys}) {statement}'
        return db.execute(statement, params)

    @staticmethod
    def file_group(record: dict) -> str:
        return record.get('file_group_key') or (f"task:{record['task_id']}" if record.get('task_id') else f"{record['kind']}:{record['source_sha256']}")

    @staticmethod
    def _sample_numbers_revision(records: list[dict]) -> str:
        return hashlib.sha256(json.dumps(records, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _session_numbers(db, identifier: str, *, task=False, limit=1001) -> list[dict]:
        from ..acquisition import AcquisitionService

        # A capture session may span many tasks. Keep acquisition order even if a later
        # queue row was prepared first. Never infer batch membership from a display name.
        index = AcquisitionService.spectrum_index_sql(sample_session=not task)
        restriction = "WHERE sample.task_id=:task_id AND sample.task_kind='sample'" if task else ''
        session, separator, _ = identifier.partition(':')
        if not task and separator:
            restriction = 'WHERE sample.sample_file_group=:file_group'
        rows = db.execute(f"""SELECT sample.id, sample.task_id, sample.queue_item_id, sample.sample_name,
                sample.number_position, sample.number_group, sample.capture_name
            FROM ({index}) sample {restriction}
            ORDER BY sample.sort_time,sample.sort_slot LIMIT :limit""",
            {'sample_session_id': session, 'file_group': 'session:' + identifier, 'task_id': identifier, 'limit': limit})
        sequence = {}
        records = []
        for row in rows:
            key = ('row', row['queue_item_id']) if not task and row['queue_item_id'] is not None else ('task', row['task_id'])
            name = row['capture_name'] or None
            number = 0 if task else (sequence.setdefault(key, len(sequence) + 1) if name else (0 if row['queue_item_id'] is not None else -1))
            # An explicit clear is a saved override, even though its number is zero.
            if row['number_position'] is not None:
                name, number = row['sample_name'], row['number_position']
            records.append({'record_id': f"sample:{row['id']}", 'sample_name': name, 'sample_no': number,
                            'number_group': row['number_group'] or f"{key[0]}:{key[1]}"})
        return records

    def _sample_number_snapshot(self, db, group: str) -> dict:
        prefix, _, identifier = group.partition(':')
        if prefix not in {'raw', 'task', 'prepared', 'session'} or not identifier:
            raise SpectrumViewerError('spectrum_numbering_group_invalid', '所选谱文件不能录入样号', status_code=422)
        if prefix == 'session':
            records = self._session_numbers(db, identifier)
        elif prefix == 'task' and identifier.isascii() and identifier.isdigit():
            records = self._session_numbers(db, identifier, task=True)
        elif prefix == 'raw':
            rows = SpectrumSources(db).numbering_rows(identifier)
            if any(row['format'] not in {'cdt', 'cmt'} for row in rows):
                raise SpectrumViewerError('spectrum_numbering_group_invalid', '所选谱文件不能录入样号', status_code=422)
            records = [{'record_id': f"raw:{row['id']}", 'sample_name': row['name'] or None, 'sample_no': row['number'],
                        'number_group': row['origin']}
                       for row in rows]
        else:
            rows = list(self._catalog_rows(db, scope='all', kind='sample', query='', angle_deg=None, group=group, limit=1001))
            if any(row['task_kind'] != 'sample' for row in rows):
                raise SpectrumViewerError('spectrum_numbering_group_invalid', '所选谱文件不能录入样号', status_code=422)
            summaries = [(row, json.loads(row['summary'])) for row in rows]
            summaries.sort(key=lambda item: (item[0]['task_id'] or 0, item[1].get('repeat_index', item[1]['record_index']), item[0]['sort_id']))
            records = [{'record_id': row['id'], 'sample_name': row['sample_name'] or None, 'sample_no': summary.get('sample_no') or 0,
                        'number_group': summary.get('number_group') or f"task:{row['task_id']}"}
                       for row, summary in summaries]
        if not records:
            raise SpectrumViewerError('spectrum_numbering_group_missing', '当前没有已保存的样品记录', status_code=404)
        if len(records) > 1000:
            raise SpectrumViewerError('spectrum_numbering_limit', '每批最多录入 1000 条样品记录', status_code=422)
        return {'records': records, 'revision': self._sample_numbers_revision(records)}

    def sample_numbers(self, group: str) -> dict:
        with self.database.read() as db:
            return self._sample_number_snapshot(db, group)

    def save_sample_numbers(self, group: str, revision: str, entries: list[dict], actor_user_id: int, *,
                            preserve_remaining: bool = False) -> dict:
        from ..sample_queues import SampleQueueError, normalize_name

        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            snapshot = self._sample_number_snapshot(db, group)
            if snapshot['revision'] != revision:
                raise SpectrumViewerError('spectrum_numbering_changed', '谱图记录或样号已变更，请重新打开录入窗口', status_code=409)
            records = snapshot['records']
            numbers = []
            sample_no = 0
            for entry in entries:
                try:
                    name, _ = normalize_name(entry['name'], 20, normalize_standards=False)
                except SampleQueueError as exc:
                    raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc
                repeats = entry['repeats']
                if bool(name) != bool(repeats):
                    raise SpectrumViewerError('spectrum_numbering_entry_invalid', '有效样号至少重复 1 次，空样为 0 次', status_code=422)
                if name:
                    sample_no += 1
                    numbers.extend([(name, sample_no)] * repeats)
                else:
                    numbers.append((None, 0))
            if len(numbers) > len(records):
                raise SpectrumViewerError('spectrum_numbering_capacity', '样号重复次数超过已保存记录数', status_code=422)
            updates = [(record['record_id'], *(numbers[index] if index < len(numbers) else (None, 0)))
                       for index, record in enumerate(records) if not preserve_remaining or index < len(numbers)]
            if group.startswith('raw:'):
                # Raw overrides only store a position. Never coalesce a new
                # prefix with a preserved tail even if their names coincide.
                if preserve_remaining:
                    reserved = {item['sample_no'] for item in records[len(updates):]}
                    available = (n for n in range(1, len(records) + 1) if n not in reserved)
                    positions = {n: next(available) for n in range(1, sample_no + 1)}
                    updates = [(key, name, positions.get(n, 0)) for key, name, n in updates]
                SpectrumSources(db).save_numbers(updates)
            else:
                from ..acquisition import AcquisitionService
                AcquisitionService.save_capture_numbers(db, group, [
                    (int(key.removeprefix('sample:')), name, number) for key, name, number in updates
                ])
            db.execute(
                """INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json,created_at)
                   VALUES (?,'spectrum.sample_numbers.save','spectrum',NULL,?,?)""",
                (actor_user_id, json.dumps({'file_group': group, 'record_count': len(records), 'updated_records': len(updates), 'sample_count': sample_no}), utc_now()),
            )
            return self._sample_number_snapshot(db, group)

    @staticmethod
    def numbered_record(db, result: dict) -> dict:
        if result['id'].startswith('sample:'):
            from ..acquisition import AcquisitionService
            numbering = AcquisitionService.capture_number(db, int(result['id'].removeprefix('sample:')))
        else:
            numbering = SpectrumSources(db).saved_number(result['id'])
        return result if numbering is None else {
            **result, 'sample_name': numbering['number_name'], 'sample_no': numbering['number_position'],
        }

    def files(self, *, scope: str = 'all', kind: str = 'all', query: str = '', angle_deg: float | None = None) -> list[dict]:
        """List logical files with the first matching record and a count."""
        from ..spectrum_migration import SpectrumMigrationService

        groups: dict[str, dict] = {}
        with self.database.read() as db:
            rows = self._catalog_rows(db, scope=scope, kind=kind, query=query, angle_deg=angle_deg)
            for row in rows:
                key = row['file_key']
                if key not in groups:
                    item = {field: row[field] for field in ('id', 'kind', 'format', 'source_sha256', 'task_id', 'task_name', 'task_kind')}
                    item['task_name'] = row['file_group_name'] or row['task_name']
                    groups[key] = item | {'key': key, 'record_count': 0}
                groups[key]['record_count'] += 1
            names = SpectrumMigrationService.file_names(db)
        return [item | {'source_filename': names.get(item['source_sha256'])} for item in groups.values()]
