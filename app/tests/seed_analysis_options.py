"""Seed the analysis workbench with two distinct runs in a disposable database."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import AppConfig
from backend.db import Database
from backend.runtime import Runtime
from tests.seed_legacy_operator_workflows import seed


def copy_row(db, table, row, **updates):
    fields = dict(row)
    fields.pop('id')
    fields.update(updates)
    return db.execute(
        f"INSERT INTO {table}({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
        tuple(fields.values()),
    ).lastrowid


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
    grouped = analysis.create_run({'name': '同名重复草稿', 'acquisition_sample_ids': sample_ids, 'slow_mode': False}, 1)
    fixture['grouped_run_id'] = grouped['id']
    (directory / 'operator-fixture.json').write_text(json.dumps(fixture), encoding='utf-8')


if __name__ == '__main__':
    seed_options(Path(sys.argv[1]))
