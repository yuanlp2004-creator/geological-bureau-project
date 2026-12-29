"""Recent print/export inputs. Only live, authorized sources can appear in the list."""
from __future__ import annotations

import json

from ...audit import record_event
from ..result_migration import ResultMigrationService
from .errors import PostProcessingError


_ACTIONS = {
    'reports': ('report.create', 'report.export', 'report.export.prepare', 'report.print'),
    'intensity': ('analysis.intensity.output', 'postprocessing.intensity.output', 'postprocessing.export'),
    'full-time': ('postprocessing.full_time.export',),
}


def _intensity_keys(event, info):
    action = event['action']
    cancelled = (info.get('print_job') or {}).get('status') == 'cancelled'
    if action == 'analysis.intensity.output':
        # Automatic table previews use this same endpoint with all output choices off.
        options = info.get('options') or {}
        printed = options.get('print_intensity') and not cancelled
        if printed or any(options.get(k) for k in ('export_format', 'save_intensity', 'print_to_text')):
            return [str(event['target_id'])]
        return []
    if cancelled or (action == 'postprocessing.export' and event['target_type'] != 'legacy_intensity'):
        return []
    return [f'pdt:{i}' for i in info.get('record_ids', info.get('sources', []))]


def _recent_first(db, tab, sources):
    """Fold old outputs and later opens into the existing data, without duplicating file content."""
    by_id = {item['id']: item for item in sources}
    if not by_id:
        return []
    files = {item['source_sha256']: item for item in sources if 'source_sha256' in item}
    order = {key: (item['created_at'] or '', 0) for key, item in by_id.items()}
    reports = {}
    actions = ('legacy_migration.open', 'postprocessing.source.select', *_ACTIONS[tab])
    events = db.execute(f"""
        SELECT id, action, target_type, target_id, details_json, created_at FROM audit_events
        WHERE action IN ({','.join('?' for _ in actions)}) ORDER BY id
    """, actions)
    for event in events:
        action, target = event['action'], event['target_id']
        info = json.loads(event['details_json'])
        if action == 'legacy_migration.open':
            item = files.get(info['source_sha256'])
            if not item or item['kind'] != info['format']:
                continue
            item['name'] = info['name']
            keys = [item['id']]
        elif action == 'postprocessing.source.select':
            if info['tab'] != tab:
                continue
            keys = [info['source_id']]
        elif tab == 'reports':
            if action == 'report.create':
                reports[target] = [str(i) for i in info.get('run_ids') or []] + [
                    f'dat:{i}' for i in info.get('legacy_result_ids') or []
                ]
            if info.get('status') == 'failed':
                continue
            keys = reports.get(target, [])
        elif tab == 'full-time':
            keys = [info.get('source_id')]
        else:
            keys = _intensity_keys(event, info)
        for key in keys:
            if key in order:
                order[key] = max(order[key], (event['created_at'], event['id']))
    return sorted(by_id.values(), key=lambda item: order[item['id']], reverse=True)


class OutputSources:
    def __init__(self, database, analysis, full_time):
        self.database = database
        self.analysis = analysis
        self.full_time = full_time

    def options(self, tab, *, include_analysis, include_pdt, requested=None):
        result = self.full_time.options(requested) if tab == 'full-time' else {'sources': []}
        with self.database.read() as db:
            sources = result['sources']
            if tab != 'full-time' and include_analysis:
                for row in self.analysis.bind_report_inputs(db).completed_sources():
                    sources.append({**row, 'id': str(row['id']), 'record_id': row['id'], 'kind': 'analysis'})
            if tab == 'reports' or (tab == 'intensity' and include_pdt):
                fmt = 'dat' if tab == 'reports' else 'pdt'
                for row in ResultMigrationService.output_sources(db, fmt):
                    sources.append({**row, 'id': f"{fmt}:{row['id']}", 'record_id': row['id'], 'kind': fmt,
                                    'name': row['name'] or f"{fmt.upper()} #{row['id']}"})
            result['sources'] = _recent_first(db, tab, sources)
        return result

    def select(self, tab, source_id, actor, **access):
        result = self.options(tab, requested=source_id, **access)
        sources = result['sources']
        for index, item in enumerate(sources):
            if item['id'] == source_id:
                with self.database.write() as db:
                    record_event(db, actor, 'postprocessing.source.select', 'postprocessing', None,
                                 {'tab': tab, 'source_id': source_id})
                sources.insert(0, sources.pop(index))
                return result
        raise PostProcessingError('output_source_missing', '数据来源不可用，请刷新后重试', status_code=404)
