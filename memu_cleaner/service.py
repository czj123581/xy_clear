"""Transactional offline optimizer. Callable from the existing PySide6 console."""
from __future__ import annotations

import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import uuid

from . import disk
from .inventory import Manager, read_instance
from .safety import (CleanerError, atomic_json, check_cancel, digest, disk_guard, instance_lock,
                     no_reparse, require, run)


BACKUP_SUFFIX = '.memu-cleaner-backup'
STAGE_SUFFIX = '.memu-cleaner-stage'
PEAK_SPACE_OVERHEAD = 768 * 1024 * 1024


def resource_root():
    return Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent.parent))


def state_root():
    return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'MEmuCleaner'


def posix(path):
    path = Path(path).resolve()
    require(len(path.drive) == 2 and path.drive[1] == ':', '暂不支持网络路径。')
    return '/cygdrive/' + path.drive[0].lower() + path.as_posix()[2:]


def preflight(instance, manager, work_root=None):
    """Read-only checks performed before a batch item is started.

    The return value is JSON friendly so the GUI or an existing controller can
    show a reason and skip one bad instance without aborting the whole queue.
    """
    try:
        fresh = read_instance(Path(instance.config), Path(instance.root))
        require((fresh.uuid, fresh.disk) == (instance.uuid, instance.disk), '实例配置已发生变化，请重新扫描。')
        target = Path(fresh.disk)
        require(target.is_file(), '数据盘缺失；若存在清理备份，可使用恢复功能。')
        manager.assert_off(fresh)
        disk.read_header(target)
        size = target.stat().st_size
        work = Path(work_root) if work_root else state_root() / 'work'
        free = shutil.disk_usage(work).free if work.exists() else shutil.disk_usage(work.parent).free
        required = size * 3 + PEAK_SPACE_OVERHEAD
        return {'ok': free >= required, 'uuid': fresh.uuid, 'instance': fresh.name,
                'disk': str(target), 'disk_bytes': size, 'free_bytes': free,
                'required_bytes': required,
                'message': '' if free >= required else
                f'临时目录空间不足，需要至少 {required / 2**30:.2f} GiB。'}
    except Exception as error:
        return {'ok': False, 'uuid': getattr(instance, 'uuid', ''),
                'instance': getattr(instance, 'name', ''), 'message': str(error)}


def export_batch_report(path, results, *, operation='', started_at='', finished_at=''):
    """Write a portable JSON + CSV friendly batch report."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = {'operation': operation, 'started_at': started_at,
               'finished_at': finished_at, 'results': list(results)}
    atomic_json(destination, payload)
    return destination


class Cleaner:
    def __init__(self, manager, *, tools=None, work_root=None, report_root=None,
                 emit=None, cancel=None):
        self.manager = manager
        self.tools = Path(tools) if tools else resource_root() / 'native'
        self.work_root = Path(work_root) if work_root else state_root() / 'work'
        self.report_root = Path(report_root) if report_root else state_root() / 'reports'
        self.emit = emit or (lambda message, progress=0: None)
        self.cancel = cancel or threading.Event()

    def _summary(self, report, result):
        from .safety import human
        labels = {'analyzed': '分析完成（原盘未修改）', 'complete': '优化完成',
                  'no-benefit': '无需替换，原盘保留', 'failed': '未完成'}
        status = labels.get(result.get('status'), result.get('status', ''))
        text = (f'# MEmu 空间处理报告\n\n'
                f'- 实例：{result.get("instance", "")}\n'
                f'- 结果：{status}\n'
                f'- 原数据盘：{human(result.get("original_bytes"))}\n'
                f'- 紧凑数据盘：{human(result.get("optimized_bytes"))}\n'
                f'- 数据盘可减少：{human(result.get("potential_saving_bytes"))}\n'
                f'- 已知缓存文件：{result.get("cache_files", 0)} 个，{human(result.get("cache_bytes", 0))}\n'
                f'- 原盘备份保留：{"是" if result.get("backup_retained") else "否"}\n'
                f'- 本次实际释放：{human(result.get("actual_reclaimed_bytes", 0))}\n\n'
                '保留备份时，须在启动验证后释放备份，才能腾出磁盘空间。\n\n'
                '详细内容：result.json 是任务结果，cleanup-plan.json 是清理路径，'
                'files-before.json 是文件内容、权限与扩展属性校验清单，*.log 是磁盘检查输出。\n')
        if result.get('error'):
            text += '\n错误：' + result['error'] + '\n'
        (report / '报告.md').write_text(text, encoding='utf-8')

    def _fsck(self, raw, log_dir, label, recover=False):
        exe = self.tools / 'e2fsck.exe'
        require(exe.is_file(), '程序缺少 e2fsck.exe，请完整解压程序。')
        if recover:
            code, out, err = run([exe, '-p', '-E', 'journal_only', posix(raw)],
                                 timeout=1800, cancel=self.cancel)
            (log_dir / f'{label}-journal.log').write_bytes(out + err)
            require(code in (0, 1), f'{label} 日志恢复失败；原盘未改写。')
        code, out, err = run([exe, '-f', '-n', posix(raw)], timeout=1800, cancel=self.cancel)
        (log_dir / f'{label}-fsck.log').write_bytes(out + err)
        require(code == 0, f'{label} 文件系统检查未通过；已停止处理。')

    def _clean(self, parts, manifest, job, report):
        for part in parts:
            planned = [x for x in manifest[part['name']] if x['delete']]
            if not planned:
                continue
            commands = job / f'delete-{part["name"]}.txt'
            commands.write_text(''.join('rm ' + x['path'] + '\n' for x in planned), encoding='utf-8')
            code, out, err = run([self.tools / 'debugfs.exe', '-w', '-f', posix(commands),
                                  posix(part['raw'])], timeout=1800, cancel=self.cancel)
            (report / f'{part["name"]}-delete.log').write_bytes(out + err)
            text = (out + err).decode(errors='replace').lower()
            require(code == 0 and 'not found' not in text and 'error' not in text,
                    '缓存清理命令执行失败；原盘未改写。')
            self._fsck(part['raw'], report, part['name'] + '-after-clean')

    def process(self, instance, *, analyze=False, clean=False, keep_backup=True):
        """Default is compaction only. Never starts/stops VMs or clears app data."""
        with instance_lock(Path(instance.directory)):
            return self._process(instance, analyze=analyze, clean=clean, keep_backup=keep_backup)

    def _process(self, instance, *, analyze=False, clean=False, keep_backup=True):
        job_id = datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.report_root.mkdir(parents=True, exist_ok=True)
        no_reparse(self.work_root)
        no_reparse(self.report_root)
        job = self.work_root / job_id
        report = self.report_root / job_id
        job.mkdir()
        report.mkdir()
        result = {'job_id': job_id, 'instance': instance.name, 'uuid': instance.uuid,
                  'mode': 'analyze' if analyze else 'optimize', 'status': 'preparing',
                  'clean_known_caches': clean, 'report_dir': str(report), 'work_dir': str(job)}
        record = report / 'result.json'
        atomic_json(record, result)
        try:
            fresh = read_instance(Path(instance.config), Path(instance.root))
            require((fresh.uuid, fresh.disk) == (instance.uuid, instance.disk), '实例配置已发生变化，请重新扫描。')
            target = Path(fresh.disk)
            require(target.exists(), '数据盘缺失，请先恢复原盘。')
            backup = target.with_name(target.name + BACKUP_SUFFIX)
            staged = target.with_name(target.name + STAGE_SUFFIX)
            receipt = Path(fresh.directory) / '.memu-cleaner.json'
            self.manager.assert_off(fresh)
            if not analyze:
                require(not backup.exists() and not staged.exists(), '存在上次备份或未完成任务，请先恢复或处理备份。')
            self.emit('锁定数据盘并核对原文件', 2)
            with disk_guard(target):
                original_stat = target.stat()
                original_hash = digest(target, self.cancel)
                config_hash = digest(Path(fresh.config), self.cancel)
                result.update(original_bytes=original_stat.st_size, original_sha256=original_hash,
                              disk=str(target), backup=str(backup))
                disk.read_header(target)
                with disk.image_at(target) as image:
                    parts = disk.partitions(image)
                # Peak bound: two sets of source allocations plus candidate and validation overhead.
                required = original_stat.st_size * 3 + PEAK_SPACE_OVERHEAD
                require(shutil.disk_usage(self.work_root).free >= required,
                        f'临时目录空间不足，需要至少 {required / 2**30:.2f} GiB。')
                disk.extract(target, parts, job, self.emit, self.cancel)
                self.emit('恢复副本日志并检查文件系统', 23)
                for part in parts:
                    self._fsck(part['raw'], report, part['name'], recover=True)
                manifest = disk.manifest(parts, clean, self.emit, self.cancel)
                atomic_json(report / 'files-before.json', manifest)
                deleted = [{'partition': name, **entry} for name, entries in manifest.items()
                           for entry in entries if entry['delete']]
                atomic_json(report / 'cleanup-plan.json', deleted)
                self.emit(f'已确认 {len(deleted)} 个已知缓存文件', 35)
                self._clean(parts, manifest, job, report)
                candidate = job / target.name
                expected = disk.compact(target, parts, candidate, self.emit, self.cancel, write=not analyze)
                result.update(optimized_bytes=expected, potential_saving_bytes=max(0, original_stat.st_size - expected),
                              cache_files=len(deleted), cache_bytes=sum(x['size'] for x in deleted))
                if analyze:
                    result.update(status='analyzed', original_unchanged=True)
                elif expected >= original_stat.st_size:
                    result.update(status='no-benefit', original_unchanged=True,
                                  message='本次未产生更小的数据盘，已保留原盘。')
                else:
                    self.emit('独立校验磁盘映射和文件系统', 73)
                    validation = job / 'validation'
                    validation.mkdir()
                    checked_parts = [{k: v for k, v in p.items() if k != 'raw'} for p in parts]
                    disk.extract(candidate, checked_parts, validation,
                                 lambda m, p: self.emit('验证：' + m, 76), self.cancel)
                    for part in checked_parts:
                        self._fsck(part['raw'], report, part['name'] + '-rebuilt')
                    checks = disk.verify(candidate, parts, manifest, self.cancel)
                    result.update(checks)
                    require(digest(Path(fresh.config), self.cancel) == config_hash, '实例配置在处理期间变化，已停止。')
                    require(target.stat().st_size == original_stat.st_size and
                            target.stat().st_mtime_ns == original_stat.st_mtime_ns and
                            digest(target, self.cancel) == original_hash, '原磁盘在处理期间变化，已停止。')
                    require(shutil.disk_usage(target.parent).free >= expected + 64 * 1024 * 1024,
                            '实例所在磁盘不足以暂存新盘。')
                    self.manager.assert_off(fresh)
                    optimized_hash = digest(candidate, self.cancel)
                    self.emit('安装已验证的数据盘', 92)
                    try:
                        with candidate.open('rb') as source, staged.open('xb') as destination:
                            while data := source.read(4 * 1024 * 1024):
                                check_cancel(self.cancel)
                                destination.write(data)
                            destination.flush()
                            os.fsync(destination.fileno())
                        require(digest(staged, self.cancel) == optimized_hash, '新磁盘复制校验失败。')
                        self.manager.assert_off(fresh)
                        check_cancel(self.cancel)
                        result.update(status='prepared', optimized_sha256=optimized_hash,
                                      backup_retained=True, validated=True)
                        atomic_json(receipt, result)
                        # Commit is short and deliberately not cancellable.
                        os.rename(target, backup)
                        try:
                            os.rename(staged, target)
                        except BaseException:
                            os.rename(backup, target)
                            result['status'] = 'rolled-back'
                            atomic_json(receipt, result)
                            raise
                        result['status'] = 'installed'
                        atomic_json(receipt, result)
                        if not keep_backup:
                            backup.unlink()
                            result['backup_retained'] = False
                        result['actual_reclaimed_bytes'] = 0 if result['backup_retained'] else result['potential_saving_bytes']
                        result['status'] = 'complete'
                        atomic_json(receipt, result)
                    finally:
                        if staged.exists():
                            # Only an uninstalled stage created by this call can reach here.
                            staged.unlink()
                atomic_json(record, result)
                self._summary(report, result)
                self.emit('分析完成' if analyze else '处理完成', 100)
                return result
        except BaseException as error:
            result.update(status='failed', error=str(error))
            atomic_json(record, result)
            self._summary(report, result)
            raise
        finally:
            # Job directories are generated by this call and contain only derived scratch files.
            if job.parent.resolve() == self.work_root.resolve() and job.exists():
                shutil.rmtree(job)

    def backup_action(self, instance, action):
        with instance_lock(Path(instance.directory)):
            return self._backup_action(instance, action)

    def _backup_action(self, instance, action):
        require(action in ('restore', 'discard'), '备份操作无效。')
        fresh = read_instance(Path(instance.config), Path(instance.root))
        self.manager.assert_off(fresh)
        target = Path(fresh.disk)
        backup = target.with_name(target.name + BACKUP_SUFFIX)
        staged = target.with_name(target.name + STAGE_SUFFIX)
        receipt = Path(fresh.directory) / '.memu-cleaner.json'
        no_reparse(backup)
        no_reparse(receipt)
        require(receipt.is_file() and receipt.stat().st_size < 1024 * 1024, '缺少本工具的备份记录。')
        record = json.loads(receipt.read_text(encoding='utf-8'))
        require(record.get('uuid') == fresh.uuid and record.get('disk') == str(target), '备份记录与实例不匹配。')
        require(backup.is_file(), '没有可处理的原盘备份。')
        with contextlib.ExitStack() as stack:
            stack.enter_context(disk_guard(backup))
            if target.exists():
                stack.enter_context(disk_guard(target))
            require(digest(backup, self.cancel) == record['original_sha256'], '备份内容与记录不符，已停止。')
            self.manager.assert_off(fresh)
            if action == 'discard':
                require(target.is_file() and record.get('validated') and record.get('status') in ('installed', 'complete'),
                        '当前磁盘未确认安装成功，不能删除原盘备份。')
                backup.unlink()
                record.update(backup_retained=False, actual_reclaimed_bytes=record['potential_saving_bytes'])
            else:
                displaced = target.with_name(target.name + '.restore-stage')
                require(not displaced.exists(), '存在未完成的恢复暂存文件，请先检查。')
                if target.exists():
                    os.rename(target, displaced)
                try:
                    os.rename(backup, target)
                except BaseException:
                    if displaced.exists():
                        os.rename(displaced, target)
                    raise
                record.update(status='restored', backup_retained=False)
                atomic_json(receipt, record)
                if displaced.exists():
                    displaced.unlink()
                if staged.exists():
                    no_reparse(staged)
                    require(digest(staged, self.cancel) == record.get('optimized_sha256'), '暂存文件校验不符。')
                    staged.unlink()
            atomic_json(receipt, record)
            return record
