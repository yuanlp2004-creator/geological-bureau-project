"""Store the legacy CCD drift parameter with the device's slot configuration."""
import sqlite3


def _migrate_v34(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute('PRAGMA table_info(device_profiles)')}
    if 'allow_ccd_drift_um' not in columns:
        connection.execute(
            'ALTER TABLE device_profiles ADD COLUMN allow_ccd_drift_um INTEGER NOT NULL DEFAULT 300 '
            "CHECK(typeof(allow_ccd_drift_um) = 'integer' AND allow_ccd_drift_um BETWEEN 200 AND 500)"
        )
