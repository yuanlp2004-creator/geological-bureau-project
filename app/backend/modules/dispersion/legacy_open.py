"""Open a validated WDT snapshot as a completed, reusable calibration task."""
import hashlib
import json
from ...db import utc_now
from ..devices import DeviceProfiles
from ..methods import OpticalCatalog
from ..spectrum_migration import SpectrumMigrationService, SpectrumSources
from .values import DispersionError, _json


def open_records(service, identifiers, actor):
    """Resolve one WDT under the writer lock. Preserve input order and first live match."""
    if not identifiers:
        return []
    with service.database.write() as db:
        db.execute("BEGIN IMMEDIATE")
        existing = {}
        for row in db.execute('SELECT id,condition_json FROM dispersion_tasks WHERE discarded_at IS NULL ORDER BY id'):
            condition = json.loads(row['condition_json'])
            if 'source_record_id' in condition:
                existing.setdefault((condition['source_record_id'], condition.get('source_sha256')), row['id'])
        ids = []
        headers = {row['id']: row for row in SpectrumSources(db).analysis_headers(identifiers)}
        for identifier in identifiers:
            source = headers.get(identifier) or SpectrumMigrationService.source_record(db, identifier)
            if source['format'] != 'wdt':
                raise DispersionError('dispersion_wdt_required', '色散曲线只接受 WDT 文件')
            key = (identifier, source['source_sha256'])
            if key not in existing:
                source = SpectrumMigrationService.source_record(db, identifier)
                existing[key] = _create(service, db, identifier, source, actor)
            ids.append(existing[key])
        return ids


def _create(service, db, identifier, source, actor):
    geometry = json.loads(source['layout_json'])
    ignition = json.loads(source['ignition_json'])
    key = hashlib.sha256(_json(geometry).encode()).hexdigest()[:20]
    name = '旧 WDT 布局 ' + key
    catalog = OpticalCatalog(db)
    layout = catalog.layout(name)
    now = utc_now()
    if layout is None:
        layout = catalog.layout(catalog.add_layout(name, geometry, now))
    profile = DeviceProfiles(db).first_for_import()
    if profile is None:
        raise DispersionError('device_profile_not_found', '缺少色散任务档案')
    count, dark = int(ignition['burn_count']), int(ignition['dark_count'])
    if not 1 <= count <= 255 or not 0 <= dark <= 20:
        raise DispersionError('dispersion_source_frames_invalid', 'WDT 帧数超出色散任务支持范围')
    task = db.execute('INSERT INTO dispersion_tasks(name,device_profile_id,ccd_layout_id,frame_count,'
                      'dark_frame_count,pre_excitation_seconds,sampling_period_seconds,ccd_indices_json,'
                      'created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                      (source['sample_name'] or '旧 WDT 色散曲线', profile['id'], layout['id'], count, dark,
                       ignition.get('pre_burn') or 0, ignition.get('burn_cyc') or 1,
                       _json(geometry['ccd_indices']), actor, now, now))
    service.repository._import_wdt(db, task.lastrowid, layout, identifier, actor, source=source)
    return task.lastrowid
