"""Seed an isolated browser batch with repeat groups and saved method intensities."""
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.auth import AuthService
from backend.config import AppConfig
from backend.db import Database
from backend.runtime import Runtime
from tests.test_s17_quality_curves import _seed_completed_run


def seed(directory: Path) -> int:
    config = AppConfig(data_dir=directory)
    assert not config.database_path.exists()
    database = Database(config.database_path)

    def save_method_intensities(payload):
        for index, point in enumerate(payload['lines'][0]['standard_points'], 1):
            point.update(original_intensity=index, adjusted_intensity=index, intensity_valid=True)
        return payload

    run_id, _ = _seed_completed_run(
        database,
        payload_transform=save_method_intensities,
        sample_specs={
            'S1': [2.], 'S2': [4.], 'S3': [6.], 'S4': [8.],
            **{f'QA-{index:03d}': [2. + index / 1000] for index in range(1, 495)},
            'N1': [4.4, 4.8],
        },
        split_normal_repeats=True,
    )
    AuthService(database).bootstrap('curve-reviewer', 'curve-reference-test')
    analysis = Runtime(config, database=database).analysis_service()
    analysis.build_quality(run_id, 1)
    analysis.fit_standard_curve(run_id, 'L1', {'reason': '准备校正回归数据'}, 1)
    return run_id


if __name__ == '__main__':
    print(json.dumps({'run_id': seed(Path(sys.argv[1]))}))
