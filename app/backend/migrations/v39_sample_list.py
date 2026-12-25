"""Keep list edits separate from acquired spectra, queue assignments and frozen analyses."""


def _migrate_v39(connection):
    if not any(row[1] == 'inherited_from_sample_id' for row in connection.execute(
            'PRAGMA table_info(acquisition_saved_line_positions)')):
        connection.execute('ALTER TABLE acquisition_saved_line_positions ADD COLUMN '
                           'inherited_from_sample_id INTEGER REFERENCES acquisition_samples(id)')
    connection.execute("""
        CREATE TABLE IF NOT EXISTS acquisition_sample_list (
            sample_id INTEGER PRIMARY KEY REFERENCES acquisition_samples(id),
            sort_slot INTEGER REFERENCES acquisition_samples(id),
            hidden_at TEXT
        )
    """)
