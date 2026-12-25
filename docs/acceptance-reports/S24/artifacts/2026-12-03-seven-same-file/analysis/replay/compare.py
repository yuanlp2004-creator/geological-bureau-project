"""Read the archived SpecDirect files and reproduce the full-batch comparisons."""

from argparse import ArgumentParser
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
import json
import re
import sqlite3
import struct
import sys

HERE = Path(__file__).resolve().parent
ANALYSIS = HERE.parent
LEGACY = ANALYSIS.parent / 'legacy'
PROJECT = HERE.parents[6]
sys.path.insert(0, str(PROJECT / 'app'))

from backend.modules.result_migration import ResultMigrationService

GROUP = re.compile(r'测量:\s*(\S+)\s+第(\d+)次摄谱\s+(.*?)(?=\s+测量:\s*\S+\s+第\d+次摄谱|\s+测量结束:)', re.S)
LINE = re.compile(
    r'(\S+)\s+(\d+\.\d+)\s+坐标:\((\d+),\s*(\d+)\)\s+[-+]?\d+\.\d+\s+'
    r'区间:\[\s*(\d+)-\s*(\d+)\]\s+峰值:\s*([-+]?\d+\.\d+)'
    r'(?:\s+背景:\s*([-+]?\d+\.\d+))?'
)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def decimal_display(value, digits):
    return float(Decimal(value).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def read_legacy(path, kind, expected_hash):
    raw = path.read_bytes()
    assert sha256(raw).hexdigest() == expected_hash, path
    return ResultMigrationService._parse(raw, kind, {})


def export_native_raw(run_hash, row_count):
    database = PROJECT / 'app/.local/runtime/same-file-new-20261203/geospectrum.sqlite3'
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as connection:
        run_id, = connection.execute('SELECT id FROM analysis_runs WHERE status=? AND result_sha256=?',
                                     ('completed', run_hash)).fetchone()
        rows = connection.execute('SELECT peak_height, background FROM analysis_line_results WHERE run_id=? ORDER BY id',
                                  (run_id,)).fetchall()
    assert len(rows) == row_count
    packed = b''.join(struct.pack('<ff', *pair) for pair in rows)
    assert list(struct.iter_unpack('<ff', packed)) == rows
    (HERE / 'new-peak-background.f32').write_bytes(packed)


def compare_peaks(recorded, pairs):
    pdt = read_legacy(ANALYSIS / '测试15-5_20261203_0422.pdt', 'pdt', recorded['raw_matrix_comparison']['old_pdt_sha256'])
    payload = pdt['payload']
    assert (payload['sample_count'], payload['band_count'], payload['line_count']) == (100, 120, 10)
    old_pairs = list(struct.iter_unpack('<ff', pdt['matrix_blob']))
    rows = recorded['rows']
    assert len(pairs) == len(rows) == len(old_pairs) == 1200
    line_lookup = {
        (item['element'], round(item['wavelength_nm'], 4), interval['left'], interval['right']): index
        for index, (item, interval) in enumerate(zip(payload['lines'], payload['exposure_segments'], strict=True))
    }
    exact = 0
    for row, pair in zip(rows, pairs, strict=True):
        slot = row['record'] - 1
        sample = payload['sample_rows'][slot]
        assert (sample['name'], sample['repeat_index']) == (row['sample'], row['repeat'])
        column = line_lookup[row['element'], row['wave'], *row['interval']]
        exact += pair == old_pairs[column*120 + slot]
    return exact


def compare_log(recorded, pairs):
    old_text = (LEGACY / '旧版全批逐线测量.txt').read_bytes()
    assert sha256(old_text).hexdigest() == recorded['comparison']['old_sha256']
    grouped = GROUP.findall(old_text.decode('utf-8'))
    assert len(grouped) == 120
    old_rows = []
    for record, (sample, repeat, lines) in enumerate(grouped, start=1):
        group = LINE.findall(lines)
        assert len(group) == 10
        for element, wave, ccd, point, left, right, peak, background in group:
            old_rows.append(((sample, int(repeat), record, element, float(wave), int(ccd), int(point), int(left), int(right)),
                             (float(peak), float(background or 0))))
    changed = [0, 0]
    changed_rows = 0
    normalized = 0
    for row, pair, (old_identity, old_display) in zip(recorded['rows'], pairs, old_rows, strict=True):
        identity = (row['sample'], row['repeat'], row['record'], row['element'], row['wave'], row['ccd'], row['point'], *row['interval'])
        assert old_identity == identity
        shown = tuple(float(f'{value:.1f}') for value in pair)
        fields = [left != right for left, right in zip(old_display, shown, strict=True)]
        changed_rows += any(fields)
        for index, differs in enumerate(fields):
            changed[index] += differs
        normalized += tuple(decimal_display(value, 1) for value in pair) != old_display
    return {'affected_rows': changed_rows, 'peak_cells': changed[0], 'background_cells': changed[1],
            'mismatch_with_old_rounding': normalized}


def compare_concentrations():
    proof = read_json(ANALYSIS / 'full-concentrations-dat.json')
    dat = read_legacy(LEGACY / '测试15-5_20261203_0422.dat', 'dat', proof['old_file_sha256'])
    payload = dat['payload']
    assert (payload['sample_count'], payload['line_count']) == (90, 3)
    native = read_json(ANALYSIS / 'native-full-curves.json')
    new_samples = native['merge']['sample_values']
    assert [row['sample'] for row in new_samples] == payload['sample_names']
    assert [curve['element'] for curve in native['curves']] == [item['element'] for item in payload['lines']]
    values = [value for value, in struct.iter_unpack('<f', dat['matrix_blob'])]
    exact = 0
    display = 0
    max_absolute = 0
    max_relative_pct = 0
    for line, metadata in enumerate(payload['lines']):
        for sample, row in enumerate(new_samples):
            old = values[line*90 + sample]
            new = row['values'][metadata['element']]
            absolute = abs(old - new)
            exact += old == new
            display += decimal_display(old, metadata['digits']) == decimal_display(new, metadata['digits'])
            max_absolute = max(max_absolute, absolute)
            if old:
                max_relative_pct = max(max_relative_pct, absolute / abs(old) * 100)
    return {'exact_cells': exact, 'equal_display_cells': display,
            'max_absolute_ug_g': max_absolute, 'max_relative_pct': max_relative_pct}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--from-review-db', action='store_true', help='refresh the compact peak file from the isolated review database')
    options = parser.parse_args()
    recorded = read_json(ANALYSIS / 'full-cmt-new.json')
    if options.from_review_db:
        export_native_raw(recorded['run_sha256'], len(recorded['rows']))
    raw = (HERE / 'new-peak-background.f32').read_bytes()
    pairs = list(struct.iter_unpack('<ff', raw))
    peaks = compare_peaks(recorded, pairs)
    log = compare_log(recorded, pairs)
    concentrations = compare_concentrations()
    assert peaks == 1200 and log == {'affected_rows': 36, 'peak_cells': 17, 'background_cells': 20,
                                    'mismatch_with_old_rounding': 0}
    assert concentrations['exact_cells'] == 204 and concentrations['equal_display_cells'] == 270
    print(json.dumps({'exact_peak_background_pairs': peaks, 'log_difference': log, 'concentration': concentrations,
                      'archived_new_peak_sha256': sha256(raw).hexdigest()}, indent=2))


if __name__ == '__main__':
    main()
