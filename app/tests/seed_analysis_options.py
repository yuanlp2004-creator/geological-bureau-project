"""Seed the analysis workbench with a reviewed run, pending QC and a grouped draft."""
import hashlib
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import AppConfig
from backend.db import Database, utc_now
from backend.modules.acquisition_import import AcquisitionRecordImporter, ImportedAcquisition, ImportedBand
from backend.runtime import Runtime
from tests.seed_legacy_operator_workflows import seed
from tests.test_s16_analysis import _finish


def copy_row(db, table, row, **updates):
    fields = dict(row)
    fields.pop('id')
    fields.update(updates)
    return db.execute(
        f"INSERT INTO {table}({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
        tuple(fields.values()),
    ).lastrowid


def seed_quality_review(database, analysis, task, band):
    # Keep the reference and Cu positions from _sample_chain. Vary one Cu peak per
    # triplicate before import so the normal measurement and QC path raises both warnings.
    width = band['points_count']
    frame = struct.Struct(f'<{width}H')
    burns = list(frame.iter_unpack(band['burn_frames_blob']))
    darks = [list(row) for row in frame.iter_unpack(band['dark_frames_blob'])]
    sample_ids, numbering = [], []
    with database.write() as db:
        importer = AcquisitionRecordImporter().bind(db)
        for name, scales in [('QC01', (2, 1, 1)), ('QC02', (1, 1, 3))]:
            numbering.append({'name': name, 'repeats': len(scales)})
            for repeat, scale in enumerate(scales, 1):
                values = [list(row) for row in burns]
                for row in values:
                    row[901:904] = [point * scale for point in row[901:904]]
                source = b''.join(frame.pack(*row) for row in values + darks)
                record = f'{name}-{repeat}'
                _, sample_id = importer.import_record(ImportedAcquisition(
                    name=record, layout_id=task['ccd_layout_id'], method_version_id=task['method_version_id'],
                    method_id=task['method_id'], method_version=task['method_version'],
                    sample_name=name, original_sample_name=name, source_record_id=record,
                    source_sha256=hashlib.sha256(source).hexdigest(), measure_time=None,
                    interval_start=1, frame_count=len(values), bands=[ImportedBand(band['ccd_index'], width, values, darks)],
                    actor_user_id=1, created_at=utc_now(), burn_cycle_seconds=task['burn_cycle_seconds'],
                    dark_cycle_seconds=task['dark_cycle_seconds'], sampling_period_seconds=task['sampling_period_seconds'],
                    pre_excitation_seconds=task['pre_excitation_seconds']))
                sample_ids.append(sample_id)
    run = _finish(analysis, analysis.create_run({
        'name': '重复性待检查', 'acquisition_sample_ids': sample_ids, 'sample_numbering': numbering, 'slow_mode': False,
    }, 1))
    assert run['status'] == 'completed'
    snapshot = analysis.build_quality(run['id'], 1)['quality']['latest_snapshot']
    assert [group['sample_name'] for group in snapshot['groups']] == ['QC01', 'QC02']
    assert all(not group['warning_accepted'] and any(w['code'] == 'analysis_qc_id_exceeded' for w in group['warnings'])
               for group in snapshot['groups'])
    return run['id']


def seed_options(directory):
    fixture = seed(directory)
    config = AppConfig(data_dir=directory)
    database = Database(config.database_path)
    sample_ids = []
    with database.write() as db:
        task = db.execute('SELECT * FROM acquisition_tasks WHERE id=?', (fixture['source_task_id'],)).fetchone()
        sample = db.execute('SELECT * FROM acquisition_samples WHERE id=?', (fixture['sample_id'],)).fetchone()
        bands = db.execute('SELECT * FROM acquisition_sample_bands WHERE sample_id=?', (sample['id'],)).fetchall()
        assert bands
        for task_name, kind in [('管理重复组', 'normal'), ('标准重复组', 'standard')]:
            task_id = copy_row(db, 'acquisition_tasks', task, name=task_name, sample_name='同名样', sample_kind=kind, repeat_count=2)
            if kind == 'normal':
                db.execute('INSERT INTO acquisition_management_tasks VALUES (?, ?)', (task_id, task['created_at']))
            for repeat in range(2):
                sample_id = copy_row(db, 'acquisition_samples', sample, task_id=task_id, repeat_index=repeat,
                                     sample_name='同名样', sample_name_original='同名样', sample_kind=kind)
                sample_ids.append(sample_id)
                for band in bands:
                    copy_row(db, 'acquisition_sample_bands', band, sample_id=sample_id)
    analysis = Runtime(config, database=database).analysis_service()
    fixture['qc_run_id'] = seed_quality_review(database, analysis, task, bands[0])
    grouped = analysis.create_run({'name': '同名重复草稿', 'acquisition_sample_ids': sample_ids, 'slow_mode': False}, 1)
    fixture['grouped_run_id'] = grouped['id']
    (directory / 'operator-fixture.json').write_text(json.dumps(fixture), encoding='utf-8')


if __name__ == '__main__':
    seed_options(Path(sys.argv[1]))
