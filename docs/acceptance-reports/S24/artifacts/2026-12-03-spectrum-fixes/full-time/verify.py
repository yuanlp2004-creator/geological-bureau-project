"""Read back the two original BIFF8 files and the three browser downloads."""

import hashlib
from io import StringIO
import json
from pathlib import Path
import re
import sys

from openpyxl import load_workbook
import xlrd


OLD = Path(__file__).resolve().parents[2] / '2026-12-03-seven-same-file/legacy/original-mtd-xls'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_peak_positions(new, log, expected):
    text = log.read_text(encoding='utf-8-sig')
    coordinates = re.findall(r'(?m)^(\S+) +([0-9.]+) +坐标:\(\s*(\d+),\s*(\d+)\)', text)
    rows = list(new['谱线峰位'].values)[1:]
    assert len(rows) == len(coordinates) == expected
    for i in range(0, expected, 7):
        # The thread measured class groups, while the sheets list wavelength order.
        old_points = {(element, float(wave)): (int(ccd), int(point)) for element, wave, ccd, point in coordinates[i:i+7]}
        new_points = {(element, wave): (ccd, point) for _, _, element, wave, _, ccd, point, _, _ in rows[i:i+7]}
        assert new_points == old_points, (1 + i // 7, old_points, new_points)
    return sum(row[-1] == '沿用校正点' for row in rows)


def check_cell(legacy, current, coordinate):
    if legacy.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        assert current.value is None, (coordinate, current.value)
        return 'blank', 0.0
    if legacy.ctype == xlrd.XL_CELL_TEXT:
        assert current.data_type == 's' and current.value == legacy.value, (coordinate, legacy.value, current.value)
        return 'text', 0.0
    assert legacy.ctype == xlrd.XL_CELL_NUMBER and current.data_type == 'n', (coordinate, legacy, current.value)
    difference = abs(legacy.value - current.value)
    assert difference < 0.001, (coordinate, legacy.value, current.value)
    return 'numeric', difference


def compare(legacy_file, new_file, measure_log, expected_records):
    legacy = xlrd.open_workbook(legacy_file, formatting_info=True, logfile=StringIO()).sheet_by_name('Sheet1')
    new = load_workbook(new_file, read_only=True)
    try:
        assert new.sheetnames == ['Sheet1', '批次信息', '谱线峰位']
        matrix = list(new['Sheet1'].iter_rows(max_col=legacy.ncols))
        assert len(matrix) == legacy.nrows == expected_records * 16 + 2
        assert max(map(len, new['Sheet1'].iter_rows(max_row=3))) == legacy.ncols == 13
        cell_counts = dict(blank=0, text=0, numeric=0)
        differences = []
        for row_index, row in enumerate(matrix):
            for column_index, current in enumerate(row):
                original = legacy.cell(row_index, column_index)
                kind, difference = check_cell(original, current, (row_index + 1, column_index + 1))
                cell_counts[kind] += 1
                differences.append(difference)
                if kind == 'numeric' and column_index > 0:
                    assert current.number_format == '0.0'
        kept = check_peak_positions(new, measure_log, expected_records * 7)
        return {
            'original_sha256': digest(legacy_file),
            'download_sha256': digest(new_file),
            'rows': legacy.nrows,
            'columns': legacy.ncols,
            'matching_cells': sum(cell_counts.values()),
            'matching_cell_types': cell_counts,
            'max_raw_numeric_difference': max(differences),
            'matching_ccd_peak_positions': expected_records * 7,
            'retained_calibrated_peak_positions': kept,
            'data_cells': {
                'analysis_and_internal_and_positioning_frames': expected_records * 15 * 6,
                'reference_frames': expected_records * 15,
                'backgrounds': expected_records * 5,
                'means': expected_records * 7,
            },
        }
    finally:
        new.close()


def compare_subset(full_file, subset_file):
    full = load_workbook(full_file, read_only=True)
    subset = load_workbook(subset_file, read_only=True)
    try:
        assert list(full['谱线峰位'].values) == list(subset['谱线峰位'].values)
        full_rows = list(full['Sheet1'].iter_rows(max_col=13, values_only=True))
        selected_rows = list(subset['Sheet1'].iter_rows(max_col=13, values_only=True))
        assert len(selected_rows) == 11 and selected_rows[0] == full_rows[0]
        assert all(cell in (None, ' ' * 10, '[ 2- 3]') for cell in selected_rows[1])
        metadata = dict(subset['批次信息'].values)
        assert [metadata['起始帧'], metadata['结束帧'], metadata['校线及背景计算帧范围']] == [2, 3, '[1-15]']
        intensity_columns = [1, 2, 4, 6, 8, 9, 11]
        for record in range(3):
            source = full_rows[2 + record * 16:2 + (record + 1) * 16]
            frames = selected_rows[2 + record * 3:2 + (record + 1) * 3]
            for index in intensity_columns:
                assert frames[0][index] == source[1][index]
                assert frames[1][index] == source[2][index]
                assert abs(frames[2][index] - (frames[0][index] + frames[1][index]) / 2) <= 0.1
            for index in (set(range(13)) - set(intensity_columns)):
                assert frames[0][index] == source[0][index]
                assert frames[1][index] is None and frames[2][index] is None
        return {'download_sha256': digest(subset_file), 'same_fixed_positions': 21,
                'same_frame_values': 42, 'same_backgrounds': 15, 'means_recalculated': 21}
    finally:
        full.close()
        subset.close()


if __name__ == '__main__':
    downloads = Path(sys.argv[1])
    historical = compare(OLD / '测试15-5_20170509_[2-16]_SP.xls', downloads / 'historical.xlsx',
                         OLD / '全批-实测峰位.txt', 120)
    short = compare(OLD / '测试15-5_20261203_0425_SP.xls', downloads / 'short.xlsx',
                    OLD / '短样-实测峰位及校线.txt', 3)
    subset = compare_subset(downloads / 'short.xlsx', downloads / 'short-2-3.xlsx')
    print(json.dumps({'historical': historical, 'short': short, 'short_frames_2_to_3': subset}, ensure_ascii=False))
