# 第三方对应源码

完整源码包可从 [v1.0.0 Release](https://github.com/czj123581/xy_clear/releases/tag/v1.0.0) 下载：`MEmuCleaner-source.zip`。

解压后，`MEmuCleaner-source/third-party-sources/` 包含随 EXE 分发的原生组件及 Python 组件对应源码：

- `e2fsprogs-1.44.5-1-src.tar.xz`
- `cygwin-3.6.12-1-src.tar.xz`
- `util-linux-2.40.2-2-src.tar.xz`
- `gettext-0.26-2-src.tar.xz`
- `gcc-14.4.0-1-src.tar.zst`
- `libiconv-1.19-2-src.tar.xz`
- `python-components.zip`

原生组件的上游 URL、文件大小和 SHA512 校验值见 [native-sources.json](../licenses/native-sources.json)，组件说明与许可见 [THIRD_PARTY.md](../THIRD_PARTY.md)。

这些归档保留在 Release 的完整源码包中，Git 仓库保留清理工具源码、测试、构建脚本、许可文件和 `native/` 运行时。直接克隆仓库即可运行和构建工具。
