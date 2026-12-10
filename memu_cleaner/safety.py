from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading


class CleanerError(Exception):
    """An actionable error safe to display in the UI."""


class Cancelled(CleanerError):
    pass


def require(condition, message):
    if not condition:
        raise CleanerError(message)


def check_cancel(cancel: threading.Event | None):
    if cancel is not None and cancel.is_set():
        raise Cancelled('已停止；原盘未被改写。')


def within(path: Path, root: Path):
    return path.resolve().is_relative_to(root.resolve())


def no_reparse(path: Path):
    path = path.absolute()
    for item in (path, *path.parents):
        if item.exists():
            info = item.lstat()
            require(not getattr(info, 'st_file_attributes', 0) & 0x400,
                    f'不处理链接或目录联接：{item}')


def digest(path: Path, cancel=None):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        while data := stream.read(4 * 1024 * 1024):
            check_cancel(cancel)
            value.update(data)
    return value.hexdigest()


def atomic_json(path: Path, value):
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=True, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def run(args, timeout=120, cancel=None):
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    with subprocess.Popen([str(a) for a in args], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, creationflags=flags) as process:
        elapsed = 0
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.25)
                return process.returncode, stdout, stderr
            except subprocess.TimeoutExpired:
                elapsed += 0.25
                if (cancel is not None and cancel.is_set()) or elapsed >= timeout:
                    process.kill()
                    process.communicate()
                    check_cancel(cancel)
                    raise CleanerError(f'命令超时：{Path(args[0]).name}')


@contextlib.contextmanager
def disk_guard(path: Path):
    """Deny writers, including VM starts. Readers and atomic renames remain possible."""
    no_reparse(path)
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                               ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    api.CreateFileW.restype = ctypes.c_void_p
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = api.CreateFileW(str(path), 0x80000000, 1 | 4, None, 3, 0x80, None)
    require(handle != ctypes.c_void_p(-1).value,
            f'无法锁定磁盘，实例可能正在运行或权限不足：{path.name}')
    try:
        yield
    finally:
        api.CloseHandle(handle)


@contextlib.contextmanager
def instance_lock(directory: Path):
    """One optimizer/backup operation per instance, across processes."""
    path = directory / '.memu-cleaner.lock'
    no_reparse(path)
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                               ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    api.CreateFileW.restype = ctypes.c_void_p
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = api.CreateFileW(str(path), 0xc0000000, 0, None, 4, 0x80 | 0x04000000, None)
    require(handle != ctypes.c_void_p(-1).value, '该实例已有清理任务或备份操作正在进行。')
    try:
        yield
    finally:
        api.CloseHandle(handle)


def known_cache(path: str, partition='data') -> str | None:
    """An explicit allowlist; arbitrary app cache directories are not deleted."""
    if partition != 'data' or any(c in path for c in '\r\n"\\'):
        return None
    suffix = Path(path).suffix.lower()
    if suffix in {'.dat', '.db', '.sqlite', '.sqlite3', '.xml', '.json', '.key'}:
        return None
    if re.fullmatch(r'/user_de/0/com\.android\.packageinstaller/cache/package\d+\.apk', path):
        return '安装器临时 APK'
    if re.fullmatch(r'/media/0/DCIM/\.thumbnails/[^/]+', path) and (
            suffix in {'.jpg', '.jpeg', '.png', '.webp'} or Path(path).name.startswith('.thumbdata')):
        return '图库缩略图'
    if re.fullmatch(r'/data/com\.microvirt\.launcher/cache/image_manager_disk_cache/(journal|[a-f0-9]+\.\d+)', path):
        return '逍遥桌面图片缓存'
    if re.fullmatch(r'/media/0/Android/data/com\.android\.gallery3d/cache/imgcache\.(idx|\d+)', path):
        return '图库图片缓存'
    if re.fullmatch(r'/anr/traces(?:\.txt|_\w+\.txt)', path):
        return 'ANR 日志'
    if re.fullmatch(r'/tombstones/tombstone_\d+', path):
        return '崩溃日志'
    return None


def human(size):
    if size is None:
        return '—'
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if abs(size) < 1024 or unit == 'TiB':
            return f'{size:,.2f} {unit}'
        size /= 1024
