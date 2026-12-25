"""在仓库根目录运行。默认预检，传入 --apply 才会改写所选页面的源文件。"""
from pathlib import Path
import argparse
import hashlib
import json
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PAGES = json.loads((HERE / 'index.json').read_text(encoding='utf-8'))


def fingerprint(path):
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def current(root, group):
    states = group['states']
    files = {file: fingerprint(root / file) for file in states['0']}
    for mask, values in states.items():
        if values == files:
            return int(mask)
    unmatched = [file for file, sha in files.items() if all(row[file] != sha for row in states.values())]
    raise ValueError('相关源文件已变更，不能直接套用本批补丁。请先合并后续修改。\n' + '\n'.join(unmatched))


def show_status(root):
    for group in PAGES.values():
        try:
            mask = current(root, group)
        except ValueError:
            mask = None
        for bit, (key, title) in enumerate(group['keys'].items()):
            state = '精修版' if mask is not None and mask & (1 << bit) else '已回退'
            if mask is None:
                state = '同组文件有额外修改'
            print(f'{key:20} {state}  {title}')


def choose(root, name, redo):
    if name == 'all':
        values = [(current(root, g), (1 << len(g['keys'])) - 1) for g in PAGES.values()]
        if all(mask == (full if redo else 0) for mask, full in values):
            return None
        if any(mask != (0 if redo else full) for mask, full in values):
            raise ValueError('部分页面已回退。可用 --status 查看各页状态，再按页面操作。')
        return HERE / 'everything.patch'
    group = next(g for g in PAGES.values() if name in g['keys'])
    if name == 'plot-base' and not redo:
        if any(current(root, PAGES[label]) for label in ['capture', 'viewers', 'dispersion-curve']):
            raise ValueError('仍有页面使用共用谱图空态，请保留该组件或使用 all 退回整批。')
    if redo and name in {'sample', 'evaporation', 'dispersion', 'viewer', 'evaporation-curve', 'dispersion-curve'}:
        if not current(root, PAGES['plot-base']):
            raise ValueError('请先用 plot-base --redo --apply 恢复共用谱图组件。')
    mask = current(root, group)
    flag = 1 << list(group['keys']).index(name)
    if bool(mask & flag) == redo:
        return None
    high = mask | flag
    low = mask & ~flag
    return HERE / group['changes'][f'{high}-{low}']


def main():
    keys = {k: v for g in PAGES.values() for k, v in g['keys'].items()}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('page', choices=[*keys, 'all'], nargs='?')
    parser.add_argument('--apply', action='store_true', help='执行改动，默认仅核对')
    parser.add_argument('--redo', action='store_true', help='恢复这一页的精修')
    parser.add_argument('--status', action='store_true', help='仅列出各页的源码状态')
    args = parser.parse_args()
    if args.status and (args.page or args.apply or args.redo):
        parser.error('--status 请单独使用。')
    if not args.page and not args.status:
        for k, title in keys.items():
            print(f'{k:20} {title}')
        print('all                  整批源文件')
        return
    root = Path.cwd()
    if not (root / 'app/frontend/src').is_dir() or not (root / 'PLAN.md').is_file():
        sys.exit('请从地质局项目根目录运行。')
    if args.status:
        show_status(root)
        return
    patch = choose(root, args.page, args.redo)
    if patch is None:
        print('当前已经是目标版本，未改文件。')
        return
    command = ['git', 'apply', '--whitespace=nowarn'] + (['-R'] if args.redo else [])
    subprocess.run([*command, '--check', str(patch)], check=True, cwd=root)
    if not args.apply:
        print(f'预检通过，未写入。确认执行时在命令末尾加 --apply。补丁文件 {patch.name}')
        return
    subprocess.run([*command, str(patch)], check=True, cwd=root)
    print('完成。仅变更工作区源码，未修改 Git 暂存区。重新构建后桌面程序才会更新。')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
