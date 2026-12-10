"""VMDK compaction and ext4 integrity verification, with no GUI dependencies."""
from __future__ import annotations

import contextlib
import ctypes
from dataclasses import dataclass
import hashlib
import math
import msvcrt
from pathlib import Path
import stat
import struct
import time

from dissect.extfs.extfs import ExtFS
from dissect.extfs.exceptions import FileNotFoundError as ExtNotFound
from dissect.hypervisor.disk.vmdk import VMDK
from dissect.util.stream import RangeStream

from .safety import check_cancel, known_cache, require


def sparse(stream):
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                  ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                  ctypes.c_void_p, ctypes.c_void_p]
    returned = ctypes.c_uint32()
    require(api.DeviceIoControl(msvcrt.get_osfhandle(stream.fileno()), 0x900c4, None, 0,
                                None, 0, ctypes.byref(returned), None), '无法创建 NTFS 稀疏临时文件。')


@contextlib.contextmanager
def image_at(path):
    with Path(path).open('rb') as handle:
        image = VMDK(handle)
        try:
            yield image
        finally:
            image.close()


@dataclass
class Header:
    capacity: int
    grain_sectors: int
    per_table: int
    metadata: bytearray
    directories: list
    grains: dict

    @property
    def grain_bytes(self):
        return self.grain_sectors * 512


def read_header(path):
    with Path(path).open('rb') as stream:
        header = stream.read(512)
        require(len(header) == 512, 'VMDK 头不完整。')
        magic, version, flags, capacity, grain, desc, desc_size, per, redundant, primary, overhead = \
            struct.unpack_from('<IIIQQQQIQQQ', header)
        require(magic == 0x564d444b and version == 1 and flags == 3,
                '暂只支持无快照的 monolithicSparse VMDK。')
        require(header[72] == 0, 'VMDK 标记为未正常关闭，请先启动模拟器后正常关机。')
        require(grain == 128 and per == 512 and 0 < capacity <= 512 * 1024 * 1024,
                '磁盘粒度或容量不在当前支持范围（最大 256 GiB）。')
        require(0 < overhead * 512 <= min(Path(path).stat().st_size, 128 * 1024 * 1024), 'VMDK 元数据越界。')
        stream.seek(0)
        metadata = bytearray(stream.read(overhead * 512))
        require(desc > 0 and desc_size > 0 and (desc + desc_size) * 512 <= len(metadata), '磁盘描述符越界。')
        descriptor = bytes(metadata[desc * 512:(desc + desc_size) * 512]).rstrip(b'\0').decode('ascii')
        require('parentCID=ffffffff' in descriptor and 'monolithicSparse' in descriptor,
                '不处理差分磁盘、快照或分卷磁盘。')
        count = math.ceil(math.ceil(capacity / grain) / per)
        directories = []
        for pointer in (primary, redundant):
            require(pointer > 0 and pointer * 512 + count * 4 <= len(metadata), 'VMDK 目录越界。')
            pointers = struct.unpack_from(f'<{count}I', metadata, pointer * 512)
            require(all(p > 0 and (p * 512 + per * 4) <= len(metadata) for p in pointers), 'VMDK 表越界。')
            directories.append(pointers)
        grains = {}
        addresses = set()
        for group, pointer in enumerate(directories[0]):
            table = bytes(metadata[pointer * 512:pointer * 512 + per * 4])
            other = directories[1][group] * 512
            require(table == metadata[other:other + per * 4], 'VMDK 主、副映射表不一致。')
            for index, address in enumerate(struct.unpack(f'<{per}I', table)):
                if not address:
                    continue
                logical = group * per + index
                require(logical * grain < capacity and address >= overhead and address % grain == 0,
                        'VMDK 数据块位置异常。')
                require((address + grain) * 512 <= Path(path).stat().st_size, 'VMDK 数据块越界。')
                require(address not in addresses, 'VMDK 存在重叠数据块。')
                addresses.add(address)
                grains[logical] = address
        return Header(capacity, grain, per, metadata, directories, grains)


def partitions(image):
    image.seek(0)
    mbr = image.read(512)
    require(mbr[510:512] == b'\x55\xaa', '不支持当前分区表。')
    result = []
    ranges = []
    for index in range(4):
        _, _, kind, _, offset, sectors = struct.unpack_from('<B3sB3sII', mbr, 446 + index * 16)
        if not kind or not sectors:
            continue
        require(kind not in (5, 15, 0x85, 0xee), '不支持扩展分区或 GPT。')
        start, length = offset * 512, sectors * 512
        require(0 < start < image.size, '分区起点越界。')
        # Some MEmu releases retain an oversized data-partition length in the MBR.
        # Read only the virtual disk extent; the ext4 size must fit this bound.
        length = min(length, image.size - start)
        require(not any(start < end and start + length > begin for begin, end in ranges), '分区重叠。')
        ranges.append((start, start + length))
        if kind != 0x83:
            continue
        # MEmu also has a raw Linux-type boot/metadata partition. Preserve it verbatim.
        image.seek(start + 1024 + 56)
        if image.read(2) != b'\x53\xef':
            continue
        fs = ExtFS(RangeStream(image, start, length))
        if fs.volume_name not in ('cache', 'data'):
            continue
        size = fs.block_count * fs.block_size
        require(size <= length and fs.block_size == 4096, 'ext4 分区大小或块大小不支持。')
        require(not fs.sb.s_feature_incompat & (0x10000 | 0x8000), '不支持加密或 inline-data ext4。')
        require(not fs.sb.s_feature_ro_compat & 0x200, '不支持 bigalloc ext4。')
        result.append({'index': index, 'name': fs.volume_name, 'offset': start, 'size': size})
    require(sum(p['name'] == 'data' for p in result) == 1 and len({p['name'] for p in result}) == len(result),
            '无法识别唯一的 Android data 分区。')
    return result


def extract(path, parts, job, emit, cancel):
    header = read_header(path)
    outputs = []
    for part in parts:
        raw = job / (part['name'] + '.ext4')
        output = raw.open('xb+')
        sparse(output)
        output.truncate(part['size'])
        part['raw'] = str(raw)
        outputs.append((part, output))
    try:
        with Path(path).open('rb') as source:
            total = max(len(header.grains), 1)
            for number, (logical, address) in enumerate(sorted(header.grains.items())):
                check_cancel(cancel)
                position = logical * header.grain_bytes
                relevant = [(p, o) for p, o in outputs if position < p['offset'] + p['size']
                            and position + header.grain_bytes > p['offset']]
                if relevant:
                    source.seek(address * 512)
                    data = source.read(header.grain_bytes)
                    for part, output in relevant:
                        start = max(position, part['offset'])
                        end = min(position + len(data), part['offset'] + part['size'])
                        piece = data[start - position:end - position]
                        if any(piece):
                            output.seek(start - part['offset'])
                            output.write(piece)
                if number % 1024 == 0:
                    emit('提取分区副本', 8 + 14 * number / total)
    finally:
        for _, output in outputs:
            output.close()


def xattrs(fs, node):
    """Read EA bodies at their actual inode offset (Android uses extra_isize=28)."""
    group, index = divmod(node.inum - 1, fs.sb.s_inodes_per_group)
    desc = fs._read_group_desc(group)
    table = desc.bg_inode_table_lo | (getattr(desc, 'bg_inode_table_hi', 0) << 32)
    fs.fh.seek(table * fs.block_size + index * fs.sb.s_inode_size)
    raw = fs.fh.read(fs.sb.s_inode_size)
    result = []

    def parse(data, start, value_base):
        while start + 4 <= len(data) and data[start:start + 4] != bytes(4):
            require(start + 16 <= len(data), '扩展属性表越界。')
            length, namespace, offset, inum, size, _ = struct.unpack_from('<BBHIII', data, start)
            require(inum == 0, '暂不支持存储在额外 inode 中的扩展属性。')
            require(start + 16 + length <= len(data) and value_base + offset + size <= len(data), '扩展属性值越界。')
            name = data[start + 16:start + 16 + length]
            value = data[value_base + offset:value_base + offset + size]
            result.append((namespace, name.hex(), value.hex()))
            start += (16 + length + 3) & ~3

    if len(raw) > 128:
        extra = struct.unpack_from('<H', raw, 128)[0]
        begin = 128 + extra
        if begin + 4 <= len(raw) and raw[begin:begin + 4] == b'\x00\x00\x02\xea':
            parse(raw, begin + 4, begin + 4)
    if node.inode.i_file_acl_lo:
        address = node.inode.i_file_acl_lo | (node.inode.i_file_acl_high << 32)
        fs.fh.seek(address * fs.block_size)
        data = fs.fh.read(fs.block_size)
        require(data[:4] == b'\x00\x00\x02\xea', '扩展属性块格式错误。')
        parse(data, 32, 0)
    return sorted(result)


def manifest(parts, clean, emit, cancel):
    result = {}
    for part in parts:
        entries = []
        with Path(part['raw']).open('rb') as stream:
            fs = ExtFS(stream)
            require(fs.sb.s_state == 1 and not fs.sb.s_feature_incompat & 4, '文件系统尚未处于干净状态。')
            stack, seen_dirs = [(fs.root, '/')], set()
            hash_cache = {}
            while stack:
                check_cancel(cancel)
                node, path = stack.pop()
                inode = node.inode
                item = {'path': path, 'inode': node.inum, 'mode': inode.i_mode,
                        'uid': inode.i_uid | (inode.i_uid_high << 16),
                        'gid': inode.i_gid | (inode.i_gid_high << 16),
                        'kind': node.filetype, 'size': node.size,
                        'xattrs': xattrs(fs, node),
                        'delete': False}
                if node.filetype == stat.S_IFDIR:
                    require(node.inum not in seen_dirs, '目录包含重复引用或循环。')
                    seen_dirs.add(node.inum)
                    children = [c for c in node.iterdir() if c.filename not in ('.', '..')]
                    for child in children:
                        stack.append((child, (path.rstrip('/') + '/' + child.filename)))
                elif node.filetype == stat.S_IFREG:
                    if node.inum not in hash_cache:
                        value = hashlib.sha256()
                        with node.open() as content:
                            while data := content.read(4 * 1024 * 1024):
                                check_cancel(cancel)
                                value.update(data)
                        hash_cache[node.inum] = value.hexdigest()
                    item['sha256'] = hash_cache[node.inum]
                    item['category'] = known_cache(path, part['name']) if clean else None
                    item['delete'] = bool(item['category'])
                elif node.filetype == stat.S_IFLNK:
                    item['link'] = node.link
                entries.append(item)
                if len(entries) % 100 == 0:
                    emit(f'核对文件 {part["name"]}：{len(entries)} 项', 30)
        result[part['name']] = entries
    return result


def verify(image_path, parts, before, cancel):
    checked = deleted = 0
    with image_at(image_path) as image:
        for part in parts:
            fs = ExtFS(RangeStream(image, part['offset'], part['size']))
            require(fs.sb.s_state == 1 and not fs.sb.s_feature_incompat & 4, '验证发现未关闭的文件系统。')
            hash_cache = {}
            for item in before[part['name']]:
                check_cancel(cancel)
                if item['delete']:
                    try:
                        fs.get(item['path'])
                    except ExtNotFound:
                        deleted += 1
                        continue
                    raise ValueError('缓存未成功删除：' + item['path'])
                node = fs.get(item['path'])
                ino = node.inode
                attrs = xattrs(fs, node)
                require((ino.i_mode, ino.i_uid | (ino.i_uid_high << 16), ino.i_gid | (ino.i_gid_high << 16), attrs) ==
                        (item['mode'], item['uid'], item['gid'], item['xattrs']), '权限或扩展属性变化：' + item['path'])
                if item['kind'] == stat.S_IFREG:
                    require(node.size == item['size'], '文件大小变化：' + item['path'])
                    if node.inum not in hash_cache:
                        value = hashlib.sha256()
                        with node.open() as stream:
                            while data := stream.read(4 * 1024 * 1024):
                                check_cancel(cancel)
                                value.update(data)
                        hash_cache[node.inum] = value.hexdigest()
                    require(hash_cache[node.inum] == item['sha256'], '文件内容变化：' + item['path'])
                elif item['kind'] == stat.S_IFLNK:
                    require(node.link == item['link'], '链接目标变化：' + item['path'])
                checked += 1
    return {'preserved_entries': checked, 'deleted_files': deleted}


def allocation_map(fs):
    result = bytearray(fs.block_count)
    lookup = [bytes((n >> bit) & 1 for bit in range(8)) for n in range(256)]
    for group in range(fs.groups_count):
        desc = fs._read_group_desc(group)
        first = fs.sb.s_first_data_block + group * fs.sb.s_blocks_per_group
        count = min(fs.sb.s_blocks_per_group, fs.block_count - first)
        if getattr(desc, 'bg_flags', getattr(desc, 'bg_pad', 0)) & 2:
            result[first:first + count] = b'\x01' * count
        else:
            address = desc.bg_block_bitmap_lo | (getattr(desc, 'bg_block_bitmap_hi', 0) << 32)
            fs.fh.seek(address * fs.block_size)
            bitmap = fs.fh.read(math.ceil(count / 8))
            require(len(bitmap) == math.ceil(count / 8), '块位图不完整。')
            result[first:first + count] = b''.join(lookup[n] for n in bitmap)[:count]
    return result


def compact(path, parts, target, emit, cancel, write=True):
    header = read_header(path)
    metadata = header.metadata
    for directory in header.directories:
        for pointer in directory:
            metadata[pointer * 512:pointer * 512 + header.per_table * 4] = bytes(header.per_table * 4)
    regions = []
    candidates = set(header.grains)
    written = 0
    with contextlib.ExitStack() as stack:
        source = stack.enter_context(Path(path).open('rb'))
        for part in parts:
            stream = stack.enter_context(Path(part['raw']).open('rb'))
            fs = ExtFS(stream)
            regions.append((part, stream, allocation_map(fs)))
            # Newly allocated blocks after journal recovery may lack an original VMDK grain.
            candidates.update(range(part['offset'] // header.grain_bytes,
                                    math.ceil((part['offset'] + part['size']) / header.grain_bytes)))
        out = stack.enter_context(target.open('xb+')) if write else None
        if out:
            out.write(metadata)
        total = max(len(candidates), 1)
        for number, logical in enumerate(sorted(candidates)):
            check_cancel(cancel)
            position = logical * header.grain_bytes
            content = bytearray(header.grain_bytes)
            if logical in header.grains:
                source.seek(header.grains[logical] * 512)
                content[:] = source.read(header.grain_bytes)
            for part, stream, bitmap in regions:
                start = max(position, part['offset'])
                end = min(position + header.grain_bytes, part['offset'] + part['size'])
                if start >= end:
                    continue
                relative = start - part['offset']
                stream.seek(relative)
                content[start - position:end - position] = stream.read(end - start)
                for offset in range(0, end - start, 4096):
                    if not bitmap[(relative + offset) // 4096]:
                        begin = start - position + offset
                        content[begin:begin + 4096] = bytes(4096)
            if any(content):
                if out:
                    address = out.tell() // 512
                    out.write(content)
                    table, index = divmod(logical, header.per_table)
                    for directory in header.directories:
                        struct.pack_into('<I', metadata, directory[table] * 512 + index * 4, address)
                written += 1
            if number % 1024 == 0:
                emit('重建紧凑数据盘' if write else '计算可回收空间', 42 + 28 * number / total)
        if out:
            out.seek(0)
            out.write(metadata)
            out.flush()
            import os
            os.fsync(out.fileno())
    return len(metadata) + written * header.grain_bytes
