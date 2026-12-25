"""Reuse the seven-page PCOMM replay and compare the actual saved plots."""
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import shutil
import struct
import sys
import time


EVIDENCE = Path(__file__).resolve().parent
REPLAY = EVIDENCE.parent.parent / '2026-12-03-seven-same-file/capture/replay/replay.py'
spec = spec_from_file_location('seven_page_replay', REPLAY)
replay = module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(replay)

base_compare = replay.compare
base_request = replay.request


def check_sample_policy(client, db, directory, profile_id, reference_id):
    bin_path = replay.repository / 'Spec Source/Bin'
    for name in ('DIRECT.MTD', 'DIRECT.CFG', 'DIRECT.OPT'):
        shutil.copy2(bin_path / name, directory / name)
    base_request(client, '/legacy-migration/open-file', {'purpose': 'methods', 'path': str(directory / 'DIRECT.MTD')})
    method = next(item for item in base_request(client, '/methods') if item['name'] == '测试15-5')
    base_request(client, f"/methods/{method['id']}/open", {})
    client.put('/api/v1/devices/current', json={'profile_id': profile_id}).raise_for_status()
    sam = REPLAY.parents[2] / 'legacy/采集文件/PAIR-S0.sam'
    queue = base_request(client, '/sample-queues/import', {
        'filename': sam.name, 'content_base64': replay.b64encode(sam.read_bytes()).decode('ascii'),
    })
    client.put('/api/v1/sample-queues/current', json={'queue_id': queue['id']}).raise_for_status()

    def wait(task, *terminal):
        url = f"/acquisitions/tasks/{task['id']}"
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            fresh = base_request(client, url)
            if fresh['status'] in terminal or fresh['status'] == 'failed':
                return fresh
            time.sleep(.04)
        raise AssertionError(f"{url} did not reach {terminal}")

    blocked = base_request(client, '/acquisitions/sample-sessions', {'name': '默认停机对照', 'anomaly_policy': 'stop', 'retry_limit': 1})
    base_request(client, f"/acquisitions/tasks/{blocked['id']}/start", {})
    blocked = wait(blocked, 'stopped')
    assert blocked['status'] == 'stopped' and blocked['completed_repeats'] == 0
    assert blocked['monitoring']['state']['status'] == 'safety_stopped'
    manual = base_request(client, '/acquisitions/sample-sessions', {'name': '人工接管对照', 'anomaly_policy': 'manual', 'retry_limit': 0})
    url = f"/acquisitions/tasks/{manual['id']}"
    for repeat in range(3):
        base_request(client, url + '/start', {})
        pending = wait(manual, 'paused')
        assert pending['status'] == 'paused'
        assert pending['completed_repeats'] == repeat
        assert pending['monitoring']['state']['can_accept']
        reject = client.post('/api/v1' + url + '/intervene', json={'action': 'accept', 'reason': ' '})
        assert reject.status_code == 422
        base_request(client, url + '/intervene', {'action': 'accept', 'reason': '同帧模拟验收，已核对完整燃烧和空白帧'})
    accepted = wait(manual, 'completed')
    assert accepted['status'] == 'completed' and accepted['completed_repeats'] == 3
    with db.read() as connection:
        reference = connection.execute('SELECT * FROM spectrum_bands WHERE id=?', (reference_id,)).fetchone()
        expected_chunks = replay.stored_chunks(reference, accepted['ccd_indices'], accepted['layout']['points_per_ccd'])
    captured = base_request(client, url + '/frames')
    assert len(captured) == len(expected_chunks) * 3
    assert all(row['points_sha256'] == expected_chunks[row['phase'], row['frame_index'], row['ccd_index']] for row in captured)
    expected = []
    for slot in range(5):
        record = base_request(client, f'/spectra/raw:{reference_id}?ccd={slot}&intensity_mode=legacy_2_0_2')
        expected.append([point['value'] for point in record['ccd']['points']])
    matched = 0
    for sample in accepted['samples']:
        bands = base_request(client, f"/acquisitions/samples/{sample['id']}/bands?include_points=true")
        for band, old in zip(bands, expected, strict=True):
            assert band['mean_points'] == old
            matched += len(old)
    return {'method': method['name'], 'method_library_sha256': sha256((directory / 'DIRECT.MTD').read_bytes()).hexdigest(),
            'sample_queue_sha256': sha256(sam.read_bytes()).hexdigest(),
            'default': {'status': blocked['status'], 'summary': blocked['failure_message'],
                        'completed_repeats': blocked['completed_repeats'], 'retry_limit': 1},
            'manual': {'status': accepted['status'], 'completed_repeats': accepted['completed_repeats'],
                       'matched_points': matched, 'matched_blocks': len(captured), 'blank_reason_status': 422}}


def compare(client, db, source, directory, wires, args):
    kind = source.suffix.lower()
    capture = {}

    def observe_request(http, url, body=None):
        if url.endswith('/start') and kind in {'.wdt', '.edt'}:
            url += '?band_name=PAIR-W01' if kind == '.wdt' else '?band_name='
        result = base_request(http, url, body)
        if url == '/legacy-migration/open-file':
            capture['old'] = result['record_ids'][0]
        if body is None and url.startswith(('/dispersion/tasks/', '/acquisitions/tasks/')) and result['status'] == 'completed':
            capture['new'] = result
        return result

    replay.request = observe_request
    try:
        result = base_compare(client, db, source, directory, wires, args)
    finally:
        replay.request = base_request
    if kind == '.cmt' and source.name == '测试15-5_20261203_0425.cmt':
        result['method_policy'] = check_sample_policy(client, db, directory, capture['new']['device_profile_id'], capture['old'])
    if kind not in {'.wdt', '.edt'}:
        return result

    new = capture['new']
    ccds = new['ccd_indices']
    interval = f"exposure_start=1&exposure_end={result['burn_frames']}"
    comparisons = []
    for slot, ccd in enumerate(ccds):
        old = base_request(client, f"/spectra/raw:{capture['old']}?ccd={slot}&intensity_mode=legacy_2_0_2&{interval}")
        expected = [point['value'] for point in old['ccd']['points']]
        if kind == '.wdt':
            view = base_request(client, f"/dispersion/tasks/{new['id']}/observation-spectrum?ccd={ccd}&{interval}")
            points = view['points']
            assert view['label'] == 'PAIR-W01'
            assert len(view['frame_sha256']) == result['burn_frames'] + result['dark_frames']
            reread = base_request(client, f"/spectra/dispersion:{new['id']}?ccd={slot}&{interval}")
            assert reread['band_name'] == 'PAIR-W01'
            assert points == [point['value'] for point in reread['ccd']['points']]
        else:
            reread = base_request(client, f"/spectra/sample:{new['samples'][0]['id']}?ccd={slot}")
            assert reread['band_name'] == ''
            points = [point['value'] for point in reread['ccd']['points']]
        assert points == expected
        peak = max(points)
        comparisons.append({'ccd': ccd + 1, 'points': len(points), 'first': points[0],
                            'peak': peak, 'peak_pixel': points.index(peak) + 1, 'max_abs_difference': 0,
                            'float32_sha256': sha256(struct.pack(f'<{len(points)}f', *points)).hexdigest()})
    return result | {'task_name': new['name'], 'stored_band_name': reread['band_name'], 'saved_plot': comparisons}


if __name__ == '__main__':
    replay.compare = compare
    replay.main()
