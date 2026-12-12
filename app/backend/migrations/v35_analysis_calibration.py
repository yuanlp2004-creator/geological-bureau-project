"""Keep the measurement anchors on the run that consumed them."""
import sqlite3


def _migrate_v35(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute('PRAGMA table_info(analysis_runs)')}
    if 'measurement_calibration_json' not in columns:
        connection.execute('ALTER TABLE analysis_runs ADD COLUMN measurement_calibration_json TEXT')
