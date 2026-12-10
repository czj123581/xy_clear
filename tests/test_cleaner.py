"""Integration fixtures are created under a temporary directory, never a live VM."""
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from memu_cleaner import disk
from memu_cleaner.inventory import read_instance, scan
from memu_cleaner.safety import CleanerError, Cancelled, digest, disk_guard, instance_lock, known_cache, run
from memu_cleaner.service import Cleaner, posix, BACKUP_SUFFIX

TOOLS = Path(os.environ.get('MEMU_TEST_TOOLS', Path(__file__).resolve().parents[1] / 'native'))


class FakeManager:
    off = True
    def assert_off(self, instance):
        if not self.off:
            raise CleanerError('实例仍在运行')


def fixture(root):
    instance_dir = root / 'MemuHyperv VMs' / 'MEmu'
    instance_dir.mkdir(parents=True)
    raw = root / 'fixture.ext4'
    with raw.open('wb') as stream:
        stream.truncate(64 * 1024 * 1024)
    code, out, err = run([TOOLS / 'mke2fs.exe', '-q', '-F', '-t', 'ext4', '-b', '4096',
                           '-L', 'data', '-O', '^64bit,^metadata_csum', posix(raw)])
    if code:
        raise RuntimeError((out + err).decode(errors='replace'))
    payload = root / 'payload.bin'
    payload.write_bytes(b'important application database\x00' * 5000)
    commands = root / 'commands.txt'
    folders = ['/data', '/data/com.example', '/data/com.example/databases', '/data/com.example/files',
               '/data/com.example/cache', '/user_de', '/user_de/0', '/user_de/0/com.android.packageinstaller',
               '/user_de/0/com.android.packageinstaller/cache', '/media', '/media/0', '/media/0/DCIM',
               '/media/0/DCIM/.thumbnails', '/media/0/MobileAnJian', '/media/0/MobileAnJian/Script']
    files = ['/data/com.example/databases/user.db', '/data/com.example/files/auth.json',
             '/data/com.example/cache/unknown.bin', '/media/0/MobileAnJian/Script/user.atc',
             '/user_de/0/com.android.packageinstaller/cache/package123.apk',
             '/media/0/DCIM/.thumbnails/image.jpg', '/media/0/DCIM/.thumbnails/clientudid.dat']
    lines = ['mkdir ' + p for p in folders]
    for p in files:
        lines += ['cd ' + str(Path(p).parent).replace('\\', '/'),
                  f'write "{posix(payload)}" {Path(p).name}']
    lines += ['cd /']
    lines += ['symlink /data/com.example/files/link /data/com.example/databases/user.db']
    commands.write_text('\n'.join(lines), encoding='utf-8')
    code, out, err = run([TOOLS / 'debugfs.exe', '-w', '-f', posix(commands), posix(raw)])
    if code:
        raise RuntimeError((out + err).decode(errors='replace'))
    with raw.open('rb') as stream:
        fs = disk.ExtFS(stream)
        bitmap = disk.allocation_map(fs)
    # Fill eight MiB of known-free ext4 blocks with stale data; no file references these blocks.
    selected = [i for i, used in enumerate(bitmap) if not used][:2048]
    with raw.open('r+b') as stream:
        for block in selected:
            stream.seek(block * 4096)
            stream.write(b'STALE-DATA' * 409 + b'!!!!!!')
    capacity, grain, per, overhead = 262144, 128, 512, 128
    metadata = bytearray(overhead * 512)
    struct.pack_into('<IIIQQQQIQQQ', metadata, 0, 0x564d444b, 1, 3, capacity, grain, 1, 20, per, 22, 21, overhead)
    metadata[73:77] = b'\n \r\n'
    desc = (f'# Disk DescriptorFile\nversion=1\nCID=fffffffe\nparentCID=ffffffff\n'
            f'createType="monolithicSparse"\nRW {capacity} SPARSE "disk2.vmdk"\n'
            'ddb.adapterType = "ide"\nddb.uuid.image = "20261208-dddd-dddd-dddd-000000000001"\n').encode()
    metadata[512:512 + len(desc)] = desc
    primary, redundant = (32, 36, 40, 44), (48, 52, 56, 60)
    struct.pack_into('<4I', metadata, 21 * 512, *primary)
    struct.pack_into('<4I', metadata, 22 * 512, *redundant)
    mbr = bytearray(65536)
    struct.pack_into('<B3sB3sII', mbr, 446, 0, b'\0' * 3, 131, b'\0' * 3, 2048, 131072)
    mbr[510:512] = b'\x55\xaa'
    target = instance_dir / 'disk2.vmdk'
    with target.open('wb') as stream, raw.open('rb') as source:
        stream.write(metadata)
        grains = [(0, bytes(mbr))]
        for position in range(0, raw.stat().st_size, 65536):
            data = source.read(65536)
            if any(data):
                grains.append(((1048576 + position) // 65536, data))
        for logical, data in grains:
            address = stream.tell() // 512
            stream.write(data)
            group, index = divmod(logical, per)
            for table in (primary, redundant):
                struct.pack_into('<I', metadata, table[group] * 512 + index * 4, address)
        stream.seek(0)
        stream.write(metadata)
    config = instance_dir / 'MEmu.memu'
    config.write_text('''<MemuHyperv><Machine uuid="{20261208-aaaa-aaaa-aaaa-000000000001}" name="MEmu">
      <MediaRegistry><HardDisks><HardDisk uuid="{1}" location="disk2.vmdk" format="VMDK" type="Normal"/></HardDisks></MediaRegistry>
      <StorageControllers><StorageController><AttachedDevice type="HardDisk"><Image uuid="{1}"/></AttachedDevice></StorageController></StorageControllers>
      </Machine></MemuHyperv>''', encoding='utf-8')
    return read_instance(config, instance_dir.parent)


class PolicyTests(unittest.TestCase):
    def test_known_cache_allowlist_and_data_protection(self):
        self.assertTrue(known_cache('/media/0/DCIM/.thumbnails/photo.jpg'))
        self.assertTrue(known_cache('/user_de/0/com.android.packageinstaller/cache/package123.apk'))
        for path in ['/data/com.example/databases/a.db', '/data/com.example/cache/important.bin',
                     '/media/0/DCIM/photo.jpg', '/media/0/DCIM/.thumbnails/clientudid.dat',
                     '/media/0/MobileAnJian/Script/code.mq', '/anr/traces.txt\nrm /foo']:
            self.assertIsNone(known_cache(path), path)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='memu-cleaner-test-')
        self.root = Path(self.temp.name)
        self.instance = fixture(self.root)
        self.manager = FakeManager()
        self.cleaner = Cleaner(self.manager, tools=TOOLS, work_root=self.root / 'work', report_root=self.root / 'reports')
        self.target = Path(self.instance.disk)
        self.original = digest(self.target)

    def tearDown(self):
        self.temp.cleanup()

    def test_analysis_never_changes_original(self):
        result = self.cleaner.process(self.instance, analyze=True, clean=True)
        self.assertEqual(result['status'], 'analyzed')
        self.assertEqual(result['cache_files'], 2)
        self.assertGreater(result['potential_saving_bytes'], 6 * 1024 * 1024)
        self.assertEqual(digest(self.target), self.original)
        self.assertFalse(list((self.root / 'work').iterdir()))

    def test_full_cleanup_preserves_data_and_restore(self):
        result = self.cleaner.process(self.instance, clean=True)
        self.assertEqual(result['status'], 'complete')
        self.assertTrue(result['backup_retained'])
        self.assertEqual(result['deleted_files'], 2)
        with disk.image_at(self.target) as image:
            p = disk.partitions(image)[0]
            fs = disk.ExtFS(disk.RangeStream(image, p['offset'], p['size']))
            for path in ['/data/com.example/databases/user.db', '/data/com.example/files/auth.json',
                         '/data/com.example/cache/unknown.bin', '/media/0/MobileAnJian/Script/user.atc',
                         '/media/0/DCIM/.thumbnails/clientudid.dat']:
                self.assertEqual(hashlib.file_digest(fs.get(path).open(), 'sha256').hexdigest(),
                                 digest(self.root / 'payload.bin'))
        self.cleaner.backup_action(self.instance, 'restore')
        self.assertEqual(digest(self.target), self.original)

    def test_compaction_only_and_discard(self):
        result = self.cleaner.process(self.instance)
        self.assertEqual(result['cache_files'], 0)
        self.assertEqual(result['deleted_files'], 0)
        self.cleaner.backup_action(self.instance, 'discard')
        self.assertFalse(Path(str(self.target) + BACKUP_SUFFIX).exists())

    def test_running_is_rejected(self):
        self.manager.off = False
        with self.assertRaises(CleanerError):
            self.cleaner.process(self.instance)
        self.assertEqual(digest(self.target), self.original)

    def test_second_cleaner_is_rejected(self):
        with instance_lock(self.target.parent):
            with self.assertRaises(CleanerError):
                self.cleaner.process(self.instance)
        self.assertFalse((self.target.parent / '.memu-cleaner.lock').exists())

    def test_write_lock_blocks_other_writers(self):
        with disk_guard(self.target):
            with self.assertRaises(PermissionError):
                self.target.open('r+b')

    def test_cancellation_keeps_original(self):
        self.cleaner.cancel.set()
        with self.assertRaises(Cancelled):
            self.cleaner.process(self.instance)
        self.assertEqual(digest(self.target), self.original)

    def test_install_failure_rolls_back(self):
        original_rename = os.rename
        def fail_stage(source, target):
            if str(source).endswith('.memu-cleaner-stage'):
                raise OSError('injected install failure')
            return original_rename(source, target)
        with patch('memu_cleaner.service.os.rename', side_effect=fail_stage):
            with self.assertRaises(OSError):
                self.cleaner.process(self.instance)
        self.assertEqual(digest(self.target), self.original)

    def test_changed_backup_is_rejected(self):
        self.cleaner.process(self.instance)
        backup = Path(str(self.target) + BACKUP_SUFFIX)
        with backup.open('r+b') as stream:
            stream.seek(-10, 2)
            stream.write(b'CORRUPTION')
        with self.assertRaises(CleanerError):
            self.cleaner.backup_action(self.instance, 'restore')

    def test_snapshot_rejected(self):
        config = Path(self.instance.config)
        text = config.read_text().replace('</Machine>', '<Snapshot/></Machine>')
        config.write_text(text)
        with self.assertRaises(CleanerError):
            read_instance(config, config.parent.parent)


if __name__ == '__main__':
    unittest.main(verbosity=2)
