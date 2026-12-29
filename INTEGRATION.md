# 合并至 xy_zhongkong

现有项目：Python + PySide6。此交付使用相同界面框架，核心不依赖窗口。

## 方式一：先调用独立 EXE

窗口版 EXE 使用 `--json-output` 输出结果文件，退出码 0 为成功，1 为至少一项失败。命令行不会隐式处理所有实例，执行分析和优化必须给出 UUID。

```powershell
.\MEmuCleaner.exe --command scan --root "D:\MEmu\MemuHyperv VMs" --json-output scan.json
.\MEmuCleaner.exe --command analyze --root "D:\MEmu\MemuHyperv VMs" --uuid 实例UUID --json-output analysis.json
.\MEmuCleaner.exe --command optimize --root "D:\MEmu\MemuHyperv VMs" --uuid 实例UUID --json-output result.json
```

可重复 `--uuid` 处理多台；默认保留备份。可选 `--clean-known-caches`、`--release-backup`、`--manager`、`--work-dir`、`--report-dir`。备份操作 `--command restore` 或 `--command discard`。

通过 `QProcess` 在后台运行，完成后读取 JSON；不要阻塞 GUI 线程。结果中 `potential_saving_bytes` 为原数据盘与紧凑盘的差，`actual_reclaimed_bytes` 在保留备份时为 0。

## 方式二：直接调用模块

```python
import threading
from memu_cleaner.inventory import Manager, scan
from memu_cleaner.service import Cleaner

root = r'D:\MEmu\MemuHyperv VMs'
manager = Manager(root)
instances = scan(root, manager)
cancel = threading.Event()
cleaner = Cleaner(manager, emit=lambda text, percent: progress.emit(text, percent), cancel=cancel)
# 在工作线程中运行；调用者传入已明确选择的实例。
result = cleaner.process(instance, analyze=False, clean=False, keep_backup=True)
```

现有调度器应先暂停目标实例的派发。程序使用文件共享写锁防止处理期间启动磁盘，但应让调度器主动避让，以免普通启动任务报错。优化期间不要同时运行中控台已有的强制进程清理流程。只对所选实例串行处理。

`Cleaner.backup_action(instance, 'restore'/'discard')` 提供备份操作；丢弃备份应在用户完成模拟器启动验证后执行。恢复会舍弃新盘上新增的状态，因此 UI 需沿用本工具的提示。

打包需把 `native` 目录加入 PyInstaller datas；可使用 `Cleaner(tools=...)` 显式传入工具目录。窗口类 `MainWindow` 可按中控台布局改为对话框，先保持 `service.py` 独立更便于验证。

## 中控台下载更新

`memu_cleaner.updates.install_latest(target)` 从本项目 GitHub Release 查询最新版，下载 `MEmuCleaner.exe` 及同一 Release 的 `MEmuCleaner-SHA256.txt`，校验 SHA256 后才原子替换目标文件。下载失败、长度异常或校验失败时，原文件保持不变。

```python
from pathlib import Path
from memu_cleaner.updates import install_latest

result = install_latest(
    Path('tools/MEmuCleaner.exe'),
    progress=lambda received, total: print(f'{received / total:.0%}'),
)
print(result['version'], result['sha256'])
```

更新时请先关闭正在运行的 MEmuCleaner，再让用户确认下载。不要从任意用户输入地址下载 EXE；更新模块只接受 `github.com/czj123581/xy_clear` 的正式 Release。

## 界面批量进度（1.1.0）

`memu_cleaner/batch.py` 提供不依赖 Qt 的 `BatchProgress`。界面通过 Worker 的 `item_started(uuid, monotonic_seconds)` 与 `item_finished(uuid, status, monotonic_seconds)` 信号记录每台实例的耗时，并每秒刷新剩余数量、预计剩余时间和总用时。

`remaining` 含当前、未开始和失败项，`pending` 是本轮尚未处理完的队列数。首台成功完成后才给出估算；异常失败耗时不参与估算，失败实例不自动重试。`Cleaner` 和命令行 JSON 结果保持原接口。

依赖含 Dissect AGPL-3.0-or-later，直接合并分发前应按该许可证处理对应源码义务。运行外部 EXE 的接口和直接导入代码是两种不同的集成方式；这份说明不替代许可证正文。

## 1.2.0 新增界面行为

名称筛选和“仅显示已勾选”只改变视图；选择状态按 UUID 保存。表头排序不会改变处理顺序以外的安全规则。

分析按钮默认在成功分析后自动启动优化，失败项会保留失败状态并不写入。关闭“分析完成后自动优化所选”即可只分析。

预检查调用 `service.preflight(instance, manager, work_root)`，不改写数据盘；优化和分析线程也会在每台实例开始前再次执行预检查。`export_batch_report(path, results, ...)` 可保存控制台所需的批量 JSON 结果。
