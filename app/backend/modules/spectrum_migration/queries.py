"""Transaction-bound views of immutable legacy spectra and their editable number overlays."""

from __future__ import annotations

import sqlite3


class SpectrumSources:
    def numbering_rows(self, source_sha256: str) -> list[sqlite3.Row]:
        return self._db.execute("""
            SELECT b.id, b.format, b.record_index,
                   CASE WHEN n.record_key IS NULL THEN b.sample_name ELSE n.number_name END AS name,
                   coalesce(n.number_position, b.sample_no, 0) AS number,
                   CASE WHEN n.record_key IS NULL THEN 'original' ELSE 'assigned' END AS origin
              FROM spectrum_bands b LEFT JOIN spectrum_viewer_sample_numbers n ON n.record_key='raw:' || b.id
             WHERE b.source_sha256=? ORDER BY b.record_index, b.id LIMIT 1001
        """, (source_sha256,)).fetchall()

    def saved_number(self, key: str) -> sqlite3.Row | None:
        return self._db.execute(
            "SELECT number_name, number_position FROM spectrum_viewer_sample_numbers WHERE record_key=?", (key,)
        ).fetchone()

    def save_numbers(self, updates: list[tuple[str, str | None, int]]) -> None:
        """Only save overlays validated under the viewer's revision lock, never the source."""
        self._db.executemany(
            """INSERT INTO spectrum_viewer_sample_numbers(record_key,number_name,number_position) VALUES(?,?,?)
               ON CONFLICT(record_key) DO UPDATE SET number_name=excluded.number_name,number_position=excluded.number_position""",
            updates,
        )

    def numbered_sources(self, rows: list[dict]) -> list[dict]:
        """Overlay saved CDT/CMT numbers without reading or changing detector buffers."""
        keys = [f"raw:{row['id']}" for row in rows if row['format'] in {'cdt', 'cmt'}]
        overrides = {}
        for start in range(0, len(keys), 500):
            batch = keys[start:start + 500]
            marks = ','.join('?' for _ in batch)
            numbers = self._db.execute(
                f"SELECT record_key,number_name,number_position FROM spectrum_viewer_sample_numbers "
                f"WHERE record_key IN ({marks})", batch,
            )
            overrides.update((item['record_key'], item) for item in numbers)
        result = []
        for row in rows:
            number = overrides.get(f"raw:{row['id']}")
            if number is not None:
                row = row | {
                    'sample_name_original': row['sample_name'], 'sample_no_original': row['sample_no'],
                    'sample_name': number['number_name'], 'sample_no': number['number_position'],
                }
            result.append(row)
        return result

    @staticmethod
    def index_sql(*, include_summary: bool) -> str:
        """Do not even reference frame buffers when only listing files."""
        columns = """id, format, source_sha256, band_name, long_name, details_json,
                     CASE WHEN n.record_key IS NULL THEN b.sample_name ELSE n.number_name END AS sample_name"""
        if include_summary:
            # SQLite can read a BLOB's length from its record header. IS NOT NULL
            # on the buffer itself may load overflow pages even for a presence test.
            columns += """, record_index, band_id, coalesce(n.number_position, b.sample_no) AS sample_no, measure_time, frame_count,
                ccd_count, points_per_ccd, ignition_json, length(mean_blob) IS NOT NULL AS has_mean,
                length(burn_adcs_blob) IS NOT NULL AS has_burn, length(dark_adcs_blob) IS NOT NULL AS has_dark"""
        return f"""(SELECT {columns} FROM spectrum_bands b
                     LEFT JOIN spectrum_viewer_sample_numbers n ON n.record_key='raw:' || b.id)"""

    def __init__(self, connection: sqlite3.Connection):
        self._db = connection

    def get(self, identifier: int) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM spectrum_bands WHERE id=?", (identifier,)).fetchone()

    def analysis_headers(self, identifiers: list[int]) -> list[dict]:
        """Keep the input order without loading a single mean, burn or dark buffer."""
        selected = {}
        # Support installations with SQLite's older 999-variable limit.
        for start in range(0, len(identifiers), 500):
            batch = identifiers[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = self._db.execute(f"""
                SELECT id, format, source_sha256, record_index, sample_no, sample_name,
                       layout_json, ignition_json, measure_time
                  FROM spectrum_bands WHERE id IN ({placeholders})
            """, batch)
            selected.update((row["id"], dict(row)) for row in rows)
        return self.numbered_sources([selected[key] for key in identifiers if key in selected])

    def trace(self, identifier: int, *, burn: bool = False, dark: bool = False) -> sqlite3.Row | None:
        """Load only the requested phases. A full-time buffer can span hundreds of MB."""
        burn_column = "burn_adcs_blob" if burn else "NULL AS burn_adcs_blob"
        dark_column = "dark_adcs_blob" if dark else "NULL AS dark_adcs_blob"
        return self._db.execute(f"""
            SELECT id, format, source_sha256, record_index, band_id, sample_name, sample_no,
                   band_name, long_name, measure_time, real_ref_step, ccd_count, points_per_ccd, layout_json,
                   ignition_json, details_json, bad_frame_indices_json, mean_blob, mean_sha256,
                   burn_sha256, dark_sha256, {burn_column}, {dark_column}
            FROM spectrum_bands WHERE id=?
        """, (identifier,)).fetchone()

    def full_time(self, identifier: int) -> sqlite3.Row | None:
        return self._db.execute(
            "SELECT * FROM spectrum_bands WHERE id=? AND format IN ('edt','cmt')", (identifier,)
        ).fetchone()

    def full_time_index(self, source_sha256: str | None, limit: int | None) -> list[sqlite3.Row]:
        sql = """
            SELECT id, format, source_sha256, record_index, sample_no, sample_name, band_name, long_name,
                   measure_time, frame_count, ccd_count, points_per_ccd, ccd_indices_json,
                   layout_json, ignition_json, details_json
            FROM spectrum_bands WHERE format IN ('edt','cmt')
        """
        params = []
        if source_sha256:
            sql += " AND source_sha256=? ORDER BY record_index, id"
            params.append(source_sha256)
        else:
            sql += " ORDER BY id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return self._db.execute(sql, params).fetchall()

    def evaporation_files(self) -> list[sqlite3.Row]:
        """One row per source, including provenance even when a run is missing."""
        return self._db.execute("""
            SELECT files.source_sha256, files.record_count, runs.source_json
            FROM (
                SELECT source_sha256, COUNT(*) AS record_count, MIN(import_run_id) AS run_id, MAX(id) AS latest
                FROM spectrum_bands WHERE format='edt' GROUP BY source_sha256
            ) files LEFT JOIN spectrum_migration_runs runs ON runs.id=files.run_id
            ORDER BY files.latest DESC
        """).fetchall()

    def evaporation_layouts(self, source_sha256: str) -> list[sqlite3.Row]:
        return self._db.execute(
            "SELECT layout_json FROM spectrum_bands WHERE source_sha256=? AND format='edt'", (source_sha256,)
        ).fetchall()
