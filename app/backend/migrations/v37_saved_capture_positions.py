"""Keep saved capture positions alongside the immutable acquired spectrum."""
import sqlite3


def _migrate_v37(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS acquisition_saved_line_positions (
            sample_id INTEGER NOT NULL REFERENCES acquisition_samples(id),
            turn_index INTEGER NOT NULL CHECK(turn_index >= 0),
            positions_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(sample_id, turn_index)
        )
    """)
