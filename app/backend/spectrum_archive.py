"""Bounded containers for native spectra. Never extract a user-supplied path."""
from contextlib import contextmanager
from hashlib import sha256
import json
import struct
from zipfile import BadZipFile, ZipFile, ZIP_STORED

from .errors import DomainError

_MANIFEST = 'manifest.json'
_MAX_JSON = 8 * 1024**2
_MAX_FILE = 512 * 1024**2
_MAX_ENTRIES = 4096
# A batch can contain hundreds of six-CCD exposures. Stay inside classic ZIP
# limits and read one sample at a time, even for very large collections.
_BATCH_LIMITS = (32 * 1024**2, 2 * 1024**3 - 1, 60000, 8 * 1024**2)
_V1_LIMITS = (_MAX_JSON, _MAX_FILE, _MAX_ENTRIES, 1024**2)


def encode(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


def write_archive(path, manifest, files, *, error, label, kind):
    data = encode(manifest)
    if len(data) > _MAX_JSON or len(files) >= _MAX_ENTRIES or len(data) + sum(map(len, files.values())) + 1024**2 > _MAX_FILE:
        raise error(kind + '_work_file_size', label + '超出工作文件容量限制')
    with ZipFile(path, 'w', compression=ZIP_STORED, allowZip64=False) as archive:
        archive.comment = sha256(data).hexdigest().encode()
        archive.writestr(_MANIFEST, data)
        for name, blob in files.items():
            archive.writestr(name, blob)


def write_sample_archive(path, group, snapshots, *, error):
    """Write a sequential set of v1 records with a single directory and manifest."""
    max_json, max_size, max_entries, max_directory = _BATCH_LIMITS
    manifest = {'format': 'GeoSpectrum.gsamp', 'version': 2, 'file_group': group, 'records': []}
    size_error = error('sample_work_file_size', '样品批次超出工作文件容量限制')
    with ZipFile(path, 'w', compression=ZIP_STORED, allowZip64=False) as archive:
        for record, files in snapshots:
            prefix = str(record['capture']['id']) + '/'
            if (len(archive.filelist) + len(files) >= max_entries or
                    archive.start_dir + sum(map(len, files.values())) + max_directory >= max_size):
                raise size_error
            for name, blob in files.items():
                archive.writestr(prefix + name, blob)
            manifest['records'].append(record)
        data = encode(manifest)
        if len(data) > max_json or archive.start_dir + len(data) + max_directory >= max_size:
            raise size_error
        archive.writestr(_MANIFEST, data)
        archive.comment = sha256(data).hexdigest().encode()
        return archive.comment.decode()


def _check_directory(stream, limits):
    # Both versions use a 64-byte SHA-256 comment, no ZIP64 or split volumes.
    # Bound the directory before ZipFile builds its in-memory entry list.
    size = stream.seek(0, 2)
    if not 86 <= size <= limits[1]:
        raise ValueError
    stream.seek(-86, 2)
    signature, disk, start, count, total, length, offset, comment = struct.unpack('<4s4H2IH', stream.read(22))
    if (signature != b'PK\x05\x06' or disk or start or count != total or not 1 <= count <= limits[2]
            or length > limits[3] or offset + length != size - 86 or comment != 64):
        raise ValueError
    return total


@contextmanager
def read_archive(path, *, format_name, kind, label, error, versions=(1,)):
    try:
        limits = _BATCH_LIMITS if 2 in versions else _V1_LIMITS
        with path.open('rb') as stream:
            count = _check_directory(stream, limits)
            with ZipFile(stream) as archive:
                entries = archive.infolist()
                if len(entries) != count or any(
                       info.compress_type != ZIP_STORED or info.compress_size != info.file_size or info.flag_bits
                       for info in entries) or archive.getinfo(_MANIFEST).file_size > limits[0]:
                    raise ValueError
                data = archive.read(_MANIFEST)
                if archive.comment != sha256(data).hexdigest().encode():
                    raise ValueError
                manifest = json.loads(data)
                if (encode(manifest) != data or manifest['format'] != format_name
                        or type(manifest['version']) is not int or manifest['version'] not in versions):
                    raise ValueError
                if manifest['version'] == 1 and limits != _V1_LIMITS:
                    if len(data) > _MAX_JSON:
                        raise ValueError
                    _check_directory(stream, _V1_LIMITS)
                yield manifest, archive
    except DomainError:
        raise
    except OSError as exc:
        raise error(kind + '_work_file_read', f'无法读取{label}文件，请检查路径和读取权限') from exc
    except (BadZipFile, KeyError, TypeError, ValueError, RecursionError, NotImplementedError, struct.error, EOFError) as exc:
        raise error(kind + '_work_file_invalid', f'{label}文件损坏、内容不完整或格式不受支持') from exc


def verify_files(archive, files):
    if archive.namelist() != [_MANIFEST, *files]:
        raise ValueError
    for name, blob in files.items():
        if archive.getinfo(name).file_size != len(blob) or archive.read(name) != blob:
            raise ValueError


def verify_capture(database, path, *, suffix, snapshot, kind, label, error):
    """Only the task key is used before comparing the full capture with its original."""
    with read_archive(path, format_name='GeoSpectrum' + suffix, kind=kind, label=label, error=error) as (manifest, archive):
        task_id = manifest['capture']['task_id']
        if path.suffix.lower() != suffix or type(task_id) is not int or not 0 < task_id < 2**63:
            raise ValueError
        expected, files = snapshot(database, task_id)
        if encode(manifest) != encode(expected):
            raise error(kind + '_work_file_mismatch', f'当前库的采集记录与{label}文件不一致，请核对数据目录', status_code=409)
        verify_files(archive, files)
        return expected['capture']
