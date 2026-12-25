"""Compare SpecDirect captures with an isolated GeoSpectrum API using the same test DLL."""
from argparse import ArgumentParser
from base64 import b64decode, b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

repository = next(path for path in Path(__file__).resolve().parents if (path / 'app/backend').is_dir())
sys.path.insert(0, str(repository / 'app'))
from backend.config import AppConfig
from backend.main import create_app
from backend.modules.devices import SerialAcqAdapter, serial_acq

DLL_HASH = '28a4daceaa6f3aa41a24afab70fd3d582d712e896137019cad7f88667759ea1f'


class DllWire:
    """Substitute the process-local serial boundary with the known simulator."""

    def __init__(self, helper, **settings):
        if settings['port'] != 'COM1' or settings['baudrate'] != 460800:
            raise ValueError('本夹具只接收已核验的模拟端口配置')
        self.child = subprocess.Popen([str(helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, encoding='ascii', creationflags=subprocess.CREATE_NO_WINDOW)
        assert self.child.stdout.readline().strip() == 'READY', '模拟 DLL 未启动'
        self.transfers, self.commands = [], []
        self.pending = b''

    def ask(self, command):
        self.child.stdin.write(command + '\n')
        self.child.stdin.flush()
        response = self.child.stdout.readline().strip()
        if not response:
            raise OSError('x86 模拟进程已退出')
        return response

    def write(self, data):
        self.commands.append(bytes(data).hex())
        return int(self.ask('WRITE ' + b64encode(data).decode('ascii')))

    def read(self, count):
        if not self.pending:
            response = self.ask('READ')
            if response.startswith(('E-', 'E0')):
                time.sleep(.001)
                return b''
            self.pending = b64decode(response, validate=True)
            assert len(self.pending) == 24579
            self.transfers.append(self.pending)
            time.sleep(.016)
        data, self.pending = self.pending[:count], self.pending[count:]
        return data

    def reset_input_buffer(self):
        self.pending = b''
        assert self.ask('FLUSH 1') == '0'

    def reset_output_buffer(self):
        assert self.ask('FLUSH 0') == '0'

    def close(self):
        if self.child.poll() is None:
            self.child.stdin.write('EXIT\n')
            self.child.stdin.flush()
            self.child.wait(timeout=5)


def request(client, url, body=None):
    response = client.get('/api/v1' + url) if body is None else client.post('/api/v1' + url, json=body)
    if not response.is_success:
        raise RuntimeError(f'{response.status_code} {url}: {response.text}')
    return response.json()


def stored_chunks(record, indices, points):
    hashes = {}
    for phase in ('burn', 'dark'):
        blob = record[f'{phase}_adcs_blob']
        if blob is None:
            continue
        assert sha256(blob).hexdigest() == record[f'{phase}_sha256']
        width = 2 * points
        assert len(blob) % (width * len(indices)) == 0
        for offset in range(0, len(blob), width):
            frame, slot = divmod(offset // width, len(indices))
            hashes[phase, frame, indices[slot]] = sha256(blob[offset:offset+width]).hexdigest()
    return hashes


def compare(client, db, source, directory, wires, args):
    digest = sha256(source.read_bytes()).hexdigest()
    copied = directory / source.name
    shutil.copy2(source, copied)
    imported = request(client, '/legacy-migration/open-file', {'path':str(copied), 'purpose':'spectra'})
    assert imported['source_sha256'] == digest
    with db.read() as conn:
        old = [dict(conn.execute('SELECT * FROM spectrum_bands WHERE id=?',(item,)).fetchone()) for item in imported['record_ids']]
    assert old, f'{source.name} 没有可对照记录'
    layout = json.loads(old[0]['layout_json'])
    ignition = json.loads(old[0]['ignition_json'])
    indices, points = layout['ccd_indices'], layout['points_per_ccd']
    kind = source.suffix.lower()[1:]
    profile = request(client,'/devices/profiles',{'name':('回放 ' + source.name)[:100], 'transport':'serial','port':1,'ccd_indices':indices})
    burn = ignition['burn_count'] if kind!='cdt' else args.cdt_burn
    dark = ignition['dark_count'] if kind!='cdt' else args.cdt_dark
    period = ignition['burn_cyc'] if kind!='cdt' else args.cdt_period
    pre = ignition['pre_burn'] if kind!='cdt' else args.cdt_pre
    common = {'name':('回放 ' + source.name)[:120],'device_profile_id':profile['id'],'ccd_indices':indices,
        'sampling_period_seconds':period,'pre_excitation_seconds':pre}
    if kind=='wdt':
        url, table = '/dispersion/tasks', 'dispersion_task_frames'
        payload = {**common,'frame_count':burn,'dark_frame_count':dark}
    else:
        url, table = '/acquisitions/tasks', 'acquisition_frames'
        payload = {**common,'task_kind':'evaporation' if kind=='edt' else 'sample','burn_frame_count':burn,'dark_frame_count':dark,
            'burn_cycle_seconds':period,'dark_cycle_seconds':ignition.get('dark_cyc') or period,
            'storage_mode':'averaged' if kind=='cdt' else 'full_interval'}
    created = request(client,url,payload)
    task_url = f"{url}/{created['id']}"
    start = len(wires)
    request(client,task_url+'/start',{})
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        task = request(client,task_url)
        if task['status'] in {'completed','failed','stopped'}:
            break
        time.sleep(.02)
    assert task['status']=='completed', task.get('failure_message') or task['status']
    transfers = [packet for wire in wires[start:] for packet in wire.transfers]
    packet_hashes = {sha256(packet).hexdigest() for packet in transfers}
    with db.read() as conn:
        saved = [dict(row) for row in conn.execute(f'''SELECT phase,frame_index,ccd_index,points_sha256,raw_transfer_sha256,raw_byte_length
            FROM {table} WHERE task_id=?''',(task['id'],))]
    assert len(saved)==(burn+dark)*len(indices)
    assert all(row['raw_byte_length']==24579 and row['raw_transfer_sha256'] in packet_hashes for row in saved)
    current = {(row['phase'], row['frame_index'], row['ccd_index']):row['points_sha256'] for row in saved}
    records = []
    for record in old:
        comparison = {'record_index': record['record_index'],'sample_no':record['sample_no'],'sample_name':record['sample_name']}
        expected = stored_chunks(record,indices,points)
        if expected:
            comparison.update(blocks=len(expected),matching_blocks=sum(current.get(key)==value for key,value in expected.items()))
            assert comparison['matching_blocks']==len(expected), comparison
        if kind=='cdt':
            bands = request(client,f"/acquisitions/samples/{task['samples'][0]['id']}/bands?include_points=true")
            stored_means = bytes(record['mean_blob'])
            assert sha256(stored_means).hexdigest()==record['mean_sha256']
            diffs = []
            for slot, index in enumerate(indices):
                previous = struct.unpack_from(f'<{points}f',stored_means,slot*points*4)
                received = next(band['mean_points'] for band in bands if band['ccd_index']==index)
                diffs.extend(abs(a-b) for a,b in zip(previous,received,strict=True))
            comparison.update(mean_points=len(diffs),max_difference=max(diffs))
            assert comparison['max_difference']==0, comparison
        records.append(comparison)
    assert digest == sha256(source.read_bytes()).hexdigest() == sha256(copied.read_bytes()).hexdigest()
    return {'file_sha256':digest, 'burn_frames':burn, 'dark_frames':dark,'ccd_count':len(indices),'points_per_ccd':points,
        'transfer_count':len(transfers),'bytes_per_transfer':24579,'transfer_sequence_sha256':sha256(b''.join(transfers)).hexdigest(),
        'saved_blocks_with_matching_packet':len(saved),'records':records}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+', help='原始 .wdt/.edt/.cdt/.cmt 文件名或绝对路径')
    parser.add_argument('--source-dir', type=Path, default=Path(__file__).resolve().parent.parent.parent/'legacy/采集文件')
    parser.add_argument('--simulator-dir', type=Path, default=repository/'app/.local/diagnostics/specdirect-serial-demo')
    parser.add_argument('--opt', type=Path, help='与旧模拟文件一致的 DIRECT.OPT，默认使用模拟器目录内文件')
    parser.add_argument('--output',type=Path,help='可选 JSON 输出文件')
    parser.add_argument('--cdt-burn',type=int,default=30)
    parser.add_argument('--cdt-dark',type=int,default=10)
    parser.add_argument('--cdt-pre',type=float,default=3)
    parser.add_argument('--cdt-period',type=float,default=1)
    args = parser.parse_args()
    sources = [((args.source_dir / name).resolve()) for name in args.files]
    assert all(path.is_file() and path.suffix.lower() in {'.wdt','.edt','.cdt','.cmt'} for path in sources)
    dll = args.simulator_dir / 'PCOMM.DLL'
    if sha256(dll.read_bytes()).hexdigest() != DLL_HASH:
        raise ValueError('仅可运行已验证的旧模拟 DLL')
    compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework/v4.0.30319/csc.exe'
    wires = []
    with TemporaryDirectory(prefix='geospectrum-capture-replay-') as name:
        directory = Path(name)
        helper = directory / 'DllWire.exe'
        shutil.copy2(dll, directory / 'PCOMM.DLL')
        shutil.copy2(args.opt or args.simulator_dir/'DIRECT.OPT', directory / 'DIRECT.OPT')
        subprocess.run([str(compiler), '/nologo', '/platform:x86', f'/out:{helper}', str(Path(__file__).with_name('DllWire.cs'))],
            check=True,creationflags=subprocess.CREATE_NO_WINDOW)

        def connection(**settings):
            wire = DllWire(helper, **settings)
            wires.append(wire)
            return wire

        application = create_app(AppConfig(data_dir=directory/'db'))
        # Only elapsed waits are shortened. Decode, capture gates and persistence remain real.
        with patch.object(serial_acq.serial, 'Serial', connection), patch.object(SerialAcqAdapter,'_wait_until',lambda self,deadline:not self._cancel.is_set()):
            try:
                with TestClient(application) as client:
                    login = {'username':'replay-local','password':secrets.token_urlsafe(24)}
                    request(client,'/auth/bootstrap',login)
                    client.headers['Authorization'] = 'Bearer ' + request(client,'/auth/login',login)['access_token']
                    result = {source.name:compare(client,application.state.runtime.database,source,directory,wires,args) for source in sources}
            finally:
                for wire in wires:
                    wire.close()
    output = json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:
        args.output.write_text(output + '\n',encoding='utf-8')
    print(output)


if __name__ == '__main__':
    main()
