# 第三方组件与来源

本工具自身源码：AGPL-3.0-or-later。随附对应许可正文及完整自有源码，未修改 Dissect 和 e2fsprogs/Cygwin 源码。

| 组件 | 版本 / 许可 | 原始源码 |
| --- | --- | --- |
| dissect.extfs | 3.15 / AGPL-3.0-or-later | https://github.com/fox-it/dissect.extfs |
| dissect.hypervisor | 3.21 / AGPL-3.0-or-later | https://github.com/fox-it/dissect.hypervisor |
| dissect.util | 3.24 / AGPL-3.0-or-later | https://github.com/fox-it/dissect.util |
| dissect.cstruct | 4.7 / MIT | https://github.com/fox-it/dissect.cstruct |
| PySide6 / Shiboken | 6.11.1 / LGPLv3（使用动态 Qt DLL） | https://code.qt.io/pyside/pyside-setup.git |
| Qt | 6.11.1 / LGPLv3，相关许可见 licenses/Qt | https://download.qt.io/official_releases/qt/ |
| Python | 3.13.2 / PSF | https://www.python.org/downloads/release/python-3132/ |
| PyInstaller | 6.21.0 / GPL with bootloader exception | https://github.com/pyinstaller/pyinstaller |
| defusedxml | 0.7.1 / PSF | https://github.com/tiran/defusedxml |
| e2fsprogs | 1.44.5-1 / GPL-2.0 | https://mirrors.kernel.org/sourceware/cygwin/x86_64/release/e2fsprogs/ |
| Cygwin / runtime DLL | 3.6.12-1 等 / 各自许可 | https://mirrors.kernel.org/sourceware/cygwin/x86_64/release/ |

native 目录只打包执行磁盘检查所需的 EXE 和动态库。构建所用 Cygwin 安装包经镜像索引的 SHA512 校验。licenses/native-sources.json 列出各源码包 URL 和校验值；对应压缩源码包随发布放在 third-party-sources/，可据此重建/替换动态库。GUI 使用 Qt Core、Gui、Widgets；其余构建时收集的未使用磁盘格式模块仅用于 Dissect 动态导入。

若需更换 Qt 或原生动态库，可在源码工程中替换依赖后重新构建；也可将 EXE 运行时解包文件与对应版本 DLL 一起使用。源代码公开链接、版权与许可正文随交付保留。
