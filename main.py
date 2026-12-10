import argparse
import json
from pathlib import Path
import sys

from memu_cleaner import __version__


def main():
    parser = argparse.ArgumentParser(description='MEmu offline disk optimizer')
    parser.add_argument('--version', action='version', version=__version__)
    parser.add_argument('--command', choices=['scan', 'analyze', 'optimize', 'restore', 'discard'])
    parser.add_argument('--root', default=r'D:\MEmu\MemuHyperv VMs')
    parser.add_argument('--manager')
    parser.add_argument('--uuid', action='append', default=[])
    parser.add_argument('--clean-known-caches', action='store_true')
    parser.add_argument('--release-backup', action='store_true')
    parser.add_argument('--work-dir')
    parser.add_argument('--report-dir')
    parser.add_argument('--json-output', help='Required by integrations using the windowed EXE')
    parser.add_argument('--smoke-output', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.command:
        from memu_cleaner.gui import launch
        return launch(args.root, args.manager, args.smoke_output)
    result = {'version': __version__, 'command': args.command, 'results': []}
    exit_code = 0
    try:
        from memu_cleaner.inventory import Manager, scan
        from memu_cleaner.service import Cleaner
        manager = Manager(args.root, args.manager)
        records = scan(args.root, manager)
        if args.command == 'scan':
            result['results'] = [r.to_dict() for r in records]
        else:
            if not args.uuid:
                raise ValueError('必须提供 --uuid，命令行不会隐式处理所有模拟器。')
            ids = {u.lower().strip('{}') for u in args.uuid}
            targets = [r for r in records if r.uuid in ids]
            if len(targets) != len(ids):
                raise ValueError('部分 UUID 不在所选目录中。')
            cleaner = Cleaner(manager, work_root=args.work_dir, report_root=args.report_dir)
            for record in targets:
                try:
                    if args.command in ('restore', 'discard'):
                        item = cleaner.backup_action(record, args.command)
                    else:
                        item = cleaner.process(record, analyze=args.command == 'analyze',
                                               clean=args.clean_known_caches,
                                               keep_backup=not args.release_backup)
                    result['results'].append(item)
                except Exception as error:
                    exit_code = 1
                    result['results'].append({'uuid': record.uuid, 'status': 'failed', 'error': str(error)})
    except Exception as error:
        exit_code = 1
        result['error'] = str(error)
    result['exit_code'] = exit_code
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json_output:
        from memu_cleaner.safety import atomic_json
        output = Path(args.json_output).absolute()
        output.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(output, result)
    if sys.stdout:
        sys.stdout.reconfigure(encoding='utf-8')
        print(text)
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
