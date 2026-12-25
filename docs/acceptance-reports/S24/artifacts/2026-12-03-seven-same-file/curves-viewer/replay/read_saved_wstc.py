"""Read the old WSTC test row and reproduce the Delphi fit with Single inputs."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import struct

from read_legacy import output, repo, scalar, source_dir
from backend.modules.legacy_migration.reader import LegacyAccessReader
from backend.modules.legacy_migration.records import _blob
from backend.modules.legacy_migration.sources import _source_snapshot


def single(value):
    return struct.unpack('<f', struct.pack('<f', value))[0]


def delphi_fit(waves, gap_points, *, use_single=True):
    convert = single if use_single else float
    waves = [convert(value) for value in waves]
    steps = [100, 600, convert(2200 + gap_points), convert(2400 + gap_points)]
    terms = [0.0] * 7
    for wavelength, step in zip(waves, steps, strict=True):
        power = wavelength
        terms[6] += step
        for degree in range(4):
            if degree < 2:
                terms[degree + 4] += step * power
            terms[degree] += power
            power *= wavelength
    terms[6] /= len(waves)
    terms[5] -= terms[1] * terms[6]
    terms[4] -= terms[0] * terms[6]
    mean_square = terms[1] / len(waves)
    mean_wave = terms[0] / len(waves)
    terms[3] -= terms[1] * mean_square
    terms[2] -= terms[0] * mean_square
    terms[0] = terms[1] - terms[0] * mean_wave
    determinant = terms[0] * terms[3] - terms[2] ** 2
    a = convert((terms[0] * terms[5] - terms[2] * terms[4]) / determinant)
    b = convert((terms[3] * terms[4] - terms[2] * terms[5]) / determinant)
    c = convert(terms[6] - b * mean_wave - a * mean_square)
    return {'wavelength_inputs': waves, 'measured_steps': steps, 'A': a, 'B': b, 'C': c}


def read_blob(row, field, element):
    packed, _ = _blob(scalar(row, field), field=field)
    return list(value[0] for value in struct.iter_unpack(element, packed))


def reference_point(tables):
    method = next(row for row in tables['MTD_PRIM'] if scalar(row, 'MtdName') == '测试15-5')
    layout = next(row for row in tables['MTD_WSTC'] if scalar(row, 'MtdId') == scalar(method, 'MtdId'))
    ref, actual = (float(scalar(method, field)) for field in ('RefWave', 'RealRefWave'))
    a, b, c, *_ = read_blob(layout, 'WsCof', '<f')
    ref_step, actual_step = (round(wave * (a * wave + b) + c) for wave in (ref, actual))
    step_shift = ref_step - actual_step
    corrected_wavelength = (math.sqrt(b * b - 4 * a * (c - 100 - step_shift)) - b) / (2 * a)
    return {'method': scalar(method, 'MtdName'), 'theoretical_ref_nm': ref, 'saved_actual_ref_nm': actual,
            'step_shift': step_shift, 'calibration_A_B_C': [a, b, c], 'point_101_nm': corrected_wavelength}


def sha256_file(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mtd_snapshot', type=Path, help='Snapshot of the isolated old DIRECT.MTD after the GUI save')
    parser.add_argument('--name', default='ZGapStale260603')
    parser.add_argument('--spectra-dir', type=Path, help='DATA folder used by the isolated old GUI')
    arguments = parser.parse_args()
    snapshot = arguments.mtd_snapshot.resolve()
    reader = LegacyAccessReader()
    payload, diagnostic = reader._read_access(snapshot, _source_snapshot(snapshot))
    found = [row for row in payload['tables']['WSTC'] if scalar(row, 'WsName') == arguments.name]
    assert len(found) == 1, f'Expected one matching WSTC row, found {len(found)}'
    row = found[0]
    point_width = float(scalar(row, 'PointWidth'))
    gap_points = read_blob(row, 'CcdGapPoints', '<f')
    coefficients = dict(zip(('A', 'B', 'C', 'wave_per_step', 'min_wave', 'max_wave'), read_blob(row, 'WsCof', '<f'), strict=True))
    wavelengths = [250, 255, 278, 280]
    original_fit = delphi_fit(wavelengths, 700.6428833007812)
    changed_gap_fit = delphi_fit(wavelengths, gap_points[0])
    changed_wave_fit = delphi_fit([250.01, *wavelengths[1:]], gap_points[0])
    changed_wave_double = delphi_fit([250.01, *wavelengths[1:]], gap_points[0], use_single=False)
    assert gap_points[0] * point_width == 9814
    for name in ('A', 'B', 'C'):
        assert coefficients[name] == original_fit[name], (name, coefficients[name], original_fit[name])
    assert coefficients['A'] != changed_gap_fit['A']
    method_origin = repo / 'Spec Source' / 'Bin' / 'DIRECT.MTD'
    origin_payload, _ = reader._read_access(method_origin, _source_snapshot(method_origin))
    references = {'bin_method_origin': reference_point(origin_payload['tables']), 'isolated_gui_method': reference_point(payload['tables'])}
    assert references['bin_method_origin']['calibration_A_B_C'] == references['isolated_gui_method']['calibration_A_B_C']
    assert f"{references['bin_method_origin']['point_101_nm']:.4f}" == '250.0734'
    evidence = {
        'source': {'filename': snapshot.name, 'bytes': snapshot.stat().st_size,
                   'sha256': sha256_file(snapshot),
                   'reader': diagnostic['reader'], 'process_bits': diagnostic['process_bits'], 'table': 'WSTC'},
        'raw_saved_jet_row': row,
        'saved_values': {'point_width_um': point_width, 'gap_points': gap_points,
                         'gap_first_um': point_width * gap_points[0], 'coefficients': coefficients},
        'independent_delphi_fit': {'initial': original_fit, 'new_gap': changed_gap_fit, 'new_wavelength': changed_wave_fit},
        'same_fit_without_single_rounding': changed_wave_double,
        'edt_reference_at_ccd1_point101': references,
    }
    if arguments.spectra_dir:
        evidence['same_file_sha256'] = {}
        for filename in ('20141029_测试.wdt', '20141029_测试.edt'):
            original = sha256_file(source_dir / filename)
            working = sha256_file(arguments.spectra_dir / filename)
            assert original == working, filename
            evidence['same_file_sha256'][filename] = {'bin_original': original, 'isolated_gui_input': working}
    output.mkdir(parents=True, exist_ok=True)
    result = output / 'old-wdt-saved-stale.json'
    result.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(result)


if __name__ == '__main__':
    main()
