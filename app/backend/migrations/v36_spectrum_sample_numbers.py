"""Store editable sample labels separately from source spectra and capture records."""
import sqlite3


def _migrate_v36(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS spectrum_viewer_sample_numbers (
            record_key TEXT PRIMARY KEY,
            number_name TEXT,
            number_position INTEGER NOT NULL CHECK(number_position >= 0),
            CHECK((number_name IS NULL) = (number_position = 0))
        )
    """)
