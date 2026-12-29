"""Small, dependency-free updater helpers for the controller integration."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import json
from urllib.request import Request, urlopen


LATEST_EXE_URL = 'https://github.com/czj123581/xy_clear/releases/latest/download/MEmuCleaner.exe'
LATEST_API_URL = 'https://api.github.com/repos/czj123581/xy_clear/releases/latest'
class UpdateError(RuntimeError):
    pass


def sha256(path, chunk_size=4 * 1024 * 1024):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while data := stream.read(chunk_size):
            digest.update(data)
    return digest.hexdigest()


def download(url=LATEST_EXE_URL, destination=None, *, expected_sha256=None, progress=None, timeout=60, opener=None):
    """Download to a sibling temporary file and atomically replace destination.

    If a checksum is supplied, the destination is left untouched on mismatch.
    """
    opener = opener or urlopen
    if destination is None:
        raise ValueError('必须提供下载目标路径。')
    destination = Path(destination).absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=destination.name + '.', suffix='.download',
                                                   dir=destination.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        request = Request(url, headers={'User-Agent': 'MEmuCleaner-updater'})
        with opener(request, timeout=timeout) as response, temporary.open('wb') as output:
            total = int(response.headers.get('Content-Length') or 0)
            received = 0
            while data := response.read(1024 * 1024):
                output.write(data)
                received += len(data)
                if progress:
                    progress(received, total)
        actual = sha256(temporary)
        if expected_sha256 and actual.lower() != expected_sha256.lower():
            raise ValueError(f'下载文件 SHA256 不匹配：{actual}')
        temporary.replace(destination)
        return {'path': str(destination), 'bytes': destination.stat().st_size, 'sha256': actual}
    finally:
        if temporary.exists():
            temporary.unlink()


def latest_release(*, opener=None, timeout=60):
    opener = opener or urlopen
    request = Request(LATEST_API_URL, headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'MEmuCleaner-updater'})
    try:
        with opener(request, timeout=timeout) as response:
            data = json.loads(response.read().decode('utf-8'))
    except Exception as error:
        raise UpdateError('获取最新版本信息失败：' + str(error)) from error
    if data.get('draft') or data.get('prerelease') or not data.get('tag_name'):
        raise UpdateError('最新发布版本不可用。')
    assets = {asset.get('name'): asset for asset in data.get('assets', [])}
    exe = assets.get('MEmuCleaner.exe')
    checksum = assets.get('MEmuCleaner-SHA256.txt')
    if not exe or not checksum or not exe.get('browser_download_url') or not checksum.get('browser_download_url'):
        raise UpdateError('发布包缺少 EXE 或 SHA256 校验文件。')
    return {'version': str(data['tag_name']).lstrip('v'), 'exe_url': exe['browser_download_url'],
            'checksum_url': checksum['browser_download_url'], 'size': int(exe.get('size') or 0),
            'tag': data['tag_name']}


def _download_bytes(url, *, opener=None, timeout=60):
    opener = opener or urlopen
    request = Request(url, headers={'User-Agent': 'MEmuCleaner-updater'})
    with opener(request, timeout=timeout) as response:
        return response.read()


def install_latest(destination, *, progress=None, opener=None, timeout=60):
    opener = opener or urlopen
    destination = Path(destination).absolute()
    release = latest_release(opener=opener, timeout=timeout)
    try:
        checksum_text = _download_bytes(release['checksum_url'], opener=opener, timeout=timeout).decode('utf-8', errors='replace')
        expected = next((line.split()[0] for line in checksum_text.splitlines()
                         if line.strip().endswith('MEmuCleaner.exe') and len(line.split()) >= 2), '')
        if len(expected) != 64:
            raise UpdateError('校验文件中没有 MEmuCleaner.exe 的 SHA256。')
        return download(release['exe_url'], destination, expected_sha256=expected, progress=progress, timeout=timeout, opener=opener) | {'version': release['version']}
    except UpdateError:
        raise
    except Exception as error:
        raise UpdateError('下载最新版失败：' + str(error)) from error
