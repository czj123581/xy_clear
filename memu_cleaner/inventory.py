from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re

from defusedxml import ElementTree as ET

from .safety import CleanerError, no_reparse, require, run, within


@dataclass
class Instance:
    root: str
    directory: str
    config: str
    uuid: str = ''
    name: str = ''
    display_name: str = ''
    disk: str = ''
    size: int = 0
    state: str = 'unknown'
    error: str = ''
    backup_bytes: int = 0

    def to_dict(self):
        return asdict(self)


def elements(node, name):
    return [e for e in node.iter() if e.tag.rsplit('}', 1)[-1] == name]


def normalized_root(value):
    path = Path(value).absolute()
    if (path / 'MemuHyperv VMs').is_dir():
        path /= 'MemuHyperv VMs'
    require(path.is_dir(), '请选择存在的 MemuHyperv VMs 目录。')
    no_reparse(path)
    return path.resolve()


def read_instance(config: Path, root: Path):
    no_reparse(config)
    directory = config.parent.resolve()
    require(directory.parent == root.resolve(), '实例必须位于所选根目录的直接子目录。')
    require(config.stat().st_size < 8 * 1024 * 1024, '实例配置过大，已拒绝处理。')
    document = ET.parse(config).getroot()
    machines = elements(document, 'Machine')
    require(len(machines) == 1, '配置中的 Machine 节点数量异常。')
    machine = machines[0]
    uuid = machine.get('uuid', '').strip('{}').lower()
    require(re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', uuid), '实例 UUID 无效。')
    require(not elements(machine, 'Snapshot') and not machine.get('currentSnapshot')
            and not machine.get('stateFile'), '带快照或保存状态的实例暂不支持，请先正常关机并合并快照。')
    hard_disks = elements(machine, 'HardDisk')
    require(not any(elements(d, 'HardDisk')[1:] for d in hard_disks), '暂不支持差分磁盘链。')
    by_id = {d.get('uuid', '').lower(): d for d in hard_disks}
    attached = []
    controllers = elements(machine, 'StorageControllers')
    require(len(controllers) == 1, '无法确定当前挂载磁盘。')
    for device in elements(controllers[0], 'AttachedDevice'):
        if device.get('type') != 'HardDisk':
            continue
        for image in elements(device, 'Image'):
            disk = by_id.get(image.get('uuid', '').lower())
            require(disk is not None, '磁盘登记与挂载信息不一致。')
            require(disk.get('format') == 'VMDK' and disk.get('type', 'Normal') == 'Normal',
                    '当前版本只支持普通 VMDK 数据盘。')
            path = (directory / disk.get('location', '')).absolute()
            no_reparse(path)
            require(path.resolve().parent == directory, '不处理实例目录以外或共享的数据盘。')
            attached.append(path)
    candidates = [p for p in attached if re.search(r'(?:disk2|data)\.vmdk$', p.name, re.I)]
    require(len(candidates) == 1, '无法唯一确定数据盘；当前支持 disk2.vmdk 或 data.vmdk。')
    disk = candidates[0]
    require(disk.suffix.lower() == '.vmdk', '数据盘格式不支持。')
    require(not disk.exists() or disk.stat().st_nlink == 1, '不处理被硬链接共享的数据盘。')
    properties = {p.get('name'): p.get('value', '') for p in elements(machine, 'GuestProperty')}
    backup = directory / (disk.name + '.memu-cleaner-backup')
    no_reparse(backup)
    return Instance(str(root), str(directory), str(config), uuid, machine.get('name', directory.name),
                    properties.get('name_tag') or machine.get('name', directory.name), str(disk),
                    disk.stat().st_size if disk.exists() else 0,
                    backup_bytes=backup.stat().st_size if backup.exists() else 0)


class Manager:
    def __init__(self, root, executable=None):
        root = normalized_root(root)
        options = [Path(executable)] if executable else [
            root.parent.parent / 'MEmuHyperv' / 'MEmuManage.exe',
            root.parent / 'MEmuHyperv' / 'MEmuManage.exe',
            root.parent / 'MEmuManage.exe']
        self.path = next((p.resolve() for p in options if p.is_file()), None)
        require(self.path is not None, '找不到 MEmuManage.exe；请在设置中指定逍遥后台管理程序。')

    def command(self, *args):
        code, out, err = run([self.path, *args], timeout=25)
        require(code == 0, '逍遥管理命令失败：' + err.decode(errors='replace')[-600:])
        return out.decode('utf-8', errors='replace')

    def listing(self, running=False):
        output = self.command('list', 'runningvms' if running else 'vms')
        return {u.lower() for u in re.findall(r'\{([0-9a-fA-F-]{36})\}', output)}

    def assert_off(self, instance):
        output = self.command('showvminfo', instance.uuid, '--machinereadable')
        match = re.search(r'^VMState="([^"]+)"', output, re.M)
        require(match is not None and match.group(1) in ('poweroff', 'aborted'),
                '实例仍在运行、切换状态或处于保存状态，已跳过。')
        match = re.search(r'^CfgFile="([^"]+)"', output, re.M)
        require(match is not None, '无法核对实例配置路径。')
        actual = match.group(1).replace('\\\\', '\\')
        require(os.path.normcase(str(Path(actual).resolve())) ==
                os.path.normcase(str(Path(instance.config).resolve())), 'UUID 对应的实例配置路径不一致。')
        require(str(Path(instance.disk)).lower() in output.lower().replace('\\\\', '\\'),
                '数据盘未挂载在该实例上。')


def scan(root, manager=None):
    root = normalized_root(root)
    manager = manager or Manager(root)
    registered, running = manager.listing(), manager.listing(True)
    records = []
    for directory in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not directory.is_dir() or directory.name.startswith('.'):
            continue
        try:
            no_reparse(directory)
            configs = list(directory.glob('*.memu'))
            if not configs:
                continue
            require(len(configs) == 1, '目录中有多个实例配置，已拒绝处理。')
            record = read_instance(configs[0], root)
            record.state = 'running' if record.uuid in running else (
                'stopped' if record.uuid in registered else 'unregistered')
            if record.state == 'unregistered':
                record.error = '实例未登记，无法核实运行状态。'
            elif not Path(record.disk).exists():
                record.error = '数据盘缺失；若存在清理备份，可使用恢复功能。'
            records.append(record)
        except (OSError, CleanerError, ET.ParseError) as error:
            records.append(Instance(str(root), str(directory), '', name=directory.name,
                                    display_name=directory.name, error=str(error)))
    return records
