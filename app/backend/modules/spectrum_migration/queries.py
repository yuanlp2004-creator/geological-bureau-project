"""Read-only views of committed legacy spectra. No new connection or file I/O."""

from __future__ import annotations

import sqlite3


class SpectrumSources:
    @staticmethod
    def index_sql(*, include_summary: bool) -> str:
        """Do not even reference frame buffers when only listing files."""
        columns = "id, format, source_sha256, sample_name, band_name, long_name, details_json"
        if include_summary:
            columns += """, record_index, band_id, sample_no, measure_time, frame_count,
                ccd_count, points_per_ccd, ignition_json, mean_blob IS NOT NULL AS has_mean,
                burn_adcs_blob IS NOT NULL AS has_burn, dark_adcs_blob IS NOT NULL AS has_dark"""
        return f"(SELECT {columns} FROM spectrum_bands)"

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
        return [selected[key] for key in identifiers if key in selected]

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
