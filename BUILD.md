# 构建和验证桌面版

桌面程序使用 Rust、React 和系统自带的网页显示组件（WebView）。三端共用 `Cargo.toml` 中的版本号、`Cargo.lock` 中的 Rust 依赖和同一份离线页面。打包使用 Python 标准库，安装后的桌面程序不需要本机 Python、Node.js 或 Go。

## 准备源码和界面

在同一份干净的客户端源码中操作。构建机使用带 rustfmt 和 Clippy 的 Rust 工具链，本版使用 1.101.0。脚本需要 Python 3.9 或更高版本。下文以 `python` 表示这个解释器，在 Mac 和 Linux 上可替换为 `python3`。

只需一台构建机安装 Node.js 24 和 npm 11。在仓库根目录运行以下命令。

```sh
npm --prefix preview ci
python -B desktop/build.py --prepare
```

脚本先构建 Framework7 React 9.4.0 界面，再检查生成结果。`preview/exports/白发龙娘-调速预览.html` 可直接打开，只包含示例。桌面版按需加载图集，使用以下三份文件。

- `desktop.html` 包含应用入口、脚本和样式。
- `desktop-licenses.txt` 记录客户端、素材和界面依赖的许可。
- `desktop-inputs.json` 记录源文件、页面和许可的 SHA-256 摘要。

把三份文件随同一份源码原样传给另外两台构建机，保留 `preview/exports/` 路径。不要在传输途中转换换行符或复制 `node_modules`、`target`、本机数据。改动界面或图集后重新准备。三个平台打包日志中的「构建输入」应完全一致。

## 验证开发版本

先准备下文对应平台的编译工具。在每个平台分别运行以下命令。`--dev` 编译调试程序，不制作安装包。

```sh
python -B desktop/build.py --dev
python -B -m unittest -q desktop.tests.test_build
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
```

`target/debug/codex-detective` 是调试入口，Windows 文件名带 `.exe`。`--version` 显示版本。`--check-package` 只检查内置资源和模拟会话。`--check` 会实际打开系统 WebView，核对六个页面、五款悬浮窗、备份和撤销。两项自检使用临时目录，不连接配对电脑、在线服务或实际的 Codex 会话。

需要检查网络时，单独运行 `--check-forecast`。程序只请求公开的重置预告，不打开窗口，不读取用户目录，也不发送设备编号。预告有效时返回 0，预告过期、格式有误或请求失败时返回 1。

直接运行程序会读取当前用户的 Codex 目录。若要单独试用，请先退出旧版侦探姬，可保持 Codex 运行。调试目录没有正式安装信息，回包采集和升级请在安装包中验证。

## 制作完整发行包

每次构建一整套，包括本地测试。三个平台均需在目标架构上编译。默认输出到 `release/<版本号>/`，也可用 `--output` 指定新的成品目录。脚本拒绝覆盖同名成品。

### Windows x64

准备 WebView2 运行时、PowerShell 7、Inno Setup 6.6 或更高版本。使用 MSVC 时，从能找到 `rc.exe` 的 x64 开发者终端构建。使用 GNU 工具链时，需能调用 MinGW-w64 的 `gcc` 和 `windres`。非默认安装位置可通过 `DETECTIVE_POWERSHELL` 和 `ISCC` 指定完整路径。

```powershell
python -B desktop\build.py --setup
```

脚本用 `windows/icon.ps1` 从原稿复核图标，校验固定版本的 WebView2 SDK 和安装向导语言文件。GNU 版还会验证 Microsoft 加载器的签名。两个 Windows 成品均来自同一目录。主程序和安装程序采用相同的版本资源。本地构建未加发布者签名。

构建会执行 `--check-package`，不会启动浏览器。请在隔离环境中再进行窗口验收。自动化启动 Windows WebView 前、启动后立即及运行中持续确认本机账户未锁定且密码验证失败次数为零。状态异常或无法获取时立即停止。

### Mac（Apple 芯片）

在 Apple 芯片 Mac 上安装 Xcode 命令行工具。在已登录图形桌面的普通账户中运行以下命令。

```sh
python3 -B desktop/build.py
```

脚本生成 `macOS/` 下的磁盘映像，验证映像后只读挂载，检查主程序和采集助手均为 arm64、应用标识和版本正确，并核对深度签名、两项自检和模拟采集。应用采用本地临时签名，未使用 Developer ID 签名，也未通过 Apple 公证。

### Linux amd64

以下命令用于 Debian 12 的一次性 x86_64 环境。安装依赖后用普通账户构建。已有图形桌面时可直接运行最后一行中的 `python3 -B desktop/build.py`。

```sh
sudo apt update
sudo apt install build-essential pkg-config libgtk-3-dev libwebkit2gtk-4.1-dev libdbus-1-dev libxdo-dev \
  python3 dpkg-dev desktop-file-utils xvfb xauth dbus-x11 fonts-wqy-microhei \
  libnotify-bin procps pkexec ca-certificates xdg-utils
dbus-run-session -- xvfb-run -a -s "-screen 0 1440x1000x24" python3 -B desktop/build.py
```

`dpkg-shlibdeps` 从二进制文件计算运行库依赖。脚本在 `linux/` 下生成 DEB，核对包名、版本、amd64 架构和依赖，再从包中解出文件，验证桌面入口、可执行文件以及两项自检。

## 合并核对与升级

保持以下目录结构。将示例版本替换为 `Cargo.toml` 中的值。

```text
release/0.3.1/
  CodexDetective-Setup-x64.exe
  CodexDetective-Windows-x64.zip
  SHA256SUMS.txt
  macOS/CodexDetective-0.3.1-macOS-arm64.dmg
  macOS/CodexDetective-0.3.1-macOS-arm64.dmg.sha256
  linux/CodexDetective-0.3.1-Linux-amd64.deb
  linux/CodexDetective-0.3.1-Linux-amd64.deb.sha256
```

```sh
python -B desktop/verify.py release/0.3.1
```

全部七项通过后，仍需在独立目录或一次性系统中核对安装结果。Windows 分别测试安装版和完整解压的免安装版，验证覆盖安装、旧版升级和卸载后个人文件保留。Mac 将应用复制出 DMG，再核对签名和启动。Linux 使用 `apt install ./文件名.deb`、`apt install --reinstall ./文件名.deb`、`apt remove codex-detective`，检查桌面启动、覆盖安装和卸载后偏好及历史保留。

应用从[公开客户端仓库的正式版](https://api.github.com/repos/chenhm26/CodexDetective/releases/latest)核对标签、文件名、大小和 SHA-256。下载后暂存，确认重启才执行安装。Windows 仅替换对应安装方式的程序，Mac 交换应用包，Linux 在系统授权后调用 APT。摘要与文件来自同一渠道，不能证明发布者身份。

发行衍生版本前，请更换 `desktop/src/update/feed.rs` 和 `desktop/pack/windows.py` 的更新来源、应用标识与[品牌素材](ARTWORK.md)，并核对测试中的固定地址。
