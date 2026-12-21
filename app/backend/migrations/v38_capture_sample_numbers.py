"""Move confirmed capture labels into the acquisition boundary, preserving v36 evidence."""

import sqlite3


def _migrate_v38(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS acquisition_sample_numbers (
            sample_id INTEGER PRIMARY KEY REFERENCES acquisition_samples(id),
            number_name TEXT,
            number_position INTEGER NOT NULL CHECK(number_position >= 0),
            number_group TEXT NOT NULL,
            CHECK((number_name IS NULL) = (number_position = 0))
        )
    """)
    # v36 did not store which session, task or prepared collection assigned a
    # label. Keep its exact name, but never pool different tasks by guesswork.
    connection.execute("""
        INSERT INTO acquisition_sample_numbers(sample_id,number_name,number_position,number_group)
        SELECT s.id,n.number_name,n.number_position,'legacy:task:' || s.task_id
        FROM spectrum_viewer_sample_numbers n JOIN acquisition_samples s
          ON n.record_key='sample:' || s.id
        WHERE n.record_key LIKE 'sample:%'
        ON CONFLICT(sample_id) DO NOTHING
    """)
