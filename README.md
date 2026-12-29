# MEmu 空间清理工具 1.2

## 下载

- [Windows 64 位 EXE](https://github.com/czj123581/xy_clear/releases/download/v1.2.0/MEmuCleaner.exe)
- [完整源码包（含第三方对应源码）](https://github.com/czj123581/xy_clear/releases/download/v1.2.0/MEmuCleaner-source.zip)
- [发布记录及 SHA256 校验文件](https://github.com/czj123581/xy_clear/releases/tag/v1.2.0)
- [测试与验证记录](VALIDATION.md)

中控台可调用 `memu_cleaner.updates.install_latest()` 自动检查最新版、下载并校验 SHA256 后替换本地 EXE，失败时不会覆盖原程序；调用示例见 [INTEGRATION.md](INTEGRATION.md)。

Git 仓库提供工具源码、原生运行时、测试及构建脚本。体积较大的第三方源码归档包含在 Release 的完整源码包中，详见 [third-party-sources/README.md](third-party-sources/README.md)。

Windows 64 位独立 GUI，界面使用 Python + PySide6，与 `C:\codex_user\xy_zhongkong` 的技术栈一致。双击 `MEmuCleaner.exe` 即可运行，无须安装 Python。需要本机已安装逍遥模拟器及其 `MEmuManage.exe`。

## 使用

1. 选择 `MEmu\MemuHyperv VMs` 根目录，点击“扫描实例”。默认不勾选任何实例。
2. 正常关闭要处理的实例，勾选它们，先点“分析所选”。分析只修改临时副本。
3. 点“优化所选”。默认仅回收闲置磁盘块；可选择同时清理已知缓存。
4. 首次测试建议保留原盘备份。启动模拟器验证后，正常关闭，再点“释放备份空间”。
5. 如需退回优化前状态，选择实例并点“恢复原盘”。恢复会丢弃优化后写入的数据。

保留备份时，新盘和原盘同时占用空间；备份移除后才会实际腾出空间。程序不会自动启动或关闭模拟器，也不会执行清除应用数据、卸载应用或重启 ADB。

## 批量清理进度

界面每秒刷新“剩余待清理”“预计剩余时间”和“已运行时间”。剩余数量按本轮所选实例统计，包含当前处理、尚未开始及失败的实例；失败项不会自动重试。总体进度条显示本轮队列进度。

首台成功完成前显示“估算中”，随后根据成功实例的耗时和数据盘大小估算本轮剩余时间。磁盘速度、文件数量与校验耗时会影响实际时长，当前实例明显变慢时显示“重新估算中”。分析、恢复和释放备份也支持统计。

完成、失败或停止后，保留本轮总耗时和剩余数量，状态栏列出完成、失败及未处理数量；自动刷新实例列表不会清空这些统计。开始下一轮任务时重新计时。

## 1.2.0 界面功能

- 名称筛选支持部分匹配；“仅显示已勾选”便于批量复核。
- 点击表格标题可升序/降序排序：名称、状态、数据盘大小、可减少空间、备份大小和处理结果。筛选、排序和刷新不会丢失勾选。
- 默认开启“分析完成后自动优化所选”：只有分析成功的实例会进入优化，失败实例不会自动写入。
- “预检查”只读核对实例关闭、配置和磁盘格式、数据盘存在及临时空间，不通过的实例会跳过。
- 支持暂停队列、重试失败实例、导出批量 JSON 报告和下载最新版 EXE。

## 清理边界

- 默认“同时清理已知缓存”关闭，仅压缩。
- 勾选后只处理明确路径：安装器 `package数字.apk`、图库 `.thumbnails` 图片、图库 `imgcache`、逍遥桌面图片缓存、ANR 和 tombstone 日志。
- 任意第三方应用的 `cache` 目录不会被泛化清空；`.dat` 等标识文件保留。
- 数据库、登录信息、应用设置、聊天和游戏数据、脚本、插件、OCR 程序和原照片都不在清理名单。

当前支持无快照的单文件动态 VMDK（monolithicSparse）、4096 字节块的 ext4、已登记的独立实例。运行中、保存状态、快照、差分链、链接共享、加密分区及不支持格式会停止处理。扫描阶段显示“未运行”不等于已验证支持，实际处理前还会核实状态和磁盘格式。

流程：锁定原盘禁止其他进程写入 → 临时稀疏分区副本 → 仅重放日志 → 完整只读 fsck → 文件与扩展属性清单 → 可选缓存清理 → 按块位图重建 → 独立提取并 fsck → 所有保留项内容/权限/扩展属性核验 → 原盘哈希再核对 → 原盘改名备份与新盘替换。异常在替换之前不会改写原盘；替换第二步失败自动回滚。

需要临时空间，预检按原盘三倍加 768 MiB 保守估算；工作目录可选其他本地 NTFS 磁盘。临时文件在正常结束/取消/失败后清理。意外断电留下的工作目录以任务号命名，不会自动删除未知文件。

配置：`%LOCALAPPDATA%\MEmuCleaner\settings.json`。详细结果、缓存路径清单、完整性清单、fsck 输出：`%LOCALAPPDATA%\MEmuCleaner\reports\任务号\`。原盘备份在实例目录，后缀 `.memu-cleaner-backup`；恢复记录为 `.memu-cleaner.json`，请一起保留。

## 源码与构建

```powershell
python -m pip install -r requirements.txt
python main.py
.\build.ps1 -Python python
```

`native/` 包含便携 e2fsprogs/Cygwin 运行时，无须额外安装。核心代码是 `memu_cleaner/service.py`，GUI 是 `memu_cleaner/gui.py`。实际磁盘算法在 `disk.py`，明确清理规则在 `safety.py`。源码使用 AGPL-3.0-or-later；依赖和许可见 `THIRD_PARTY.md`。

## 接入中控台

推荐先以外部 EXE + JSON 接口测试；也可以把 `memu_cleaner/`、`native/` 及依赖放入中控台，由现有 QThread 调用。示例见 `INTEGRATION.md`。本次没有修改中控台工程文件。

测试使用真实 ext4/VMDK 临时样本，涵盖压缩、保留应用数据、删除名单、恢复、取消、写锁与回滚。运行 `python -m unittest discover -s tests -v`；测试夹具所需 `mke2fs.exe` 已包含在 native，可用 `MEMU_TEST_TOOLS` 指定其他工具目录。
